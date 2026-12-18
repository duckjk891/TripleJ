"""
AIMU Rewards - Google AdMob Rewarded Ad SSV (Server-Side Verification).

Handles:
  - AdMob SSV callback verification (ECDSA signature check)
  - Reward transaction recording and deduplication
  - Reward balance tracking (skip_wait_count)
"""

import base64
import hashlib
import logging
import time
from datetime import datetime, timezone
from typing import Optional
from urllib.parse import urlencode

import urllib.parse

import httpx
from cryptography.hazmat.primitives.asymmetric.ec import (
    ECDSA,
    EllipticCurvePublicKey,
)
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.serialization import load_der_public_key
from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse

from ..auth import get_current_user
from ..database.mongodb import get_mongo

router = APIRouter(prefix="/api/rewards")

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Google public key cache
# ---------------------------------------------------------------------------

# v3.208: gstatic.com은 www로 301 리다이렉트되는데 httpx 기본이 미추적이라 서명키 조회가
# 전부 실패(SSV 403·보상 미적립)했다 — 최종 호스트를 직접 지정한다.
GOOGLE_KEYS_URL = "https://www.gstatic.com/admob/reward/verifier-keys.json"
# v3.208: AdMob 콘솔의 "콜백 URL 확인" 핑은 프로덕션 키가 아니라 아래 테스트 키로
# 서명된다 — 테스트 키로 검증된 핑은 적립 없이 200 무시만 한다(_verify_ssv_signature 참조).
GOOGLE_TEST_KEYS_URL = "https://www.gstatic.com/admob/reward/verifier-keys-test.json"
CACHE_TTL_SECONDS = 86400  # 24 hours

_key_cache: dict = {}
_cache_fetched_at: float = 0.0
_test_key_cache: dict = {}
_test_cache_fetched_at: float = 0.0


async def _fetch_google_keys(url: str = GOOGLE_KEYS_URL) -> dict:
    """Fetch and cache Google AdMob SSV public keys (24-hour cache per key set)."""
    global _key_cache, _cache_fetched_at, _test_key_cache, _test_cache_fetched_at

    now = time.time()
    is_test = url == GOOGLE_TEST_KEYS_URL
    if is_test:
        if _test_key_cache and (now - _test_cache_fetched_at) < CACHE_TTL_SECONDS:
            return _test_key_cache
    elif _key_cache and (now - _cache_fetched_at) < CACHE_TTL_SECONDS:
        return _key_cache

    async with httpx.AsyncClient(timeout=10.0) as client:
        resp = await client.get(url)
        resp.raise_for_status()
        data = resp.json()

    # Build a lookup dict: key_id (int) -> DER public key bytes
    keys: dict[int, bytes] = {}
    for entry in data.get("keys", []):
        kid = entry.get("keyId")
        b64_key = entry.get("base64")
        pem_key = entry.get("pem")
        if kid is not None and b64_key:
            keys[int(kid)] = base64.b64decode(b64_key)
        elif kid is not None and pem_key:
            keys[int(kid)] = base64.b64decode(pem_key)

    if is_test:
        _test_key_cache = keys
        _test_cache_fetched_at = now
        return _test_key_cache
    _key_cache = keys
    _cache_fetched_at = now
    return _key_cache


# ---------------------------------------------------------------------------
# Signature verification helpers
# ---------------------------------------------------------------------------

def _build_verification_message(query_string: str) -> bytes:
    """Build the message that Google signed.

    Google signs the full query string *without* the &signature=...&key_id=...
    portion.  The query string keeps its original order; we just strip the last
    two params (signature & key_id).
    """
    # The query string ends with &signature=<sig>&key_id=<kid>
    # We need the part before &signature=
    sig_idx = query_string.find("&signature=")
    if sig_idx == -1:
        sig_idx = query_string.find("signature=")
        if sig_idx == 0:
            return b""
    # v3.208: 구글은 URL "디코딩된" 쿼리 문자열을 서명한다 — 인코딩 원문으로 대조하면
    # 한글 reward_item 등 퍼센트 인코딩이 있는 콜백이 전부 실패한다(실핑 실증: unquote로 검증 성공).
    message = urllib.parse.unquote(query_string[:sig_idx])
    return message.encode("utf-8")


async def _verify_ssv_signature(query_string: str, signature_b64: str, key_id: int) -> tuple[bool, bool]:
    """Verify the ECDSA-SHA256 signature from Google AdMob SSV callback.

    Returns (verified, is_test_key). v3.208: 콘솔 URL 확인 핑은 테스트 키 세트로
    서명되므로 프로덕션 키에 key_id가 없으면 테스트 키에서도 찾는다 —
    테스트 키 검증분은 호출부에서 절대 적립하지 않는다."""
    try:
        is_test = False
        keys = await _fetch_google_keys()
        der_bytes = keys.get(key_id)
        if der_bytes is None:
            test_keys = await _fetch_google_keys(GOOGLE_TEST_KEYS_URL)
            der_bytes = test_keys.get(key_id)
            is_test = der_bytes is not None
        if der_bytes is None:
            logger.warning("Unknown key_id=%d in AdMob SSV callback", key_id)
            return False, False

        public_key = load_der_public_key(der_bytes)
        if not isinstance(public_key, EllipticCurvePublicKey):
            logger.error("Key %d is not an EC key", key_id)
            return False, is_test

        message = _build_verification_message(query_string)
        if not message:
            return False, is_test

        signature_bytes = base64.urlsafe_b64decode(
            signature_b64 + "=" * (-len(signature_b64) % 4)
        )

        public_key.verify(
            signature_bytes,
            message,
            ECDSA(SHA256()),
        )
        return True, is_test
    except Exception as e:
        logger.error("SSV signature verification failed: %s", e)
        return False, False


# ---------------------------------------------------------------------------
# MongoDB index bootstrap (called once on first callback)
# ---------------------------------------------------------------------------

_indexes_created = False


async def _ensure_indexes():
    global _indexes_created
    if _indexes_created:
        return
    mongo = get_mongo()
    await mongo.reward_transactions.create_index("transaction_id", unique=True)
    await mongo.reward_transactions.create_index("user_id")
    await mongo.reward_balances.create_index("user_id", unique=True)
    _indexes_created = True


# ---------------------------------------------------------------------------
# 1. AdMob SSV Callback (no auth — verified by signature)
# ---------------------------------------------------------------------------

@router.get("/admob-callback")
async def admob_callback(request: Request):
    """Google AdMob rewarded-ad SSV callback.

    Google sends a GET request with query parameters including signature
    and key_id.  We verify the ECDSA signature, deduplicate by
    transaction_id, then credit the user's reward balance.
    """
    params = request.query_params
    query_string = str(request.query_params)

    # Extract required parameters
    custom_data = params.get("custom_data", "")
    reward_amount = params.get("reward_amount")
    reward_item = params.get("reward_item", "")
    signature = params.get("signature")
    key_id_str = params.get("key_id")
    transaction_id = params.get("transaction_id")
    ad_unit = params.get("ad_unit", "")

    # Basic validation
    if not all([signature, key_id_str, transaction_id]):
        return JSONResponse(status_code=400, content={"error": "Missing required parameters"})

    try:
        key_id = int(key_id_str)
    except (ValueError, TypeError):
        return JSONResponse(status_code=400, content={"error": "Invalid key_id"})

    # 1) Verify signature using the raw query string from the request
    raw_qs = request.url.query
    verified, is_test_key = await _verify_ssv_signature(raw_qs, signature, key_id)
    if not verified:
        logger.warning("Invalid SSV signature for transaction_id=%s", transaction_id)
        return JSONResponse(status_code=403, content={"error": "Invalid signature"})
    if is_test_key:
        # v3.208: 콘솔 URL 확인 등 테스트 키 서명 핑 — 정당한 구글 발신이지만 적립 금지.
        logger.info("SSV test-key ping tx=%s — acknowledged without credit", transaction_id)
        return {"status": "test_ping_ok"}

    # 2) Parse user_id from custom_data
    user_id = custom_data  # custom_data should contain the user_id directly

    if not user_id:
        # v3.208: 서명 검증을 통과한 구글 발신 핑인데 custom_data가 빈 경우 —
        # AdMob 콘솔의 "콜백 URL 확인" 테스트 핑이 여기 해당한다(사용자/맞춤 데이터 칸 공란).
        # 적립 대상이 없으니 적립 없이 200으로 응답해 콘솔 검증을 통과시키고
        # 구글의 재시도 폭주를 막는다(400을 주면 URL 등록 자체가 실패한다).
        logger.info("SSV ping without custom_data (console URL check) tx=%s — ignored", transaction_id)
        return {"status": "ignored_no_user"}

    # v3.208: 적립량은 콘솔 reward_amount와 무관하게 1로 고정 — 1회 시청 = 광고권 1장(30분 단축 1회).
    # 콘솔 수량 오설정(예: 30)으로 다중 적립되는 사고를 서버에서 봉인한다(원값은 로그로만).
    if reward_amount not in (None, "", "1"):
        logger.warning("SSV reward_amount=%s ignored (clamped to 1) tx=%s", reward_amount, transaction_id)
    amount = 1

    await _ensure_indexes()

    mongo = get_mongo()
    now = datetime.now(timezone.utc)

    # 3) Deduplication check — if transaction_id already exists, skip
    existing = await mongo.reward_transactions.find_one({"transaction_id": transaction_id})
    if existing:
        # Already processed — return 200 so Google doesn't retry
        return {"status": "already_processed"}

    # 4) Record transaction
    try:
        await mongo.reward_transactions.insert_one({
            "transaction_id": transaction_id,
            "user_id": user_id,
            "ad_unit": ad_unit,
            "reward_amount": amount,
            "reward_item": reward_item,
            "created_at": now,
            "verified": True,
        })
    except Exception as e:
        # Duplicate key — race condition, still OK
        if "duplicate key" in str(e).lower() or "E11000" in str(e):
            return {"status": "already_processed"}
        raise

    # 5) Update reward balance
    await mongo.reward_balances.update_one(
        {"user_id": user_id},
        {
            "$inc": {"skip_wait_count": amount},
            "$set": {"last_updated": now},
            "$setOnInsert": {"user_id": user_id},
        },
        upsert=True,
    )

    logger.info(
        "Reward granted: user=%s amount=%d item=%s tx=%s",
        user_id, amount, reward_item, transaction_id,
    )

    return {"status": "ok"}


# ---------------------------------------------------------------------------
# 2. Reward History (auth required)
# ---------------------------------------------------------------------------

@router.get("/history")
async def reward_history(user: dict = Depends(get_current_user)):
    """Return reward transaction history for the authenticated user (max 50, newest first)."""
    user_id = str(user.get("id") or user.get("user_id"))
    if not user_id:
        return JSONResponse(status_code=400, content={"error": "유효하지 않은 사용자입니다."})

    mongo = get_mongo()
    cursor = (
        mongo.reward_transactions
        .find({"user_id": user_id}, {"_id": 0})
        .sort("created_at", -1)
        .limit(50)
    )
    transactions = await cursor.to_list(length=50)

    # Serialize datetime fields
    for tx in transactions:
        if isinstance(tx.get("created_at"), datetime):
            tx["created_at"] = tx["created_at"].isoformat()

    return {"transactions": transactions}


# ---------------------------------------------------------------------------
# 3. Reward Balance (auth required)
# ---------------------------------------------------------------------------

@router.get("/balance")
async def reward_balance(user: dict = Depends(get_current_user)):
    """Return the current skip_wait_count for the authenticated user."""
    user_id = str(user.get("id") or user.get("user_id"))
    if not user_id:
        return JSONResponse(status_code=400, content={"error": "유효하지 않은 사용자입니다."})

    mongo = get_mongo()
    doc = await mongo.reward_balances.find_one({"user_id": user_id}, {"_id": 0})

    if not doc:
        return {"user_id": user_id, "skip_wait_count": 0}

    if isinstance(doc.get("last_updated"), datetime):
        doc["last_updated"] = doc["last_updated"].isoformat()

    return doc

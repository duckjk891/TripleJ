"""★ 인앱결제 영수증 확인 — 애플 App Store Server API · 구글 Play Developer API.

원칙
  - 앱이 보낸 값(거래 ID·구매 토큰)은 '어디를 물어볼지'일 뿐, 믿지 않는다.
    지급 여부는 항상 스토어 서버에 직접 물어본 결과로 정한다.
  - 환불 알림(애플 Notifications V2·구글 RTDN)도 같은 방식 — 알림 내용으로 바로 회수하지 않고,
    스토어 API 로 그 거래를 다시 조회해 '정말 환불됐는지' 확인한 뒤 회수한다.
    그래서 누가 가짜 알림을 보내도 남의 ★이 사라지지 않는다.
  - 비밀값은 출력·로그에 남기지 않는다.

키 (운영은 SSM Parameter Store `/maidol/prod/backend/<이름>` — 재기동 때 env 로 들어온다.
     env 에 없으면 그 경로를 boto3 로 직접 한 번 읽는다. 둘 다 없으면 '준비 중' 503.)
  APPLE_IAP_ISSUER_ID      App Store Connect > 사용자 및 액세스 > 통합 > 앱 내 구입 — Issuer ID
  APPLE_IAP_KEY_ID         같은 곳에서 만든 '앱 내 구입' 키 ID
  APPLE_IAP_PRIVATE_KEY    그 키 .p8 파일 내용 전체(-----BEGIN PRIVATE KEY----- …)
  APPLE_IAP_BUNDLE_ID      기본 com.maidol.app
  APPLE_ROOT_CA_G3_PEM     (선택) Apple Root CA - G3 인증서 PEM — 있으면 서명 사슬까지 검사
  GOOGLE_PLAY_PACKAGE_NAME 기본 com.maidol.app
  GOOGLE_PLAY_SA_JSON      Play Console 에 권한을 준 서비스 계정 JSON 키 내용 전체
  GOOGLE_RTDN_PUSH_TOKEN   Pub/Sub 푸시 주소 끝에 붙일 비밀 문자열(?token=)
"""

import base64
import json
import logging
import os
import time
import uuid
from datetime import datetime, timezone
from typing import Optional

import httpx
import jwt

from .star_wallet import PRODUCTS, StarError

logger = logging.getLogger(__name__)

SSM_PREFIX = os.getenv("IAP_SSM_PREFIX", "/maidol/prod/backend/")
_ssm_cache: dict = {}

APPLE_PROD = "https://api.storekit.itunes.apple.com"
APPLE_SANDBOX = "https://api.storekit-sandbox.itunes.apple.com"
GOOGLE_API = "https://androidpublisher.googleapis.com/androidpublisher/v3/applications"
GOOGLE_SCOPE = "https://www.googleapis.com/auth/androidpublisher"

# 사람마다 고정된 결제 계정 표시(UUID). 애플 appAccountToken·구글 obfuscatedAccountId 에 넣어
# 영수증이 이 사람 것인지 서버가 다시 맞춰 본다. 바꾸면 이전 결제 대조가 깨지니 바꾸지 말 것.
_ACCOUNT_NS = uuid.UUID("6f1c2a4e-8d3b-4f5a-9c7e-2b1d0a9e8f71")


def account_token(user_id: str) -> str:
    return str(uuid.uuid5(_ACCOUNT_NS, "maidol-star:" + str(user_id)))


# ---------------------------------------------------------------------------
# 설정 — env 먼저, 없으면 SSM
# ---------------------------------------------------------------------------

def _ssm_get(name: str) -> Optional[str]:
    if name in _ssm_cache:
        return _ssm_cache[name]
    val = None
    if os.getenv("IAP_SSM_DISABLED") != "1":
        try:
            import boto3  # 운영 컨테이너에 있음. EC2 역할 maidol-ec2 의 SSM 읽기 권한 사용.
            client = boto3.client("ssm", region_name=os.getenv("AWS_REGION") or os.getenv("S3_REGION") or "ap-northeast-2")
            val = client.get_parameter(Name=SSM_PREFIX + name, WithDecryption=True)["Parameter"]["Value"]
        except Exception as e:  # 값은 절대 로그에 남기지 않는다
            logger.info("[IAP] SSM %s not available (%s)", name, type(e).__name__)
            val = None
    _ssm_cache[name] = val
    return val


def cfg(name: str, default: Optional[str] = None) -> Optional[str]:
    v = os.getenv(name)
    if v:
        return v
    v = _ssm_get(name)
    return v if v else default


def _not_ready(which: str) -> StarError:
    return StarError("결제 확인을 준비 중이에요. 잠시 후 자동으로 다시 확인할게요.",
                     code=which + "_not_configured", status=503)


def _ms_to_dt(ms) -> Optional[datetime]:
    try:
        return datetime.fromtimestamp(int(ms) / 1000, tz=timezone.utc)
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------------------
# 애플
# ---------------------------------------------------------------------------

def _b64url(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _apple_token() -> str:
    issuer, key_id, pkey = cfg("APPLE_IAP_ISSUER_ID"), cfg("APPLE_IAP_KEY_ID"), cfg("APPLE_IAP_PRIVATE_KEY")
    if not (issuer and key_id and pkey):
        raise _not_ready("apple")
    now = int(time.time())
    return jwt.encode(
        {"iss": issuer, "iat": now, "exp": now + 20 * 60, "aud": "appstoreconnect-v1",
         "bid": cfg("APPLE_IAP_BUNDLE_ID", "com.maidol.app")},
        pkey.replace("\\n", "\n"), algorithm="ES256", headers={"kid": key_id, "typ": "JWT"},
    )


_APPLE_LEAF_OID = "1.2.840.113635.100.6.11.1"
_APPLE_INTERMEDIATE_OID = "1.2.840.113635.100.6.2.1"


def decode_apple_jws(token: str, *, require_chain: bool = False) -> dict:
    """애플이 서명한 JWS(signedTransactionInfo·signedPayload)를 풀어 내용을 돌려준다.

    - 머리의 x5c 첫 인증서(leaf)로 서명을 검사한다.
    - APPLE_ROOT_CA_G3_PEM 이 있으면 leaf←중간←루트 사슬과 애플 표식(OID)까지 검사한다.
    - require_chain=True 인데 루트가 설정돼 있지 않으면 StarError.
    """
    from cryptography import x509
    from cryptography.hazmat.primitives.serialization import Encoding

    try:
        header = json.loads(_b64url(token.split(".")[0]))
        chain = [x509.load_der_x509_certificate(base64.b64decode(c)) for c in header.get("x5c") or []]
    except Exception:
        raise StarError("결제 정보를 읽을 수 없어요.", code="bad_jws")
    if header.get("alg") != "ES256" or not chain:
        raise StarError("결제 정보를 읽을 수 없어요.", code="bad_jws")

    root_pem = cfg("APPLE_ROOT_CA_G3_PEM")
    if root_pem:
        try:
            root = x509.load_pem_x509_certificate(root_pem.replace("\\n", "\n").encode())
            if len(chain) < 3 or chain[-1].public_bytes(Encoding.DER) != root.public_bytes(Encoding.DER):
                raise ValueError("root mismatch")
            chain[0].verify_directly_issued_by(chain[1])
            chain[1].verify_directly_issued_by(chain[2])
            now = datetime.now(timezone.utc)
            for c in chain[:2]:
                if not (c.not_valid_before_utc <= now <= c.not_valid_after_utc):
                    raise ValueError("cert expired")
            oids = lambda c: {e.oid.dotted_string for e in c.extensions}  # noqa: E731
            if _APPLE_LEAF_OID not in oids(chain[0]) or _APPLE_INTERMEDIATE_OID not in oids(chain[1]):
                raise ValueError("not apple cert")
        except StarError:
            raise
        except Exception as e:
            logger.warning("[IAP] apple chain check failed: %s", type(e).__name__)
            raise StarError("결제 정보를 확인할 수 없어요.", code="bad_chain")
    elif require_chain:
        raise _not_ready("apple_root")

    try:
        return jwt.decode(token, key=chain[0].public_key(), algorithms=["ES256"],
                          options={"verify_aud": False, "verify_exp": False, "verify_iat": False})
    except jwt.InvalidTokenError:
        raise StarError("결제 정보를 확인할 수 없어요.", code="bad_signature")


async def apple_fetch_transaction(transaction_id: str, *, client: Optional[httpx.AsyncClient] = None) -> dict:
    """App Store Server API — Get Transaction Info. 운영 → 없으면 샌드박스(심사·테스트 결제)."""
    if not transaction_id or not str(transaction_id).isdigit():
        raise StarError("결제 정보가 올바르지 않아요.", code="bad_transaction_id")
    headers = {"Authorization": "Bearer " + _apple_token()}
    own = client is None
    client = client or httpx.AsyncClient(timeout=15)
    try:
        for base in (APPLE_PROD, APPLE_SANDBOX):
            r = await client.get(f"{base}/inApps/v1/transactions/{transaction_id}", headers=headers)
            if r.status_code == 404:
                continue
            if r.status_code == 401:
                logger.error("[IAP] apple auth failed (check key/issuer)")
                raise _not_ready("apple")
            if r.status_code >= 500 or r.status_code == 429:
                raise StarError("앱스토어 확인이 잠시 늦어지고 있어요. 곧 다시 확인할게요.", code="apple_retry", status=503)
            if r.status_code != 200:
                raise StarError("결제 정보를 확인할 수 없어요.", code="apple_%d" % r.status_code)
            return decode_apple_jws(r.json()["signedTransactionInfo"])
    finally:
        if own:
            await client.aclose()
    raise StarError("결제 기록을 찾을 수 없어요.", code="apple_not_found", status=404)


def check_apple_transaction(tx: dict, *, user_id: Optional[str]) -> dict:
    """애플 거래 내용 검사 → 지급용 요약. 문제가 있으면 StarError."""
    bundle = cfg("APPLE_IAP_BUNDLE_ID", "com.maidol.app")
    if tx.get("bundleId") != bundle:
        raise StarError("이 앱의 결제가 아니에요.", code="bundle_mismatch")
    pid = tx.get("productId")
    if pid not in PRODUCTS:
        raise StarError("판매하지 않는 상품이에요.", code="unknown_product")
    if int(tx.get("quantity") or 1) != 1:
        raise StarError("결제 정보가 올바르지 않아요.", code="bad_quantity")
    if tx.get("revocationDate"):
        raise StarError("환불된 결제예요.", code="revoked", status=409)
    tok = tx.get("appAccountToken")
    if user_id and tok and tok.lower() != account_token(user_id):
        raise StarError("다른 계정에서 한 결제예요.", code="account_mismatch", status=409)
    env = tx.get("environment") or "Production"
    return {
        "product_id": pid,
        "purchase_id": "apple:" + str(tx["transactionId"]),
        "environment": env,
        "test": env != "Production",
        "original_transaction_id": str(tx.get("originalTransactionId") or ""),
        "purchased_at": _ms_to_dt(tx.get("purchaseDate")),
        "account_token_matched": bool(tok),
    }


# ---------------------------------------------------------------------------
# 구글
# ---------------------------------------------------------------------------

_g_token = {"value": None, "exp": 0}


async def _google_access_token(client: httpx.AsyncClient) -> str:
    if _g_token["value"] and _g_token["exp"] > time.time() + 60:
        return _g_token["value"]
    raw = cfg("GOOGLE_PLAY_SA_JSON")
    if not raw:
        raise _not_ready("google")
    try:
        sa = json.loads(raw)
        token_uri = sa.get("token_uri") or "https://oauth2.googleapis.com/token"
        now = int(time.time())
        assertion = jwt.encode(
            {"iss": sa["client_email"], "scope": GOOGLE_SCOPE, "aud": token_uri, "iat": now, "exp": now + 3600},
            sa["private_key"], algorithm="RS256", headers={"kid": sa.get("private_key_id")},
        )
    except Exception as e:
        logger.error("[IAP] google SA json unusable: %s", type(e).__name__)
        raise _not_ready("google")
    r = await client.post(token_uri, data={
        "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": assertion})
    if r.status_code != 200:
        logger.error("[IAP] google token exchange failed: %s", r.status_code)
        raise _not_ready("google")
    body = r.json()
    _g_token["value"] = body["access_token"]
    _g_token["exp"] = time.time() + int(body.get("expires_in", 3600))
    return _g_token["value"]


def _pkg() -> str:
    return cfg("GOOGLE_PLAY_PACKAGE_NAME", "com.maidol.app")


async def google_fetch_purchase(product_id: str, purchase_token: str, *,
                                client: Optional[httpx.AsyncClient] = None) -> dict:
    """Play Developer API — purchases.products.get"""
    if product_id not in PRODUCTS:
        raise StarError("판매하지 않는 상품이에요.", code="unknown_product")
    if not purchase_token or len(purchase_token) > 2000:
        raise StarError("결제 정보가 올바르지 않아요.", code="bad_token")
    own = client is None
    client = client or httpx.AsyncClient(timeout=15)
    try:
        at = await _google_access_token(client)
        r = await client.get(f"{GOOGLE_API}/{_pkg()}/purchases/products/{product_id}/tokens/{purchase_token}",
                             headers={"Authorization": "Bearer " + at})
        if r.status_code in (400, 404, 410):
            raise StarError("결제 기록을 찾을 수 없어요.", code="google_not_found", status=404)
        if r.status_code in (401, 403):
            logger.error("[IAP] google api auth failed: %s", r.status_code)
            raise _not_ready("google")
        if r.status_code != 200:
            raise StarError("플레이 스토어 확인이 잠시 늦어지고 있어요. 곧 다시 확인할게요.", code="google_retry", status=503)
        return r.json()
    finally:
        if own:
            await client.aclose()


def check_google_purchase(p: dict, *, product_id: str, purchase_token: str, user_id: Optional[str]) -> dict:
    state = p.get("purchaseState")
    if state == 2:
        raise StarError("결제가 아직 끝나지 않았어요. 완료되면 자동으로 충전돼요.", code="pending", status=202)
    if state != 0:
        raise StarError("취소되었거나 환불된 결제예요.", code="revoked", status=409)
    if int(p.get("quantity") or 1) != 1:
        raise StarError("결제 정보가 올바르지 않아요.", code="bad_quantity")
    acct = p.get("obfuscatedExternalAccountId")
    if user_id and acct and acct.lower() != account_token(user_id):
        raise StarError("다른 계정에서 한 결제예요.", code="account_mismatch", status=409)
    test = p.get("purchaseType") == 0  # 0 = 라이선스 테스트 계정 결제
    return {
        "product_id": product_id,
        "purchase_id": "google:" + purchase_token,
        "environment": "Test" if test else "Production",
        "test": test,
        "order_id": p.get("orderId"),
        "purchased_at": _ms_to_dt(p.get("purchaseTimeMillis")),
        "account_token_matched": bool(acct),
        "consumed": p.get("consumptionState") == 1,
    }


async def google_consume(product_id: str, purchase_token: str, *, client: Optional[httpx.AsyncClient] = None) -> bool:
    """서버 쪽 소비 처리(3일 안에 확인·소비 안 하면 구글이 자동 환불). 실패해도 지급에는 영향 없음."""
    own = client is None
    client = client or httpx.AsyncClient(timeout=15)
    try:
        at = await _google_access_token(client)
        r = await client.post(f"{GOOGLE_API}/{_pkg()}/purchases/products/{product_id}/tokens/{purchase_token}:consume",
                              headers={"Authorization": "Bearer " + at})
        return r.status_code in (200, 204)
    except Exception as e:
        logger.warning("[IAP] google consume failed: %s", type(e).__name__)
        return False
    finally:
        if own:
            await client.aclose()


async def google_list_voided(start_ms: int, *, client: Optional[httpx.AsyncClient] = None) -> list:
    """Voided Purchases API — start_ms 이후 환불·취소된 구매 목록(최대 30일 전까지)."""
    own = client is None
    client = client or httpx.AsyncClient(timeout=20)
    out, page = [], None
    try:
        at = await _google_access_token(client)
        for _ in range(50):
            params = {"startTime": str(int(start_ms)), "type": "0", "maxResults": "1000"}
            if page:
                params["token"] = page
            r = await client.get(f"{GOOGLE_API}/{_pkg()}/purchases/voidedpurchases",
                                 params=params, headers={"Authorization": "Bearer " + at})
            if r.status_code != 200:
                raise StarError("플레이 스토어 확인이 잠시 늦어지고 있어요.", code="google_retry", status=503)
            body = r.json()
            out.extend(body.get("voidedPurchases") or [])
            page = (body.get("tokenPagination") or {}).get("nextPageToken")
            if not page:
                break
    finally:
        if own:
            await client.aclose()
    return out

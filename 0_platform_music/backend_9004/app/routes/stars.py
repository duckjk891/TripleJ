"""★(영상 단위) 인앱결제 API (대표 확정 2026-12-18).

사용자
  GET  /api/stars/products            상품 목록 + 결제 계정 표시(account_token)
  GET  /api/stars/balance             내 ★·쿠폰 잔액
  GET  /api/stars/history             충전·사용·환불 내역
  POST /api/stars/purchase/apple      {transaction_id}
  POST /api/stars/purchase/google     {product_id, purchase_token}

스토어 → 서버 (로그인 없음, 내용은 믿지 않고 스토어에 다시 물어본다)
  POST /api/stars/notify/apple        App Store Server Notifications V2 {signedPayload}
  POST /api/stars/notify/google?token=…  Play RTDN (Pub/Sub 푸시)

관리자
  POST /api/admin/stars/sync-google-voided?days=30   구글 환불 목록을 훑어 회수(알림을 놓쳤을 때)

응답의 finish: 앱이 스토어 거래를 '끝내도(finishTransaction)' 되는지.
  true  = 지급 완료·이미 지급·영원히 안 되는 결제(환불됨 등) → 끝낸다
  false = 잠시 뒤 다시(서버 준비 중·스토어 지연·결제 대기) → 끝내지 않고 다음에 다시 보낸다
"""

import base64
import hmac
import json
import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from ..auth import get_admin_user, get_current_user
from ..database.mongodb import get_mongo
from ..services import iap_verify as iv
from ..services import star_wallet as sw
from ..services.star_wallet import StarError

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/stars", tags=["stars"])
admin_router = APIRouter(prefix="/api/admin/stars", tags=["admin-stars"])

ACCOUNTS = "star_accounts"            # account_token → user_id (구글 알림으로 구매자 찾기)
NOTIFICATIONS = "star_notifications"  # 받은 스토어 알림 기록(중복 처리 방지·감사)

# 이 코드들은 다시 보내도 결과가 같다 → 앱이 거래를 끝내도 된다
_FINAL_CODES = {"revoked", "unknown_product", "bundle_mismatch", "bad_quantity", "owned_by_other",
                "account_mismatch", "apple_not_found", "google_not_found", "bad_transaction_id", "bad_token"}


def _uid(user) -> str:
    return str(user["id"])


def _err(e: StarError) -> JSONResponse:
    return JSONResponse(status_code=e.status, content={
        "error": e.message, "code": e.code, "finish": e.code in _FINAL_CODES})


def _ok(result: dict) -> dict:
    return {
        "ok": True,
        "granted": bool(result.get("granted")),
        "already": not result.get("granted") and not result.get("refunded"),
        "refunded": bool(result.get("refunded")),
        "finish": True,
        "product_id": (result.get("purchase") or {}).get("product_id"),
        "balance": result["balance"],
    }


# ---------------------------------------------------------------------------
# 처리 함수 (라우트·알림·시험이 같이 쓴다)
# ---------------------------------------------------------------------------

async def process_apple(user_id: str, transaction_id: str, *, db=None) -> dict:
    tx = await iv.apple_fetch_transaction(str(transaction_id))
    v = iv.check_apple_transaction(tx, user_id=user_id)
    if not v["account_token_matched"]:
        logger.info("[Star] apple tx without appAccountToken user=%s", str(user_id)[:8])
    return await sw.grant_purchase(user_id=user_id, platform="apple", purchase_id=v["purchase_id"],
                                   product_id=v["product_id"], verified=v, db=db)


async def process_google(user_id: str, product_id: str, purchase_token: str, *, db=None) -> dict:
    p = await iv.google_fetch_purchase(product_id, purchase_token)
    v = iv.check_google_purchase(p, product_id=product_id, purchase_token=purchase_token, user_id=user_id)
    res = await sw.grant_purchase(user_id=user_id, platform="google", purchase_id=v["purchase_id"],
                                  product_id=product_id, verified=v, db=db)
    if not v.get("consumed"):
        await iv.google_consume(product_id, purchase_token)
    return res


async def _remember_account(user_id: str, db=None) -> str:
    tok = iv.account_token(user_id)
    d = db if db is not None else get_mongo()
    try:
        await d[ACCOUNTS].update_one({"_id": tok}, {"$setOnInsert": {"user_id": str(user_id),
                                     "created_at": datetime.now(timezone.utc)}}, upsert=True)
    except Exception:
        logger.warning("[Star] account token save failed", exc_info=True)
    return tok


async def _note(d, key: str, doc: dict) -> bool:
    """알림 기록. 처음 본 알림이면 True."""
    try:
        await d[NOTIFICATIONS].insert_one({"_id": key, **doc, "received_at": datetime.now(timezone.utc)})
        return True
    except Exception:
        return False


# ---------------------------------------------------------------------------
# 환불 제한 (대표 12-19 "1년에 2번째부터")
#   사람(CI)별로 "★을 쓴 뒤 스토어에서 환불받은 경우"만 센다. 안 쓴 ★의 청약철회는 세지 않는다.
#   1번째: 회수(이미 썼으면 잔액 마이너스) + 안내. 1년 안 2번째: 구매 제한.
#   고객센터 확인 뒤 관리자가 풀면(unblock) 그 전 기록은 더 이상 세지 않는다.
# ---------------------------------------------------------------------------
STRIKES = "star_refund_strikes"      # _id = purchase_id
UNBLOCKS = "star_purchase_unblocks"  # _id = 사람 키(ci:<hash> / user:<id>)
REFUND_LIMIT = 2
REFUND_WINDOW_DAYS = 365


async def _ci_of(user_id: str) -> Optional[str]:
    """users.ci_hash (테스트는 바꿔 끼운다)."""
    row = await _identity_row(user_id)
    return (row or {}).get("ci_hash") if row else None


def _person_key(user_id: str, ci_hash: Optional[str]) -> str:
    return ("ci:" + ci_hash) if ci_hash else ("user:" + str(user_id))


async def _revoke(purchase_id: str, *, reason: str, db=None) -> dict:
    """스토어 환불 회수 + 쓴 뒤 환불이면 환불 기록(같은 결제는 한 번만)."""
    res = await sw.revoke_purchase(purchase_id, reason=reason, db=db)
    if res.get("used_before_refund") and res.get("user_id"):
        d = db if db is not None else get_mongo()
        uid = res["user_id"]
        try:
            ci = await _ci_of(uid)
        except Exception as e:  # noqa: BLE001 — CI 를 못 읽어도 계정 기준으로는 남긴다
            logger.error("[Star] ci lookup failed user=%s err=%s", uid[:8], type(e).__name__)
            ci = None
        try:
            await d[STRIKES].insert_one({"_id": purchase_id, "key": _person_key(uid, ci), "user_id": uid,
                                         "reason": reason, "at": datetime.now(timezone.utc)})
            logger.warning("[Star] refund-after-use recorded user=%s purchase=%s", uid[:8], purchase_id[:24])
        except Exception:
            pass  # 이미 기록됨(같은 환불 알림 반복)
    return res


async def refund_strike_count(user_id: str, ci_hash: Optional[str], *, db=None) -> int:
    d = db if db is not None else get_mongo()
    key = _person_key(user_id, ci_hash)
    since = datetime.now(timezone.utc) - timedelta(days=REFUND_WINDOW_DAYS)
    ub = await d[UNBLOCKS].find_one({"_id": key})
    if ub and ub.get("at") and _aware(ub["at"]) > since:
        since = _aware(ub["at"])
    # CI 로 센 기록 + (CI 가 생기기 전) 이 계정으로 센 기록
    keys = list({key, "user:" + str(user_id)})
    n = 0
    async for s in d[STRIKES].find({"key": {"$in": keys}}):
        if _aware(s["at"]) > since:
            n += 1
    return n


def _aware(t: datetime) -> datetime:
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


async def handle_apple_notification(signed_payload: str, *, db=None) -> dict:
    d = db if db is not None else get_mongo()
    payload = iv.decode_apple_jws(signed_payload)
    ntype = payload.get("notificationType")
    nid = payload.get("notificationUUID") or ("apple-%d" % int(time.time() * 1000))
    data = payload.get("data") or {}
    if data.get("bundleId") and data["bundleId"] != iv.cfg("APPLE_IAP_BUNDLE_ID", "com.maidol.app"):
        return {"handled": False, "reason": "other_bundle"}
    tx_hint = {}
    if data.get("signedTransactionInfo"):
        tx_hint = iv.decode_apple_jws(data["signedTransactionInfo"])
    tid = str(tx_hint.get("transactionId") or "")
    await _note(d, "apple:" + nid, {"platform": "apple", "type": ntype, "subtype": payload.get("subtype"),
                                    "transaction_id": tid, "environment": data.get("environment")})
    if ntype not in ("REFUND", "REVOKE") or not tid:
        # CONSUMPTION_REQUEST·REFUND_DECLINED·REFUND_REVERSED·TEST 등은 기록만(남은 일 문서 참고)
        return {"handled": False, "type": ntype}
    # 알림 내용은 믿지 않고 애플에 다시 물어본다
    tx = await iv.apple_fetch_transaction(tid)
    if not tx.get("revocationDate"):
        logger.warning("[Star] apple %s notice but tx not revoked tid=%s", ntype, tid)
        return {"handled": False, "reason": "not_revoked"}
    res = await _revoke("apple:" + tid, reason="apple_" + str(ntype).lower(), db=db)
    return {"handled": True, **{k: v for k, v in res.items() if k != "balance"}}


async def _google_is_voided(purchase_token: str, since_ms: int) -> bool:
    for v in await iv.google_list_voided(since_ms):
        if v.get("purchaseToken") == purchase_token:
            return True
    return False


async def handle_google_notification(msg: dict, *, db=None) -> dict:
    d = db if db is not None else get_mongo()
    if msg.get("packageName") and msg["packageName"] != iv.cfg("GOOGLE_PLAY_PACKAGE_NAME", "com.maidol.app"):
        return {"handled": False, "reason": "other_package"}
    event_ms = int(msg.get("eventTimeMillis") or time.time() * 1000)

    voided = msg.get("voidedPurchaseNotification")
    if voided and voided.get("purchaseToken"):
        token = voided["purchaseToken"]
        await _note(d, "google-void:" + token, {"platform": "google", "type": "voided",
                                                "order_id": voided.get("orderId")})
        # 알림 내용은 믿지 않고 구글 환불 목록에서 다시 확인
        if not await _google_is_voided(token, event_ms - 3 * 86400 * 1000):
            return {"handled": False, "reason": "not_in_voided_list"}
        res = await _revoke("google:" + token, reason="google_voided", db=db)
        return {"handled": True, **{k: v for k, v in res.items() if k != "balance"}}

    one = msg.get("oneTimeProductNotification")
    if one and one.get("notificationType") == 1 and one.get("purchaseToken"):
        # 결제 완료 알림 — 앱이 확인을 못 보내고 꺼졌어도 서버가 직접 지급(구매자 = 결제 계정 표시로 찾음)
        token, sku = one["purchaseToken"], one.get("sku")
        if sku not in sw.PRODUCTS:
            return {"handled": False, "reason": "other_product"}
        p = await iv.google_fetch_purchase(sku, token)
        acct = (p.get("obfuscatedExternalAccountId") or "").lower()
        owner = await d[ACCOUNTS].find_one({"_id": acct}) if acct else None
        if not owner:
            return {"handled": False, "reason": "unknown_account"}
        v = iv.check_google_purchase(p, product_id=sku, purchase_token=token, user_id=owner["user_id"])
        res = await sw.grant_purchase(user_id=owner["user_id"], platform="google", purchase_id=v["purchase_id"],
                                      product_id=sku, verified=v, db=db)
        if not v.get("consumed"):
            await iv.google_consume(sku, token)
        return {"handled": True, "granted": res["granted"]}
    return {"handled": False}


async def sync_google_voided(days: int = 30, *, db=None) -> dict:
    since = int((time.time() - max(1, min(days, 30)) * 86400) * 1000)
    revoked, seen = 0, 0
    for v in await iv.google_list_voided(since):
        tok = v.get("purchaseToken")
        if not tok:
            continue
        seen += 1
        res = await _revoke("google:" + tok, reason="google_voided_sync", db=db)
        revoked += 1 if res.get("revoked") else 0
    return {"seen": seen, "revoked": revoked}


# ---------------------------------------------------------------------------
# 라우트
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# 구매 자격 — 본인확인(CI) 회원만 산다 (대표 12-19: "본인확인을 해야 구매를 할 수 있도록")
# 스토어 결제창을 열기 전에 막는다. 이미 돈이 나간 영수증(purchase/*)은 자격과 무관하게 지급한다
# (결제됐는데 ★이 안 들어오는 사고를 막기 위해).
# ---------------------------------------------------------------------------

async def _identity_row(user_id: str):
    """users 에서 본인확인 상태를 매번 새로 읽는다(세션 값 불신). 테스트는 이 함수를 바꿔 끼운다."""
    import uuid as _uuid
    from ..database import postgres as _pgmod

    async with _pgmod._pool.acquire() as conn:
        return await conn.fetchrow(
            "SELECT is_verified, ci_hash, birth_date FROM users WHERE id = $1", _uuid.UUID(str(user_id)))


def _is_child_buyer(user_id: str, birth_date) -> bool:
    """어린이(만 13세 미만, 본인확인 생년월일 기준)는 ★ 구매 불가 (대표 12-19 "어린이 계정은 구매 막는 걸로").
    어린이 모드 킬 스위치와 상관없이 막는다 — 결제는 켜짐/꺼짐에 따라 달라지면 안 된다."""
    from ..services import kids_policy as kp

    if kp.is_forced_child(user_id):
        return True
    return kp.age_group(birth_date) == kp.AGE_CHILD


async def purchase_eligibility(user_id: str, *, db=None) -> dict:
    """{allowed, reason}. reason: need_identity(본인확인 안 함) · child(어린이) ·
    refund_limit(1년 안 쓴 뒤 환불 2번째부터) · check_failed(조회 실패, 막음)."""
    try:
        row = await _identity_row(user_id)
    except Exception as e:  # noqa: BLE001 — 결제는 확인 못 하면 막는다(fail-closed)
        logger.error("[Star] eligibility lookup failed user=%s err=%s", str(user_id)[:8], type(e).__name__)
        return {"allowed": False, "reason": "check_failed"}
    if not row or not row["is_verified"] or not row["ci_hash"]:
        return {"allowed": False, "reason": "need_identity"}
    if _is_child_buyer(user_id, row.get("birth_date")):
        return {"allowed": False, "reason": "child"}
    try:
        strikes = await refund_strike_count(user_id, row["ci_hash"], db=db)
    except Exception as e:  # noqa: BLE001
        logger.error("[Star] strike lookup failed user=%s err=%s", str(user_id)[:8], type(e).__name__)
        return {"allowed": False, "reason": "check_failed"}
    if strikes >= REFUND_LIMIT:
        return {"allowed": False, "reason": "refund_limit"}
    return {"allowed": True, "reason": None}


@router.get("/products")
async def products(current_user=Depends(get_current_user)):
    uid = _uid(current_user)
    items = [{"product_id": k, **v, "total": v["stars"] + v["coupons"]} for k, v in sw.PRODUCTS.items()]
    elig = await purchase_eligibility(uid)
    # 자격이 없으면 결제에 쓰는 계정 표시(account_token)도 주지 않는다
    tok = await _remember_account(uid) if elig["allowed"] else None
    return {"products": items, "account_token": tok, "purchase": elig}


@router.get("/eligibility")
async def eligibility(current_user=Depends(get_current_user)):
    return await purchase_eligibility(_uid(current_user))


@router.get("/balance")
async def balance(current_user=Depends(get_current_user)):
    return await sw.get_balance(_uid(current_user))


@router.get("/history")
async def history(limit: int = Query(30, ge=1, le=100), before_seq: Optional[int] = None,
                  current_user=Depends(get_current_user)):
    return {"items": await sw.history(_uid(current_user), limit=limit, before_seq=before_seq)}


class AppleIn(BaseModel):
    transaction_id: str


class GoogleIn(BaseModel):
    product_id: str
    purchase_token: str


@router.post("/purchase/apple")
async def purchase_apple(body: AppleIn, current_user=Depends(get_current_user)):
    try:
        return _ok(await process_apple(_uid(current_user), body.transaction_id))
    except StarError as e:
        logger.info("[Star] apple purchase rejected code=%s user=%s", e.code, _uid(current_user)[:8])
        return _err(e)


@router.post("/purchase/google")
async def purchase_google(body: GoogleIn, current_user=Depends(get_current_user)):
    try:
        return _ok(await process_google(_uid(current_user), body.product_id, body.purchase_token))
    except StarError as e:
        logger.info("[Star] google purchase rejected code=%s user=%s", e.code, _uid(current_user)[:8])
        return _err(e)


@router.post("/notify/apple")
async def notify_apple(request: Request):
    try:
        body = await request.json()
        res = await handle_apple_notification(str(body.get("signedPayload") or ""))
        return {"ok": True, **res}
    except StarError as e:
        # 애플은 200 이 아니면 며칠에 걸쳐 다시 보낸다 — 일시 오류(503)만 재시도 받는다
        if e.status >= 500:
            return JSONResponse(status_code=503, content={"ok": False})
        logger.warning("[Star] apple notice rejected code=%s", e.code)
        return {"ok": False, "code": e.code}
    except Exception:
        logger.exception("[Star] apple notice failed")
        return JSONResponse(status_code=503, content={"ok": False})


@router.post("/notify/google")
async def notify_google(request: Request, token: str = Query("")):
    expected = iv.cfg("GOOGLE_RTDN_PUSH_TOKEN")
    if not expected or not hmac.compare_digest(token.encode(), expected.encode()):
        return JSONResponse(status_code=403, content={"ok": False})
    try:
        body = await request.json()
        data = (body.get("message") or {}).get("data") or ""
        msg = json.loads(base64.b64decode(data)) if data else {}
        res = await handle_google_notification(msg)
        return {"ok": True, **res}
    except StarError as e:
        if e.status >= 500:
            return JSONResponse(status_code=503, content={"ok": False})  # Pub/Sub 이 다시 보낸다
        logger.warning("[Star] google notice rejected code=%s", e.code)
        return {"ok": False, "code": e.code}
    except Exception:
        logger.exception("[Star] google notice failed")
        return JSONResponse(status_code=503, content={"ok": False})


class UnblockIn(BaseModel):
    user_id: str
    note: Optional[str] = None


@admin_router.get("/refund-strikes")
async def admin_refund_strikes(user_id: str = Query(...), current_user=Depends(get_admin_user)):
    """고객센터용: 이 회원(같은 CI 포함)의 '쓴 뒤 환불' 기록과 지금 구매 가능 여부."""
    ci = await _ci_of(user_id)
    d = get_mongo()
    key = _person_key(user_id, ci)
    items = []
    async for s in d[STRIKES].find({"key": {"$in": list({key, "user:" + user_id})}}).sort("at", -1):
        items.append({"purchase_id": s["_id"], "user_id": s["user_id"], "reason": s.get("reason"),
                      "at": _aware(s["at"]).isoformat()})
    ub = await d[UNBLOCKS].find_one({"_id": key})
    return {"strikes": items, "counted": await refund_strike_count(user_id, ci),
            "unblocked_at": _aware(ub["at"]).isoformat() if ub else None,
            "eligibility": await purchase_eligibility(user_id)}


@admin_router.post("/unblock")
async def admin_unblock(body: UnblockIn, current_user=Depends(get_admin_user)):
    """고객센터 확인 뒤 구매 제한 풀기 — 지금까지의 환불 기록은 더 이상 세지 않는다."""
    ci = await _ci_of(body.user_id)
    key = _person_key(body.user_id, ci)
    await get_mongo()[UNBLOCKS].update_one(
        {"_id": key},
        {"$set": {"at": datetime.now(timezone.utc), "by": str(current_user.get("id")), "note": body.note,
                  "user_id": body.user_id}}, upsert=True)
    logger.warning("[Star] purchase unblocked user=%s by=%s", body.user_id[:8], str(current_user.get("id"))[:8])
    return {"ok": True, "eligibility": await purchase_eligibility(body.user_id)}


@admin_router.post("/sync-google-voided")
async def admin_sync_google_voided(days: int = Query(30, ge=1, le=30), current_user=Depends(get_admin_user)):
    try:
        return await sync_google_voided(days)
    except StarError as e:
        return _err(e)

"""★(영상 단위) 지갑 — 인앱결제로 충전하는 유료 화폐 (대표 확정 2026-12-18).

기존 ⭐ 포인트(point_balances, 앞으로 ♪ 음표)와 **완전히 다른 잔액**이다. 섞지 않는다.

잔액 종류 두 가지
  - stars   : 돈 주고 산 ★
  - coupons : 묶음 상품 덤 쿠폰 (쿠폰 1장 = ★1, 영상 1편)
  - event   : 이벤트로 받은 ★ (12-19 추가, 환불 회수 대상 아님)

설계 — 트랜잭션 없이 중복 지급·중복 차감을 막는다
  `star_ledger` 한 컬렉션이 원본이다. 문서 하나 = 잔액 변화 하나.
    { user_id, seq, kind, ref, stars, coupons, stars_after, coupons_after, ... }
  - 유니크 (user_id, seq): 사람마다 1,2,3… 차례로만 들어간다. 동시에 두 요청이 같은 seq 를 쓰면
    하나는 DuplicateKey → 최신 잔액을 다시 읽고 재시도. 그래서 잔액 계산이 항상 직렬이다.
  - 유니크 ref: 같은 일은 한 번만. purchase:<구매ID> · refund:<구매ID> · spend:<작업ID> · spend_cancel:<작업ID>
    → 같은 영수증이 두 번, 같은 환불 알림이 열 번 와도 한 번만 반영된다.
  - 지금 잔액 = 그 사람의 마지막 seq 문서의 stars_after / coupons_after.
  insert_one 한 번이 곧 지급·차감이라, 중간에 서버가 죽어도 '반만 된' 상태가 없다.

  `star_purchases` 는 영수증 기록(어느 스토어 어느 거래를 누구에게 줬는지, 환불됐는지).
    _id = "apple:<transactionId>" / "google:<purchaseToken>"

환불 회수
  산 만큼(★ + 덤 쿠폰) 그대로 뺀다. 이미 써 버렸으면 잔액이 음수가 될 수 있다(빚).
  음수인 동안은 쓸 수 없다. 앱은 0 으로 보여 준다(display_*).

쓰기(차감) — 반복 영상 기능에서 쓸 틀
  spend(user_id, ref="video:<작업ID>") / cancel_spend(...) 실패 시 되돌림.
  차감 순서는 SPEND_ORDER = 이벤트 ★ → 덤 쿠폰 → 산 ★ (대표 12-19 확정).
"""

import logging
from datetime import datetime, timezone
from typing import Optional

from pymongo import DESCENDING
from pymongo.errors import DuplicateKeyError

from ..database.mongodb import get_mongo

logger = logging.getLogger(__name__)

LEDGER = "star_ledger"
PURCHASES = "star_purchases"

# 상품 (12-18 대표 확정). 상품 ID 는 제안 — 스토어 등록은 대표님이 같은 ID 로 한다.
PRODUCTS = {
    "star_1": {"stars": 1, "coupons": 0, "price_krw": 4990},
    "star_3": {"stars": 3, "coupons": 1, "price_krw": 14970},
    "star_5": {"stars": 5, "coupons": 2, "price_krw": 24950},
    "star_10": {"stars": 10, "coupons": 3, "price_krw": 49900},
}

# 차감 순서 (대표 12-19 확정): 이벤트 ★ → 덤 쿠폰 → 산 ★
#   산 ★을 맨 끝에 써야 환불 때 회수할 것이 남아 있을 가능성이 크다.
SPEND_ORDER = ("event", "coupons", "stars")
_BUCKETS = ("stars", "coupons", "event")
_MAX_RETRY = 8
_indexes_ready = False


class StarError(Exception):
    """사용자에게 보여 줄 수 있는 문장을 담는다."""

    def __init__(self, message: str, code: str = "error", status: int = 400):
        super().__init__(message)
        self.message = message
        self.code = code
        self.status = status


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _db(db=None):
    return db if db is not None else get_mongo()


async def ensure_indexes(db=None) -> None:
    global _indexes_ready
    if _indexes_ready and db is None:
        return
    d = _db(db)
    await d[LEDGER].create_index([("user_id", 1), ("seq", 1)], unique=True)
    await d[LEDGER].create_index("ref", unique=True)
    await d[LEDGER].create_index([("user_id", 1), ("created_at", -1)])
    await d[PURCHASES].create_index([("user_id", 1), ("created_at", -1)])
    await d[PURCHASES].create_index("order_id", sparse=True)
    await d[PURCHASES].create_index("original_transaction_id", sparse=True)
    if db is None:
        _indexes_ready = True


async def _last(d, user_id: str) -> Optional[dict]:
    return await d[LEDGER].find_one({"user_id": user_id}, sort=[("seq", DESCENDING)])


def _balance_of(last: Optional[dict]) -> dict:
    stars = int((last or {}).get("stars_after", 0))
    coupons = int((last or {}).get("coupons_after", 0))
    event = int((last or {}).get("event_after", 0))   # 이벤트로 받은 ★ (12-19 추가, 예전 줄엔 없음 = 0)
    return {
        "stars": stars,
        "coupons": coupons,
        "event": event,
        "total": stars + coupons + event,
        # 화면용: 빚(음수)은 0 으로 보인다. 쓸 수 있는지는 total > 0 으로 판단.
        "display_stars": max(0, stars),
        "display_coupons": max(0, coupons),
        "display_event": max(0, event),
        "in_debt": stars < 0 or coupons < 0 or event < 0,
    }


async def get_balance(user_id: str, db=None) -> dict:
    d = _db(db)
    await ensure_indexes(db)
    return _balance_of(await _last(d, str(user_id)))


async def _append(d, user_id: str, kind: str, ref: str, stars, coupons: int = 0,
                  extra: Optional[dict] = None, check=None, event: int = 0) -> dict:
    """ledger 에 한 줄 추가. 이미 같은 ref 가 있으면 그 줄을 돌려준다(applied=False).

    check(balance) 가 StarError 를 던지면 추가하지 않는다(잔액 부족 등).
    stars 가 callable 이면 balance 를 받아 (stars, coupons, event) 변화량을 돌려준다(차감 순서).
    """
    user_id = str(user_id)
    for _ in range(_MAX_RETRY):
        existing = await d[LEDGER].find_one({"ref": ref})
        if existing:
            return {"applied": False, "entry": existing}
        last = await _last(d, user_id)
        bal = _balance_of(last)
        if check:
            check(bal)
        r = stars(bal) if callable(stars) else (stars, coupons, event)
        ds, dc, de = r[:3]
        more = r[3] if len(r) > 3 else None  # 잔액을 보고 정한 기록(예: used_before_refund)
        doc = {
            "user_id": user_id,
            "seq": int((last or {}).get("seq", 0)) + 1,
            "kind": kind,
            "ref": ref,
            "stars": int(ds),
            "coupons": int(dc),
            "event": int(de),
            "stars_after": bal["stars"] + int(ds),
            "coupons_after": bal["coupons"] + int(dc),
            "event_after": bal["event"] + int(de),
            "created_at": _now(),
        }
        if extra:
            doc.update(extra)
        if more:
            doc.update(more)
        try:
            await d[LEDGER].insert_one(doc)
            return {"applied": True, "entry": doc}
        except DuplicateKeyError:
            # seq 충돌(동시 요청) 또는 ref 충돌(같은 일 중복) — 다시 읽고 판단
            continue
    raise StarError("잠시 후 다시 시도해 주세요.", code="busy", status=503)


# ---------------------------------------------------------------------------
# 충전 (영수증 확인이 끝난 거래만 들어온다)
# ---------------------------------------------------------------------------

async def grant_purchase(*, user_id: str, platform: str, purchase_id: str, product_id: str,
                         verified: dict, db=None) -> dict:
    """확인된 구매를 지급. 같은 purchase_id 는 한 번만.

    purchase_id: "apple:<transactionId>" / "google:<purchaseToken>"
    verified: 스토어에서 받은 확인 결과 요약(environment, order_id, original_transaction_id, test …)
    돌려줌: {granted: bool(이번에 새로 줬는지), balance, purchase}
    """
    d = _db(db)
    await ensure_indexes(db)
    user_id = str(user_id)
    prod = PRODUCTS.get(product_id)
    if not prod:
        raise StarError("판매하지 않는 상품이에요.", code="unknown_product")

    now = _now()
    rec = {
        "_id": purchase_id,
        "user_id": user_id,
        "platform": platform,
        "product_id": product_id,
        "stars": prod["stars"],
        "coupons": prod["coupons"],
        "price_krw": prod["price_krw"],
        "status": "granted",
        "environment": verified.get("environment"),
        "test": bool(verified.get("test")),
        "order_id": verified.get("order_id"),
        "original_transaction_id": verified.get("original_transaction_id"),
        "purchased_at": verified.get("purchased_at"),
        "created_at": now,
    }
    rec = {k: v for k, v in rec.items() if v is not None}
    try:
        await d[PURCHASES].insert_one(rec)
    except DuplicateKeyError:
        prev = await d[PURCHASES].find_one({"_id": purchase_id})
        if prev and prev.get("user_id") != user_id:
            # 다른 계정이 이미 받은 영수증 — 지급하지 않는다(영수증 돌려쓰기 방지)
            logger.warning("[Star] purchase %s owned by another user", purchase_id[:24])
            raise StarError("다른 계정에서 이미 받은 결제예요. 고객센터로 문의해 주세요.",
                            code="owned_by_other", status=409)
        rec = prev or rec

    if rec.get("status") == "refunded":
        # 환불된 영수증을 다시 보내도 주지 않는다
        return {"granted": False, "refunded": True, "balance": await get_balance(user_id, db), "purchase": rec}

    res = await _append(
        d, user_id, "purchase", "purchase:" + purchase_id,
        prod["stars"], prod["coupons"],
        extra={"product_id": product_id, "platform": platform, "purchase_id": purchase_id,
               "test": bool(verified.get("test"))},
    )
    return {"granted": res["applied"], "refunded": False,
            "balance": await get_balance(user_id, db), "purchase": rec}


async def revoke_purchase(purchase_id: str, *, reason: str = "refund", db=None) -> dict:
    """환불·취소된 구매를 회수. 같은 구매는 한 번만. 구매 기록이 없으면 아무 일도 안 함."""
    d = _db(db)
    await ensure_indexes(db)
    rec = await d[PURCHASES].find_one({"_id": purchase_id})
    if not rec:
        logger.info("[Star] revoke: unknown purchase %s", purchase_id[:24])
        return {"revoked": False, "reason": "unknown_purchase"}
    user_id = rec["user_id"]
    # 지급이 실제로 됐을 때만 회수(지급 전에 환불되면 지급 줄이 없으니 회수할 것도 없음)
    granted = await d[LEDGER].find_one({"ref": "purchase:" + purchase_id})
    await d[PURCHASES].update_one(
        {"_id": purchase_id, "status": {"$ne": "refunded"}},
        {"$set": {"status": "refunded", "refunded_at": _now(), "refund_reason": reason}},
    )
    if not granted:
        return {"revoked": False, "reason": "not_granted", "user_id": user_id}
    gs, gc = int(granted["stars"]), int(granted["coupons"])

    def delta(bal):
        # "★을 쓴 뒤 환불"인지 — 환불 직전 잔액으로 이 결제분(산 ★·덤 쿠폰)을 다 거둘 수 없으면 쓴 것으로 본다.
        # (대표 12-19: 쓰지 않은 ★의 청약철회는 세지 않는다)
        used = bal["stars"] < gs or bal["coupons"] < gc
        return (-gs, -gc, 0, {"used_before_refund": used})

    res = await _append(
        d, user_id, "refund", "refund:" + purchase_id, delta,
        extra={"product_id": rec.get("product_id"), "platform": rec.get("platform"),
               "purchase_id": purchase_id, "reason": reason},
    )
    used = bool(res["entry"].get("used_before_refund"))
    bal = await get_balance(user_id, db)
    if bal["in_debt"]:
        logger.warning("[Star] user %s in debt after refund %s", str(user_id)[:8], purchase_id[:24])
    return {"revoked": res["applied"], "user_id": user_id, "balance": bal, "used_before_refund": used}


# ---------------------------------------------------------------------------
# 쓰기(차감) 틀 — 반복 영상 기능에서 부른다
# ---------------------------------------------------------------------------

def _split_spend(amount: int):
    """SPEND_ORDER 차례로 깎는다. 돌려줌: (stars, coupons, event) 변화량(음수). 모자라면 마지막 칸이 음수."""
    def f(bal):
        left = amount
        use = {b: 0 for b in _BUCKETS}
        for b in SPEND_ORDER:
            take = min(left, max(0, bal[b]))
            use[b] = take
            left -= take
        use[SPEND_ORDER[-1]] += left  # 모자란 만큼(check 가 미리 막는다)
        return (-use["stars"], -use["coupons"], -use["event"])
    return f


async def grant_event(user_id: str, ref: str, *, amount: int, note: Optional[str] = None, db=None) -> dict:
    """이벤트 ★ 지급 틀(돌림판·보상 등). ref(예: "event:<이벤트ID>:<user>")가 같으면 한 번만.
    환불 회수 대상이 아니고, 쓸 때 가장 먼저 쓴다."""
    if amount <= 0:
        raise StarError("잘못된 요청이에요.")
    d = _db(db)
    await ensure_indexes(db)
    res = await _append(d, user_id, "event", "event:" + ref, 0, 0, event=amount,
                        extra={"note": note} if note else None)
    return {"granted": res["applied"], "balance": await get_balance(user_id, db)}


async def spend(user_id: str, ref: str, *, amount: int = 1, note: Optional[str] = None, db=None) -> dict:
    """★ 차감. ref(예: "video:<작업ID>")가 같으면 한 번만 깎는다.

    잔액이 모자라면 StarError(code="insufficient", status=402).
    """
    if amount <= 0:
        raise StarError("잘못된 요청이에요.")
    d = _db(db)
    await ensure_indexes(db)

    def check(bal):
        if bal["in_debt"] or bal["total"] < amount:
            raise StarError("★이 모자라요. 충전한 뒤 다시 해 주세요.", code="insufficient", status=402)
        split = _split_spend(amount)(bal)
        if bal["stars"] + split[0] < 0 or bal["coupons"] + split[1] < 0 or bal["event"] + split[2] < 0:
            raise StarError("★이 모자라요. 충전한 뒤 다시 해 주세요.", code="insufficient", status=402)

    res = await _append(d, user_id, "spend", "spend:" + ref, _split_spend(amount), None,
                        extra={"note": note} if note else None, check=check)
    return {"spent": res["applied"], "entry": res["entry"], "balance": await get_balance(user_id, db)}


async def cancel_spend(user_id: str, ref: str, *, db=None) -> dict:
    """spend 를 되돌림(영상 만들기 실패 등). 쓴 그대로(★/쿠폰 비율 그대로) 돌려준다. 한 번만."""
    d = _db(db)
    await ensure_indexes(db)
    spent = await d[LEDGER].find_one({"ref": "spend:" + ref, "user_id": str(user_id)})
    if not spent:
        return {"cancelled": False, "reason": "not_spent"}
    res = await _append(d, user_id, "spend_cancel", "spend_cancel:" + ref,
                        -int(spent["stars"]), -int(spent["coupons"]), event=-int(spent.get("event", 0)))
    return {"cancelled": res["applied"], "balance": await get_balance(user_id, db)}


# ---------------------------------------------------------------------------
# 내역
# ---------------------------------------------------------------------------

_KIND_LABEL = {
    "purchase": "충전",
    "refund": "환불 회수",
    "spend": "영상 만들기",
    "spend_cancel": "사용 취소",
    "event": "이벤트 ★",
}


async def history(user_id: str, *, limit: int = 30, before_seq: Optional[int] = None, db=None) -> list:
    d = _db(db)
    await ensure_indexes(db)
    q = {"user_id": str(user_id)}
    if before_seq:
        q["seq"] = {"$lt": int(before_seq)}
    cur = d[LEDGER].find(q).sort("seq", DESCENDING).limit(max(1, min(int(limit), 100)))
    out = []
    async for e in cur:
        out.append({
            "seq": e["seq"],
            "kind": e["kind"],
            "label": _KIND_LABEL.get(e["kind"], e["kind"]),
            "stars": e["stars"],
            "coupons": e["coupons"],
            "stars_after": e["stars_after"],
            "coupons_after": e["coupons_after"],
            "event": e.get("event", 0),
            "event_after": e.get("event_after", 0),
            "product_id": e.get("product_id"),
            "created_at": e["created_at"].isoformat() if hasattr(e.get("created_at"), "isoformat") else None,
        })
    return out

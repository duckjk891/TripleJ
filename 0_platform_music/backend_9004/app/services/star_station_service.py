"""
v3.388 별 제작소(구 명칭 충전소) — 시간이 지나면 차오르는 ⭐ (대표 확정 2026-10-21).

STAR_STATION_CYCLE_SECONDS(2시간)에 걸쳐 차오르고, 다 차면 STAR_STATION_REWARD(⭐5)를 받을 수 있다.
받으면 그 시각부터 0에서 다시 찬다. 안 받으면 다 찬 상태로 멈춘다(쌓이지 않음).
주기·금액은 이 두 상수만 고치면 된다 — 앱 문구는 응답의 cycle_seconds·reward 를 쓴다.

시간 계산·지급은 모두 서버 시각 기준(폰 시계 무관). 처음 쓰는 사람은 첫 조회 시점부터 찬다.

중복 지급 방지(2중):
  1) star_station 문서의 started_at 조건부 갱신(find_one_and_update, started_at <= now - 주기)
     — 단일 문서 원자 연산이라 동시 요청·연타 중 하나만 통과한다.
  2) point_events 유니크(user, action, track_id, day) — track_id = 이번 주기 시작 시각(cycle_<epoch ms>).

Collections:
  - star_station (user_id 유니크): started_at(이번 주기 시작, UTC), last_claim_at, claims
  - point_events / point_balances: action="star_station" 으로 기존 credit_points 재사용
"""

import logging
from datetime import datetime, timedelta, timezone

from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from ..database.mongodb import get_mongo
from . import points_service

logger = logging.getLogger(__name__)

STAR_STATION_ACTION = "star_station"
STAR_STATION_CYCLE_SECONDS = 2 * 60 * 60  # 2시간
STAR_STATION_REWARD = 5                   # ⭐5

# 받은 직후 다른 기기·연타 요청이 오면 '이미 받았어요' 안내로 구분하는 시간
_RECENT_CLAIM_SECONDS = 5 * 60

_indexes_ready = False


async def ensure_star_station_indexes():
    global _indexes_ready
    if _indexes_ready:
        return
    await get_mongo().star_station.create_index("user_id", unique=True)
    _indexes_ready = True


def _now() -> datetime:
    # Mongo 는 밀리초까지만 저장 — 조건부 갱신(started_at == now) 비교가 맞도록 미리 자른다
    n = datetime.now(timezone.utc)
    return n.replace(microsecond=(n.microsecond // 1000) * 1000)


def _aware(dt: datetime) -> datetime:
    # motor 는 tz 없는 UTC datetime 을 돌려준다
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _remain_text(seconds: int) -> str:
    minutes = max(1, (seconds + 59) // 60)
    h, m = divmod(minutes, 60)
    if h and m:
        return "{}시간 {}분".format(h, m)
    if h:
        return "{}시간".format(h)
    return "{}분".format(m)


def _state(doc: dict, now: datetime) -> dict:
    started = _aware(doc["started_at"])
    elapsed = (now - started).total_seconds()
    elapsed = max(0.0, min(float(STAR_STATION_CYCLE_SECONDS), elapsed))
    remaining = int(round(STAR_STATION_CYCLE_SECONDS - elapsed))
    return {
        "cycle_seconds": STAR_STATION_CYCLE_SECONDS,
        "reward": STAR_STATION_REWARD,
        "started_at": started.isoformat(),
        "ready_at": (started + timedelta(seconds=STAR_STATION_CYCLE_SECONDS)).isoformat(),
        "server_now": now.isoformat(),
        "elapsed_seconds": int(elapsed),
        "remaining_seconds": remaining,
        "progress": round(elapsed / STAR_STATION_CYCLE_SECONDS, 4),
        "ready": remaining <= 0,
    }


async def _get_or_start(user_id: str, now: datetime) -> dict:
    """문서가 없으면 지금부터 차기 시작(upsert)."""
    mongo = get_mongo()
    try:
        doc = await mongo.star_station.find_one_and_update(
            {"user_id": user_id},
            {"$setOnInsert": {"user_id": user_id, "started_at": now, "claims": 0, "created_at": now}},
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )
    except DuplicateKeyError:  # 첫 조회 동시 요청 — 먼저 만든 쪽 사용
        doc = await mongo.star_station.find_one({"user_id": user_id})
    return doc


async def get_status(user_id: str) -> dict:
    await ensure_star_station_indexes()
    now = _now()
    doc = await _get_or_start(user_id, now)
    out = _state(doc, now)
    logger.info(
        "[star-station] status user=%s ready=%s remaining=%ds",
        user_id[:8], out["ready"], out["remaining_seconds"],
    )
    return out


async def claim(user_id: str) -> dict:
    """다 찼으면 ⭐ 지급 + 지금부터 다시 차기. 한 주기에 1번만(원자적)."""
    await ensure_star_station_indexes()
    mongo = get_mongo()
    now = _now()
    threshold = now - timedelta(seconds=STAR_STATION_CYCLE_SECONDS)

    before = await mongo.star_station.find_one_and_update(
        {"user_id": user_id, "started_at": {"$lte": threshold}},
        {"$set": {"started_at": now, "last_claim_at": now, "updated_at": now}, "$inc": {"claims": 1}},
        return_document=ReturnDocument.BEFORE,
    )

    if before is None:
        # 아직 덜 찼거나, 방금 다른 요청(다른 기기·연타)이 받아 갔다
        doc = await _get_or_start(user_id, now)
        state = _state(doc, now)
        last = doc.get("last_claim_at")
        recently = bool(last) and (now - _aware(last)).total_seconds() < _RECENT_CLAIM_SECONDS
        if recently:
            code = "already_claimed"
            message = "이미 받은 스타예요. 다음 스타는 {} 뒤에 다 만들어져요.".format(_remain_text(state["remaining_seconds"]))
        else:
            code = "not_ready"
            message = "아직 스타가 만들어지는 중이에요. {} 남았어요.".format(_remain_text(state["remaining_seconds"]))
        logger.info(
            "[star-station] claim denied user=%s code=%s remaining=%ds",
            user_id[:8], code, state["remaining_seconds"],
        )
        return {
            "claimed": False,
            "awarded": 0,
            "code": code,
            "message": message,
            "balance": await points_service.get_balance(user_id),
            **state,
        }

    prev_started = _aware(before["started_at"])
    ref = "cycle_{}".format(int(prev_started.timestamp() * 1000))
    credited = await points_service.credit_points(
        user_id, STAR_STATION_ACTION, STAR_STATION_REWARD, ref=ref,
    )
    if not credited:
        # 지급 실패 — 타이머를 되돌려 다시 받을 수 있게(이 요청이 바꾼 값일 때만)
        await mongo.star_station.update_one(
            {"user_id": user_id, "started_at": now},
            {"$set": {"started_at": before["started_at"], "last_claim_at": before.get("last_claim_at"), "updated_at": _now()},
             "$inc": {"claims": -1}},
        )
        logger.error("[star-station] credit failed user=%s ref=%s — timer restored", user_id[:8], ref)
        raise RuntimeError("star_station credit failed")

    balance = await points_service.get_balance(user_id)
    state = _state({"started_at": now}, now)
    logger.info(
        "[star-station] CLAIMED user=%s +%d ref=%s balance=%d",
        user_id[:8], STAR_STATION_REWARD, ref, balance,
    )
    return {
        "claimed": True,
        "awarded": STAR_STATION_REWARD,
        "code": "claimed",
        "message": "⭐{} 받았어요! 다음 스타는 {} 뒤에 다 만들어져요.".format(
            STAR_STATION_REWARD, _remain_text(STAR_STATION_CYCLE_SECONDS)),
        "balance": balance,
        **state,
    }

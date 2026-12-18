"""크리스마스 캐롤 크루 이벤트(대표 2026-11-24) — 오늘 이후 만든 캐롤 → 공식 승인 → 곡마다 스타룰렛 1번.

- 신청: MAIDOL 에서 EVENT_FROM 이후 작곡해 발매한 내 공개곡. 신청하면 캐롤 크루에 자동 가입.
- 승인: 관리자(공식)가 캐롤인지 듣고 승인/반려. 승인되면 크루 플레이리스트에 담기고 스타룰렛 1번이 생긴다.
- 스타룰렛: 결과는 서버가 정한다(꽝 없음). 만 14세 미만은 추첨 대신 CHILD_REWARD 를 승인 때 바로 지급.

중복 방지
- 신청 문서 _id = generation_id → 작곡 1번(A·B)당 1곡, 지우고 다시 올려도 1번.
- 돌리기 = spin 'ready' → 'spun' 조건부 갱신(원자적) 뒤 credit_points(ref=generation_id, day='-') 유니크.
  지급이 중간에 끊기면 같은 신청을 다시 돌릴 때 '저장된 결과'로 이어서 지급(다시 뽑지 않음).

컬렉션: carol_submissions(위) · carol_event_config{_id: EVENT_ID, enabled, club_id, playlist_id}
"""
from __future__ import annotations

import logging
import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional

from bson import ObjectId
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from ..database.mongodb import get_mongo
from . import points_service

logger = logging.getLogger(__name__)

KST = timezone(timedelta(hours=9))
EVENT_ID = "xmas2026"
EVENT_TITLE = "크리스마스 스타룰렛"  # 대표 11-25
PLAYLIST_TITLE = "2026 MAIDOL 캐롤"
EVENT_FROM = datetime(2026, 11, 24, 0, 0, tzinfo=KST)  # 이 시각 이후 작곡한 곡만
SUBMIT_UNTIL = datetime(2026, 12, 25, 23, 59, 59, tzinfo=KST)
SPIN_UNTIL = datetime(2026, 12, 31, 23, 59, 59, tzinfo=KST)

SUBS = "carol_submissions"
CONFIG = "carol_event_config"
ACTION = "carol_wheel"

# (별, 확률 %) — 합 100. 화면의 확률 안내도 이 값을 그대로 쓴다.
WHEEL = ((5, 50), (10, 28), (15, 12), (20, 6), (50, 3), (100, 1))
EXPECTED = sum(a * w for a, w in WHEEL) / 100.0
CHILD_REWARD = 10  # 만 14세 미만 — 추첨 없이 고정
DAILY_LIMIT = 3    # 하루 신청 수(KST)
MIN_SECONDS = 60
TOTAL_CAP = 2500   # 이벤트 전체 별 상한(넘으면 새 신청을 닫음, 이미 낸 곡은 끝까지 지급)

PENDING, APPROVED, REJECTED = "pending", "approved", "rejected"
assert sum(w for _, w in WHEEL) == 100

_indexes_ready = False


async def ensure_indexes() -> None:
    global _indexes_ready
    if _indexes_ready:
        return
    c = get_mongo()[SUBS]
    await c.create_index([("status", 1), ("created_at", 1)])
    await c.create_index([("user_id", 1), ("created_at", -1)])
    await c.create_index("track_id")
    _indexes_ready = True


def aware(dt) -> Optional[datetime]:
    if not isinstance(dt, datetime):
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def iso(dt) -> Optional[str]:
    a = aware(dt)
    return a.isoformat() if a else None


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def submit_open(cfg: dict, now: Optional[datetime] = None) -> bool:
    return bool(cfg.get("enabled")) and EVENT_FROM <= (now or now_utc()) <= SUBMIT_UNTIL


def spin_open(cfg: dict, now: Optional[datetime] = None) -> bool:
    return bool(cfg.get("enabled")) and EVENT_FROM <= (now or now_utc()) <= SPIN_UNTIL


async def get_config() -> dict:
    return await get_mongo()[CONFIG].find_one({"_id": EVENT_ID}) or {"_id": EVENT_ID, "enabled": False}


async def set_config(**fields) -> dict:
    return await get_mongo()[CONFIG].find_one_and_update(
        {"_id": EVENT_ID}, {"$set": {**fields, "updated_at": now_utc()}},
        upsert=True, return_document=ReturnDocument.AFTER)


async def budget() -> dict:
    """지급된 별 + 앞으로 나갈 예상(돌릴 수 있는 것·심사 중인 것)."""
    granted, waiting = 0, 0
    cur = get_mongo()[SUBS].find({"status": {"$in": [PENDING, APPROVED]}}, {"status": 1, "spin": 1, "amount": 1})
    async for d in cur:
        if d.get("status") == APPROVED and d.get("spin") in ("spun", "fixed"):
            granted += int(d.get("amount") or 0)
        else:
            waiting += 1
    return {"granted": granted, "waiting": waiting, "expected": granted + round(waiting * EXPECTED), "cap": TOTAL_CAP}


def track_problem(track: Optional[dict], gen: Optional[dict], user_id: str) -> Optional[tuple]:
    """(code, 안내) — 문제 없으면 None."""
    if not track or str(track.get("uploader_id")) != user_id:
        return "not_mine", "내가 발매한 곡만 업로드할 수 있어요."
    if track.get("is_public") is False or track.get("report_blinded") or track.get("age_blocked"):
        return "not_public", "공개된 곡만 업로드할 수 있어요."
    if not track.get("generation_id") or track.get("source_track_id"):
        return "not_generated", "MAIDOL에서 작곡한 곡만 업로드할 수 있어요. 직접 올린 음원과 Inst. 버전은 업로드할 수 없어요."
    if not gen or str(gen.get("user_id")) != user_id:
        return "not_generated", "MAIDOL에서 작곡한 곡만 업로드할 수 있어요."
    made, released = aware(gen.get("created_at")), aware(track.get("created_at"))
    if not made or not released or made < EVENT_FROM or released < EVENT_FROM:
        return "too_old", "11월 24일부터 새로 만든 곡만 업로드할 수 있어요."
    if float(track.get("duration_sec") or 0) < MIN_SECONDS:
        return "too_short", f"{MIN_SECONDS}초 이상인 곡만 업로드할 수 있어요."
    return None


_TRACK_FIELDS = {"title": 1, "uploader_id": 1, "uploader_nickname": 1, "artist_name": 1, "character_id": 1,
                 "cover_image_url": 1, "duration_sec": 1, "is_public": 1, "report_blinded": 1, "age_blocked": 1,
                 "generation_id": 1, "source_track_id": 1, "created_at": 1, "genre": 1, "lyrics": 1, "audio_url": 1,
                 "age_rating": 1}


async def load_track(track_id) -> Optional[dict]:
    if not ObjectId.is_valid(str(track_id)):
        return None
    return await get_mongo().tracks.find_one({"_id": ObjectId(str(track_id))}, _TRACK_FIELDS)


async def load_gen(generation_id) -> Optional[dict]:
    if not ObjectId.is_valid(str(generation_id or "")):
        return None
    return await get_mongo().generations.find_one({"_id": ObjectId(str(generation_id))}, {"user_id": 1, "created_at": 1})


async def eligible_tracks(user_id: str) -> list:
    """신청할 수 있는 내 곡(이미 낸 작곡은 제외, 반려된 곡은 다시 낼 수 있음)."""
    mongo = get_mongo()
    docs = await mongo.tracks.find(
        {"uploader_id": user_id, "generation_id": {"$exists": True, "$ne": None},
         "created_at": {"$gte": EVENT_FROM.astimezone(timezone.utc)}},
        _TRACK_FIELDS).sort("created_at", -1).to_list(length=50)
    used = {s["_id"] async for s in mongo[SUBS].find(
        {"user_id": user_id, "status": {"$in": [PENDING, APPROVED]}}, {"_id": 1})}
    out = []
    for d in docs:
        if str(d.get("generation_id")) in used:
            continue
        if track_problem(d, await load_gen(d.get("generation_id")), user_id) is None:
            out.append(d)
    return out


async def submitted_today(user_id: str, now: Optional[datetime] = None) -> int:
    start = (now or now_utc()).astimezone(KST).replace(hour=0, minute=0, second=0, microsecond=0)
    return await get_mongo()[SUBS].count_documents(
        {"user_id": user_id, "created_at": {"$gte": start.astimezone(timezone.utc)}})


async def submit(user_id: str, track: dict) -> Optional[dict]:
    """신청 저장. 이미 심사 중·승인된 작곡이면 None."""
    mongo = get_mongo()
    gid = str(track["generation_id"])
    fields = {"user_id": user_id, "track_id": str(track["_id"]), "title": track.get("title"), "status": PENDING,
              "created_at": now_utc(), "decided_at": None, "decided_by": None, "reason": None,
              "spin": None, "amount": None, "spun_at": None}
    # 반려된 작곡은 다시 낼 수 있다
    doc = await mongo[SUBS].find_one_and_update(
        {"_id": gid, "user_id": user_id, "status": REJECTED}, {"$set": fields}, return_document=ReturnDocument.AFTER)
    if doc:
        return doc
    try:
        await mongo[SUBS].insert_one({"_id": gid, "event": EVENT_ID, **fields})
    except DuplicateKeyError:
        return None
    return {"_id": gid, **fields}


async def decide(sub_id: str, admin_id: str, approve: bool, reason: Optional[str] = None,
                 child: bool = False) -> Optional[dict]:
    """심사 — pending 일 때만(동시 클릭 한 번만 통과)."""
    sets = {"status": APPROVED if approve else REJECTED, "decided_at": now_utc(), "decided_by": admin_id, "reason": reason}
    if approve:
        sets.update({"spin": "fixed", "amount": CHILD_REWARD} if child else {"spin": "ready"})
    return await get_mongo()[SUBS].find_one_and_update(
        {"_id": sub_id, "status": PENDING}, {"$set": sets}, return_document=ReturnDocument.AFTER)


def draw() -> int:
    r, acc = secrets.randbelow(100), 0
    for amount, weight in WHEEL:
        acc += weight
        if r < acc:
            return amount
    return WHEEL[0][0]


async def pay(sub: dict) -> bool:
    """저장된 결과를 지급(멱등). 이미 지급됐으면 True."""
    uid, gid, amount = sub["user_id"], sub["_id"], int(sub["amount"])
    if await points_service.credit_points(uid, ACTION, amount, ref=gid, day="-"):
        return True
    return bool(await get_mongo().point_events.find_one(
        {"user_id": uid, "action": ACTION, "track_id": gid, "day": "-"}, {"_id": 1}))


async def mark_paid(sub_id: str) -> None:
    await get_mongo()[SUBS].update_one({"_id": sub_id}, {"$set": {"paid": True}})


async def spin(user_id: str, sub_id: str) -> tuple:
    """(code, sub) — code: spun | already | not_ready | pay_failed"""
    mongo = get_mongo()
    sub = await mongo[SUBS].find_one_and_update(
        {"_id": sub_id, "user_id": user_id, "status": APPROVED, "spin": "ready"},
        {"$set": {"spin": "spun", "amount": draw(), "spun_at": now_utc()}}, return_document=ReturnDocument.AFTER)
    if sub is None:
        sub = await mongo[SUBS].find_one({"_id": sub_id, "user_id": user_id, "status": APPROVED, "spin": "spun"})
        if sub is None:
            return "not_ready", None
        if sub.get("paid"):
            return "already", sub
    # 방금 돌렸거나, 앞선 요청이 지급 전에 끊긴 경우 — 저장된 결과로 지급(멱등)
    if not await pay(sub):
        logger.error("[Carol] pay failed user=%s sub=%s", user_id[:8], sub_id[:8])
        return "pay_failed", sub
    await mark_paid(sub_id)
    return "spun", sub

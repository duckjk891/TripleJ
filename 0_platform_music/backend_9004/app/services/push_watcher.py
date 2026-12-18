"""푸시 감시 — 새 곡·낙서장·별 제작소·생성 완료 푸시(대표 2026-11-24).

기존 발매·글쓰기·생성 코드를 고치지 않고, 저장된 기록을 30초마다 보고 보낸다(단일 워커 전제).
- song  : 새로 공개된 곡 → 올린 사람의 팔로워 (연령 등급·차단·신고 가림 제외)
- diary : 낙서장 새 글(전체·팔로워 공개) → 팔로워. 어린이 계정 제외, 공식 계정 글 제외(공지는 notice_push)
- star  : 별 제작소가 다 참 → 본인. 별을 받기 전에는 다시 보내지 않음
- done  : 가사·곡·Inst.·커버·영상·아티스트 완성 → 본인. 앱이 이미 확인(acked/consumed)했으면 안 보냄
- dm    : 안 읽은 DM → 받는 사람(dm_push.py)
- 아침 8시~밤 10시(KST)에는 새 일이 있을 때마다 하나씩 보낸다(대표 11-24).
- 밤(10시~8시)의 song·diary·star 는 아침 8시로 미루고, 밤사이 쌓인 새 곡·낙서는 받는 사람별로 하나로 묶는다.

중복 방지: push_log._id(고유)를 먼저 저장한 것만 발송. 첫 실행 시각(push_watch_state) 이전 일은 보내지 않는다.
끄기: env PUSH_WATCH_KINDS (기본 "song,diary,star,done,dm", 빈 값 = 전부 끔).
"""
from __future__ import annotations

import asyncio
import logging
import os
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Optional

from pymongo.errors import DuplicateKeyError

from . import age_rating, expo_push, kids_policy, star_station_service, webpush
from .official import get_official_id

logger = logging.getLogger(__name__)

ALL_KINDS = ("song", "diary", "star", "done", "dm")
LOG = "push_log"
STATE = "push_watch_state"
LOOKBACK = timedelta(hours=12)     # 밤에 미룬 것을 아침에 보내기 위한 범위
SETTLE = timedelta(seconds=120)    # 올린 직후 비공개로 바꾸는 경우를 기다림
DONE_SETTLE = timedelta(seconds=45)  # 앱이 보고 있으면 이 사이에 확인 표시가 온다
DONE_LOOKBACK = timedelta(hours=2)
QUIET_START, QUIET_END = 22, 8
KST = timezone(timedelta(hours=9))
SEND_CONCURRENCY = 10
BATCH = 200

DONE_TEXT = {
    "lyrics": "가사가 완성됐어요",
    "music": "곡이 완성됐어요",
    "inst": "Inst. 버전이 완성됐어요",
    "cover": "커버 이미지가 완성됐어요",
    "cover_refine": "다듬은 커버가 완성됐어요",
    "video": "영상이 완성됐어요",
    "artist": "아티스트가 완성됐어요",
}


def kinds() -> set:
    raw = os.getenv("PUSH_WATCH_KINDS")
    if raw is None:
        return set(ALL_KINDS)
    return {k.strip() for k in raw.split(",")} & set(ALL_KINDS)


def is_quiet(now: datetime) -> bool:
    h = now.astimezone(KST).hour
    return h >= QUIET_START or h < QUIET_END


def _naive(dt: datetime) -> datetime:
    """Mongo 비교용 — tz 없는 UTC."""
    return dt.astimezone(timezone.utc).replace(tzinfo=None) if dt.tzinfo else dt


def _payload(body: str, tag: str, url: str = "/app") -> dict:
    return {"title": "MAIDOL", "body": body, "url": url, "tag": tag}


def _cut(s, n: int) -> str:
    s = " ".join(str(s or "").split())
    return s if len(s) <= n else s[: n - 1] + "…"


async def _epoch(mongo, now: datetime) -> datetime:
    await mongo[STATE].update_one({"_id": "epoch"}, {"$setOnInsert": {"at": _naive(now)}}, upsert=True)
    doc = await mongo[STATE].find_one({"_id": "epoch"})
    return doc["at"]


async def _claim(mongo, key: str, now: datetime, **extra) -> bool:
    try:
        await mongo[LOG].insert_one({"_id": key, "at": _naive(now), **extra})
        return True
    except DuplicateKeyError:
        return False


async def _unclaimed(mongo, docs: list, prefix: str) -> list:
    """이미 처리한 것을 한 번의 조회로 뺀다."""
    ids = [f"{prefix}:{d['_id']}" for d in docs]
    seen = {x["_id"] async for x in mongo[LOG].find({"_id": {"$in": ids}}, {"_id": 1})} if ids else set()
    return [d for d in docs if f"{prefix}:{d['_id']}" not in seen]


async def device_users(mongo) -> set:
    out = set()
    for coll in (expo_push.TOKENS, webpush.SUBS):
        async for d in mongo[coll].find({}, {"user_id": 1}):
            out.add(str(d.get("user_id")))
    return out


async def _active(conn, ids) -> dict:
    """활성 회원 {id: 닉네임}."""
    if not ids:
        return {}
    rows = await conn.fetch(
        "SELECT id::text AS id, nickname FROM users "
        "WHERE id::text = ANY($1) AND NOT is_banned AND account_status = 'active'",
        sorted(ids),
    )
    return {r["id"]: r["nickname"] for r in rows}


async def _followers(conn, authors) -> dict:
    out = defaultdict(set)
    if authors:
        rows = await conn.fetch(
            "SELECT followee_id::text AS a, follower_id::text AS f FROM follows WHERE followee_id::text = ANY($1)",
            sorted(authors),
        )
        for r in rows:
            if r["a"] != r["f"]:
                out[r["a"]].add(r["f"])
    return out


async def _blocked_pairs(mongo, authors) -> set:
    out = set()
    ids = sorted(authors)
    if ids:
        async for b in mongo.dm_blocks.find(
            {"$or": [{"blocker_id": {"$in": ids}}, {"blocked_id": {"$in": ids}}]},
            {"blocker_id": 1, "blocked_id": 1},
        ):
            x, y = str(b.get("blocker_id")), str(b.get("blocked_id"))
            out.add((x, y))
            out.add((y, x))
    return out


async def collect_social(mongo, conn, now: datetime, since: datetime, on: set, devices: set) -> dict:
    """{받는 사람: [(밤사이 일인가, payload), …]} — 새 곡·낙서장. 처리한 항목은 push_log 에 남긴다."""
    hi = _naive(now - SETTLE)
    songs, diaries = [], []
    if "song" in on:
        songs = [d async for d in mongo.tracks.find(
            {"is_public": True, "published_at": {"$gt": since, "$lte": hi}}).limit(BATCH)
            if not d.get("report_blinded") and not d.get("age_blocked")]
        songs = await _unclaimed(mongo, songs, "song")
    if "diary" in on:
        official = str(await get_official_id(conn) or "")
        diaries = [d async for d in mongo.feeds.find(
            {"kind": "feed", "created_at": {"$gt": since, "$lte": hi}}).limit(BATCH)
            if str(d.get("author_id")) != official and not d.get("report_blinded")
            and (d.get("visibility") in ("public", "followers")
                 or (d.get("visibility") is None and d.get("is_public") is not False))]
        diaries = await _unclaimed(mongo, diaries, "diary")
    if not songs and not diaries:
        return {}

    authors = {str(d.get("uploader_id")) for d in songs} | {str(d.get("author_id")) for d in diaries}
    names = await _active(conn, authors)
    followers = await _followers(conn, set(names))
    blocked = await _blocked_pairs(mongo, set(names))
    wanted = {f for fs in followers.values() for f in fs} & devices
    receivers = await _active(conn, wanted)

    out = defaultdict(list)
    for d in songs:
        a = str(d.get("uploader_id"))
        if not await _claim(mongo, f"song:{d['_id']}", now, author=a) or a not in names:
            continue
        p = _payload(f"{_cut(names[a], 20)}님이 새 곡을 올렸어요\n{_cut(d.get('title'), 60)}", f"maidol-song-{d['_id']}", f"/app?track={d['_id']}")
        for f in followers[a]:
            if f not in receivers or (a, f) in blocked:
                continue
            if age_rating.visible_to(d, await age_rating.viewer_max_rating(f), f):
                out[f].append((_at_night(d["published_at"]), p))
    for d in diaries:
        a = str(d.get("author_id"))
        if not await _claim(mongo, f"diary:{d['_id']}", now, author=a) or a not in names:
            continue
        p = _payload(f"{_cut(names[a], 20)}님이 낙서장에 새 글을 남겼어요", f"maidol-diary-{d['_id']}")
        for f in followers[a]:
            if f in receivers and (a, f) not in blocked and not await kids_policy.is_child_user(f):
                out[f].append((_at_night(d["created_at"]), p))
    return out


def _at_night(event_at: datetime) -> bool:
    """보낼 수 있게 된 때가 밤이었나 — 그래서 아침으로 미뤄진 일인가."""
    return is_quiet(event_at.replace(tzinfo=timezone.utc) + SETTLE)


def plan(items: list) -> list:
    """낮에 생긴 일은 하나씩, 밤사이 쌓인 일은 하나로 묶는다."""
    night = [p for at_night, p in items if at_night]
    return ([merge(night)] if night else []) + [p for at_night, p in items if not at_night]


def merge(items: list) -> dict:
    if len(items) == 1:
        return items[0]
    s = sum(1 for p in items if p["tag"].startswith("maidol-song-"))
    d = len(items) - s
    what = ", ".join(x for x in (f"새 곡 {s}개" if s else "", f"낙서 {d}개" if d else "") if x)
    return _payload(f"팔로우한 분들의 {what}가 올라왔어요", "maidol-social")


async def collect_star(mongo, conn, now: datetime, since: datetime, devices: set) -> dict:
    cycle = timedelta(seconds=star_station_service.STAR_STATION_CYCLE_SECONDS)
    reward = star_station_service.STAR_STATION_REWARD
    docs = [d async for d in mongo.star_station.find(
        {"started_at": {"$lte": _naive(now - cycle), "$gt": since - cycle}}).limit(BATCH * 5)
        if str(d.get("user_id")) in devices]
    active = await _active(conn, {str(d["user_id"]) for d in docs})
    out = {}
    for d in docs:
        u = str(d["user_id"])
        if u in active and await _claim(mongo, f"star:{u}:{int(d['started_at'].replace(tzinfo=timezone.utc).timestamp())}", now):
            out[u] = _payload(f"스타 제작소에서 스타 {reward}개가 다 만들어졌어요. 받으러 오세요!", "maidol-station")
    return out


async def collect_done(mongo, conn, now: datetime, since: datetime, devices: set) -> list:
    lo, hi = max(since, _naive(now - DONE_LOOKBACK)), _naive(now - DONE_SETTLE)
    win = {"$gt": lo, "$lte": hi}
    found = []
    async for d in mongo.gen_jobs.find(
            {"status": "done", "consume_tracked": True, "acked_at": None, "completed_at": win}).limit(BATCH):
        found.append((str(d.get("kind")), d))
    async for d in mongo.generations.find(
            {"status": "completed", "consume_tracked": True, "acked_at": None, "point_ref": {"$ne": None},
             "guest": {"$ne": True}, "completed_at": win}).limit(BATCH):
        if not d.get("result_track_id"):
            found.append(("music", d))
    async for d in mongo.inst_jobs.find(
            {"status": "completed", "consume_tracked": True, "acked_at": None, "updated_at": win}).limit(BATCH):
        found.append(("inst", d))
    async for d in mongo.character_jobs.find(
            {"status": "done", "consume_tracked": True, "consumed_at": {"$exists": False},
             "completed_at": win}).limit(BATCH):
        found.append(("artist", d))
    found = [(k, d) for k, d in found if k in DONE_TEXT and str(d.get("user_id")) in devices]
    active = await _active(conn, {str(d["user_id"]) for _, d in found})
    out = []
    for k, d in found:
        u = str(d["user_id"])
        if u in active and await _claim(mongo, f"done:{k}:{d['_id']}", now):
            out.append((u, _payload(f"{DONE_TEXT[k]}. 확인해 보세요!", f"maidol-done-{k}-{d['_id']}")))
    return out


async def _send_all(pairs: list) -> None:
    sem = asyncio.Semaphore(SEND_CONCURRENCY)

    async def one(uid, payload):
        async with sem:
            await webpush.send_to_user(uid, payload)  # 웹 + 앱(Expo) 함께, never raises

    await asyncio.gather(*[one(u, p) for u, p in pairs], return_exceptions=True)


async def collect(mongo, conn, now: datetime) -> list:
    on = kinds()
    if not on:
        return []
    epoch = await _epoch(mongo, now)
    since = max(epoch, _naive(now - LOOKBACK))
    devices = await device_users(mongo)
    pairs = []
    if "done" in on:
        pairs += await collect_done(mongo, conn, now, since, devices)
    if "dm" in on:
        pairs += await _collect_dm(mongo, conn, now, devices)
    if not is_quiet(now):
        social = await collect_social(mongo, conn, now, since, on, devices)
        pairs += [(u, p) for u, items in social.items() for p in plan(items)]
        if "star" in on:
            pairs += list((await collect_star(mongo, conn, now, since, devices)).items())
    return pairs


async def _collect_dm(mongo, conn, now: datetime, devices: set) -> list:
    """DM 쪽이 실패해도 다른 푸시는 그대로 나가게 한다."""
    try:
        from . import dm_push
        if is_quiet(now):
            await dm_push.ensure_epoch(mongo, now)
            return []
        return await dm_push.collect(mongo, conn, now, devices)
    except Exception:
        logger.exception("[PushWatch] dm failed")
        return []


async def deliver(pairs: list) -> None:
    if pairs:
        await _send_all(pairs)
        logger.info("[PushWatch] sent=%d tags=%s", len(pairs),
                    ",".join(sorted({"-".join(p["tag"].split("-")[:2]) for _, p in pairs})))


async def tick(mongo, conn, now: Optional[datetime] = None) -> int:
    pairs = await collect(mongo, conn, now or datetime.now(timezone.utc))
    await deliver(pairs)
    return len(pairs)


async def ensure_indexes(mongo) -> None:
    await mongo[LOG].create_index("at", expireAfterSeconds=30 * 24 * 3600)
    await mongo.star_station.create_index("started_at")
    await mongo.feeds.create_index([("kind", 1), ("created_at", -1)])
    await mongo.gen_jobs.create_index([("status", 1), ("completed_at", -1)])
    await mongo.generations.create_index([("status", 1), ("completed_at", -1)])
    from . import dm_push
    await dm_push.ensure_indexes(mongo)


async def watch_loop(interval: int = 30) -> None:
    from ..database import postgres
    from ..database.mongodb import get_mongo

    await asyncio.sleep(20)
    try:
        await ensure_indexes(get_mongo())
    except Exception:
        logger.exception("[PushWatch] index failed")
    while True:
        try:
            async with postgres._pool.acquire() as conn:
                pairs = await collect(get_mongo(), conn, datetime.now(timezone.utc))
            await deliver(pairs)  # 발송 동안 DB 연결을 잡아 두지 않는다
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("[PushWatch] run failed")
        await asyncio.sleep(interval)

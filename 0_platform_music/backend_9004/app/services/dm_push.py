"""DM 휴대폰 푸시(앱 Expo + 웹) — 대표 2026-11-24 기준.

dm_service 는 고치지 않는다. push_watcher 가 30초마다 저장된 dm_messages 를 보고 보낸다.
그래서 앱·웹·관리자 웹·CS 스크립트(send_replies.py, 별도 프로세스) 어느 길로 보낸 DM 이든 나가고,
푸시가 실패해도 DM 전송에는 영향이 없다.

- 대상: 모든 DM(공식 답장 + 회원끼리). 받는 사람이 아직 안 읽은 것만.
- 제외: 수락 전 메시지 요청, 차단(어느 쪽이든), 정지·탈퇴 회원(보낸 쪽·받는 쪽), 받는 어린이 계정,
  공지 사본(notice_id), 삭제된 메시지, 받는 쪽이 공식 계정.
- 밤 10시~아침 8시(KST)에는 보내지 않고 8시에 안 읽은 대화마다 하나로 묶는다(밤인지는 push_watcher 가 판단).
- 같은 대화는 10분에 한 번. 그사이 쌓인 안 읽은 메시지는 '메시지 3개'로 묶는다.
- 잠금화면에는 보낸 사람만. 메시지 내용은 푸시에도 로그에도 싣지 않는다.

중복 방지: dm_push_state(_id=대화:받는 사람)를 먼저 저장한 것만 발송. 처음 켠 시각 이전 DM 은 보내지 않는다.
끄기: env PUSH_WATCH_KINDS 에서 dm 을 뺀다.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Optional

from bson import ObjectId
from bson.errors import InvalidId
from pymongo import ReturnDocument

from . import kids_policy
from .official import get_official_id

STATE = "dm_push_state"
EPOCH_ID = "epoch_dm"
SETTLE = timedelta(seconds=20)     # 대화방을 보고 있으면 이 사이에 읽음이 된다(앱은 8초마다 읽음 처리)
LOOKBACK = timedelta(hours=12)     # 밤 10시간 보류 + 여유
GAP = timedelta(minutes=10)        # 같은 대화 최소 간격
SCAN_MAX = 5000


def _naive(dt: datetime) -> datetime:
    """Mongo 비교용 — tz 없는 UTC."""
    return dt.astimezone(timezone.utc).replace(tzinfo=None) if dt.tzinfo else dt


def build_payload(cid: str, nickname: Optional[str], count: int, official: bool = False) -> dict:
    name = " ".join(str(nickname or "").split()) or "누군가"
    name = name if len(name) <= 20 else name[:19] + "…"
    who = "MAIDOL 공식 계정이" if official else f"{name}님이"
    what = "메시지를" if count <= 1 else f"메시지 {count}개를"
    return {"title": "MAIDOL", "body": f"{who} {what} 보냈어요", "url": "/app?open=dm", "tag": f"maidol-dm-{cid}"}


async def ensure_indexes(mongo) -> None:
    await mongo.dm_messages.create_index("created_at")
    await mongo[STATE].create_index("pushed_at", expireAfterSeconds=3 * 24 * 3600)


async def ensure_epoch(mongo, now: datetime) -> datetime:
    """처음 켠 시각. 밤에 켜도 그 뒤의 DM 은 아침에 나가도록 조용한 시간에도 부른다."""
    doc = await mongo.push_watch_state.find_one_and_update(
        {"_id": EPOCH_ID}, {"$setOnInsert": {"at": _naive(now)}}, upsert=True,
        return_document=ReturnDocument.AFTER)
    return doc["at"]


def _oid(v) -> Optional[ObjectId]:
    try:
        return ObjectId(str(v))
    except (InvalidId, TypeError):
        return None


async def _people(conn, ids) -> dict:
    """활성 회원 {id: (닉네임, 어린이인가)}."""
    rows = await conn.fetch(
        "SELECT id::text AS id, nickname, birth_date FROM users "
        "WHERE id::text = ANY($1) AND NOT is_banned AND account_status = 'active'",
        sorted(ids),
    )
    return {r["id"]: (r["nickname"], kids_policy.is_child_from_row(r["id"], r["birth_date"])) for r in rows}


async def _blocked(mongo, ids) -> set:
    out, uids = set(), sorted(ids)
    async for b in mongo.dm_blocks.find(
            {"$or": [{"blocker_id": {"$in": uids}}, {"blocked_id": {"$in": uids}}]},
            {"blocker_id": 1, "blocked_id": 1}):
        x, y = str(b.get("blocker_id")), str(b.get("blocked_id"))
        out |= {(x, y), (y, x)}
    return out


async def _claim(mongo, key: str, prev: Optional[dict], now: datetime, upto: datetime) -> bool:
    """이 대화의 차례를 먼저 잡은 쪽만 True."""
    new = {"pushed_at": _naive(now), "upto": upto}
    if prev is None:
        r = await mongo[STATE].update_one({"_id": key}, {"$setOnInsert": new}, upsert=True)
        return r.upserted_id is not None
    r = await mongo[STATE].update_one(
        {"_id": key, "upto": prev["upto"], "pushed_at": prev["pushed_at"]}, {"$set": new})
    return r.modified_count == 1


async def collect(mongo, conn, now: datetime, devices: set) -> list:
    """[(받는 사람, payload)] — 보낼 것을 고르고 차례를 잡는다."""
    since = max(await ensure_epoch(mongo, now), _naive(now - LOOKBACK))
    msgs = [m async for m in mongo.dm_messages.find(
        {"created_at": {"$gt": since, "$lte": _naive(now - SETTLE)}, "read": False,
         "deleted_at": None, "notice_id": None},
        {"conversation_id": 1, "sender_id": 1, "created_at": 1},
    ).sort("created_at", -1).limit(SCAN_MAX)]
    if not msgs:
        return []

    cids = {str(m.get("conversation_id")) for m in msgs}
    convs = {str(c["_id"]): c async for c in mongo.dm_conversations.find(
        {"_id": {"$in": [o for o in map(_oid, cids) if o]}},
        {"participants": 1, "status": 1, "accepted_at": 1})}
    official = str(await get_official_id(conn) or "")

    groups = defaultdict(list)  # (대화, 보낸 사람, 받는 사람) → [보낸 시각]
    for m in msgs:
        cid, sender = str(m.get("conversation_id")), str(m.get("sender_id"))
        c = convs.get(cid)
        parts = [str(p) for p in ((c or {}).get("participants") or [])]
        if not c or len(parts) != 2 or sender not in parts or c.get("status") == "pending":
            continue
        if isinstance(c.get("accepted_at"), datetime) and m["created_at"] < c["accepted_at"]:
            continue  # 메시지 요청 때 온 것 — 수락하며 이미 봤다
        receiver = parts[0] if parts[1] == sender else parts[1]
        if receiver in devices and receiver != official:
            groups[(cid, sender, receiver)].append(m["created_at"])
    if not groups:
        return []

    prevs = {s["_id"]: s async for s in mongo[STATE].find(
        {"_id": {"$in": [f"{cid}:{r}" for cid, _, r in groups]}})}
    due = []
    for (cid, sender, receiver), times in groups.items():
        prev = prevs.get(f"{cid}:{receiver}")
        if prev:
            if prev["pushed_at"] > _naive(now - GAP):
                continue
            times = [t for t in times if t > prev["upto"]]
        if times:
            due.append((cid, sender, receiver, prev, len(times), max(times)))
    if not due:
        return []

    people = await _people(conn, {d[1] for d in due} | {d[2] for d in due})
    blocked = await _blocked(mongo, {d[1] for d in due})
    out = []
    for cid, sender, receiver, prev, n, upto in due:
        if sender not in people or receiver not in people or people[receiver][1] or (sender, receiver) in blocked:
            continue
        if await _claim(mongo, f"{cid}:{receiver}", prev, now, upto):
            out.append((receiver, build_payload(cid, people[sender][0], n, official=sender == official)))
    return out

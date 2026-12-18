"""v3.474 발매 요청(대표 12-14 "이대로 만들어").

낙서장(일기)에 붙은 남의 발매 전 곡을 누르면 후렴 30초가 나오고, 앱이 [발매 요청하기] 팝업을 띄운다.
요청하면 곡 주인에게 앱 알림 + 휴대폰/웹 푸시가 한 번 가고, 주인의 내 음악 화면에 "발매 요청 N명"이 보인다.

Mongo `release_requests`: { _id: "<track_id>:<user_id>", track_id, user_id, owner_id, feed_id, created_at }
 - 한 사람이 같은 곡에 한 번만(_id 고유). 알림도 처음 한 번만.
 - 비공개로 돌린 곡도 낙서장에 붙어 있으면 대상(대표 12-14 제안 그대로).
"""
import logging
from datetime import datetime
from typing import Optional

from bson import ObjectId
from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse
from pymongo.errors import DuplicateKeyError

from ..auth import get_current_user
from ..database.mongodb import get_mongo
from ..database.postgres import get_pg

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/release-requests")
COLL = "release_requests"
_indexes_ready = False


def _short(v) -> str:
    return str(v)[:8]


async def _ensure_indexes(coll) -> None:
    global _indexes_ready
    if _indexes_ready:
        return
    await coll.create_index([("owner_id", 1), ("track_id", 1)])
    await coll.create_index([("user_id", 1), ("track_id", 1)])
    _indexes_ready = True


async def _diary_with_track(mongo, track_id: str) -> Optional[dict]:
    """그 곡이 붙어 있는 공개 낙서 하나(가장 최근). 없으면 None — 낙서장에서 보이는 곡만 요청할 수 있다."""
    q = {
        "kind": "feed",
        "$or": [{"blocks.track_id": track_id}, {"bgm_track_id": track_id}],
        "deleted_at": None,
        "report_blinded": {"$ne": True},
    }
    return await mongo.feeds.find_one(q, sort=[("created_at", -1)])


@router.post("/{track_id}")
async def request_release(track_id: str, current_user=Depends(get_current_user), conn=Depends(get_pg)):
    if not ObjectId.is_valid(track_id):
        return JSONResponse(status_code=400, content={"error": "곡을 찾을 수 없어요."})
    mongo = get_mongo()
    me = str(current_user["id"])
    track = await mongo.tracks.find_one(
        {"_id": ObjectId(track_id)}, {"title": 1, "uploader_id": 1, "is_public": 1, "report_blinded": 1})
    if not track or track.get("report_blinded"):
        return JSONResponse(status_code=404, content={"error": "곡을 찾을 수 없어요."})
    owner = str(track.get("uploader_id") or "")
    if track.get("is_public") is True:
        return {"requested": False, "released": True}
    if not owner or owner == me:
        return JSONResponse(status_code=400, content={"error": "내 곡에는 발매 요청을 할 수 없어요."})
    feed = await _diary_with_track(mongo, track_id)
    if not feed:
        return JSONResponse(status_code=404, content={"error": "곡을 찾을 수 없어요."})

    coll = mongo[COLL]
    try:
        await _ensure_indexes(coll)
    except Exception:
        logger.warning("[ReleaseRequest] index ensure failed", exc_info=True)
    already = False
    try:
        await coll.insert_one({
            "_id": f"{track_id}:{me}",
            "track_id": track_id,
            "user_id": me,
            "owner_id": owner,
            "feed_id": str(feed["_id"]),
            "created_at": datetime.utcnow(),
        })
    except DuplicateKeyError:
        already = True
    count = await coll.count_documents({"track_id": track_id})
    logger.info("[ReleaseRequest] %s user=%s track=%s owner=%s count=%d",
                "already" if already else "new", _short(me), _short(track_id), _short(owner), count)
    if not already:
        await _notify_owner(mongo, conn, owner=owner, me=me, track_id=track_id,
                            title=track.get("title") or "", feed_id=str(feed["_id"]))
    return {"requested": True, "already": already, "count": count}


async def _notify_owner(mongo, conn, *, owner: str, me: str, track_id: str, title: str, feed_id: str) -> None:
    """곡 주인에게 앱 알림 + 푸시(처음 요청 때만). 차단 관계면 보내지 않는다. 실패해도 요청은 유지."""
    try:
        try:
            from ..services.dm_service import _is_blocked_either
            if await _is_blocked_either(mongo, owner, me):
                logger.info("[ReleaseRequest] notify skip blocked owner=%s user=%s", _short(owner), _short(me))
                return
        except Exception:
            logger.warning("[ReleaseRequest] block check failed", exc_info=True)
        nick = await conn.fetchval("SELECT nickname FROM users WHERE id::text = $1", me) or "누군가"
        short_title = title if len(title) <= 40 else title[:39] + "…"
        preview = f"「{short_title}」 발매를 기다리고 있어요"
        # target_id = 낙서 id: 예전 앱은 알림을 누르면 그 낙서를 연다. 새 앱은 target_type 을 보고 내 음악으로 간다.
        await mongo.notifications.insert_one({
            "user_id": owner,
            "type": "release_request",
            "actor_id": me,
            "actor_nickname": nick,
            "target_id": feed_id,
            "target_type": "release_request",
            "track_id": track_id,
            "preview": preview[:120],
            "read": False,
            "created_at": datetime.utcnow(),
        })
        from ..services import webpush as _wp
        import asyncio as _aio
        _aio.create_task(_wp.send_to_user(owner, {
            "title": "MAIDOL",
            "body": f"{nick[:20]}님이 {preview}",
            "url": "/app",
            "tag": f"maidol-relreq-{track_id}",
        }))
        logger.info("[ReleaseRequest] notified owner=%s track=%s", _short(owner), _short(track_id))
    except Exception:
        logger.exception("[ReleaseRequest] notify failed owner=%s track=%s", _short(owner), _short(track_id))


@router.get("/status")
async def my_request_status(ids: str = Query(""), current_user=Depends(get_current_user)):
    """내가 요청한 곡 id 들(낙서장 카드의 '요청했어요' 표시용). ids = 쉼표로 구분, 최대 50개."""
    want = [i for i in ids.split(",") if ObjectId.is_valid(i)][:50]
    if not want:
        return {"requested": []}
    me = str(current_user["id"])
    docs = await get_mongo()[COLL].find({"user_id": me, "track_id": {"$in": want}}, {"track_id": 1}).to_list(length=50)
    return {"requested": [d["track_id"] for d in docs]}


@router.get("/received")
async def received_counts(current_user=Depends(get_current_user)):
    """내 곡별 발매 요청 수 — 아직 발매 전인 곡만. {counts: {track_id: n}}"""
    me = str(current_user["id"])
    mongo = get_mongo()
    rows = await mongo[COLL].aggregate([
        {"$match": {"owner_id": me}},
        {"$group": {"_id": "$track_id", "n": {"$sum": 1}}},
    ]).to_list(length=500)
    if not rows:
        return {"counts": {}}
    ids = [ObjectId(r["_id"]) for r in rows if ObjectId.is_valid(r["_id"])]
    unreleased = {str(t["_id"]) async for t in mongo.tracks.find(
        {"_id": {"$in": ids}, "is_public": {"$ne": True}}, {"_id": 1})}
    return {"counts": {r["_id"]: r["n"] for r in rows if r["_id"] in unreleased}}

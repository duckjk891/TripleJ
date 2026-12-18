"""어드민 피드 — MAIDOL 공식 계정 명의로 글 작성·댓글 답글·삭제.

사용자용 feeds.py / upload.py 핸들러를 공식 계정 세션으로 **그대로 호출**한다
(검증·팔로워 알림 팬아웃·댓글/답글 알림·이미지 재인코딩을 중복 구현하지 않기 위함).
공식 계정 = services.official.get_official_id (미시드면 503).

- GET    /api/admin/feeds                       피드 목록 (scope=official|all)
- GET    /api/admin/feeds/pending-comments      공식 계정 글에 달린, 아직 공식 답글이 없는 댓글
- POST   /api/admin/feeds                       공식 계정으로 글 작성 (text + 이미지 선택, multipart)
- DELETE /api/admin/feeds/{feed_id}             공식 계정 글 삭제
- GET    /api/admin/feeds/{feed_id}/comments    댓글 전체 (최대 500)
- POST   /api/admin/feeds/{feed_id}/comments    공식 계정으로 댓글/답글
- DELETE /api/admin/feeds/comments/{comment_id} 공식 계정 댓글 삭제
- v3.456 낙서장 관리: GET /diary · GET /diary/{id} · POST /diary/{id}/hide · POST /diary/{id}/pin (아래 [AdminDiary])
"""
import logging
import math
from datetime import datetime
from typing import List, Optional

from bson import ObjectId
from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, UploadFile
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from ..auth import get_admin_user
from ..database.mongodb import get_mongo
from ..database.postgres import get_pg
from ..services import notice_push
from ..services.official import get_official_id
from . import feeds as feeds_routes
from . import upload as upload_routes
from .admin import _log_admin_action

router = APIRouter(prefix="/api/admin/feeds", tags=["admin-feeds"])

logger = logging.getLogger(__name__)

MAX_IMAGES = 10


class AdminCommentBody(BaseModel):
    text: str
    parent_id: Optional[str] = None


async def _official_session(conn) -> Optional[dict]:
    """공식 계정을 사용자 핸들러에 넘길 세션 dict 로 (get_current_user 반환 형태와 동일 키)."""
    oid = await get_official_id(conn)
    if not oid:
        return None
    row = await conn.fetchrow(
        "SELECT id::text AS id, email, nickname, profile_image, role FROM users WHERE id::text = $1", oid
    )
    if not row:
        return None
    return {
        "id": row["id"], "email": row["email"], "nickname": row["nickname"],
        "profile_image": row["profile_image"], "role": row["role"] or "user",
    }


def _no_official():
    return JSONResponse(status_code=503, content={"error": "공식 계정이 설정되어 있지 않습니다."})


def _iso(v):
    return v.isoformat() if isinstance(v, datetime) else v


def _excerpt(doc: dict, n: int = 120) -> str:
    for b in doc.get("blocks") or []:
        if isinstance(b, dict) and b.get("type") == "text" and b.get("text"):
            return str(b["text"])[:n]
    return ""


@router.get("")
async def list_feeds(
    scope: str = "official",
    page: int = 1,
    limit: int = 20,
    current_admin=Depends(get_admin_user),
    conn=Depends(get_pg),
):
    page = max(1, page)
    limit = max(1, min(limit, 50))
    official = await _official_session(conn)
    if not official:
        return _no_official()
    mongo = get_mongo()
    query = {"author_id": official["id"]} if scope == "official" else {}
    total = await mongo.feeds.count_documents(query)
    docs = await mongo.feeds.find(query).sort("created_at", -1).skip((page - 1) * limit).limit(limit).to_list(length=limit)
    items = []
    for d in docs:
        images = [b.get("object_name") for b in d.get("blocks") or [] if isinstance(b, dict) and b.get("type") == "image"]
        items.append({
            "id": str(d["_id"]),
            "author_id": d.get("author_id"),
            "author_nickname": d.get("author_nickname"),
            "is_official": d.get("author_id") == official["id"],
            "kind": d.get("kind") or "feed",
            "title": d.get("title"),
            "excerpt": _excerpt(d, 200),
            "image_count": len(images),
            "first_image": images[0] if images else None,
            "like_count": int(d.get("like_count") or 0),
            "comment_count": int(d.get("comment_count") or 0),
            "is_public": bool(d.get("is_public", True)),
            "report_blinded": bool(d.get("report_blinded", False)),
            "created_at": _iso(d.get("created_at")),
        })
    return {
        "feeds": items,
        "official": {"id": official["id"], "nickname": official["nickname"]},
        "pagination": {"page": page, "limit": limit, "total": total, "totalPages": math.ceil(total / limit) if limit else 0},
    }


@router.get("/pending-comments")
async def pending_comments(limit: int = 50, current_admin=Depends(get_admin_user), conn=Depends(get_pg)):
    """공식 계정 글의 최상위 댓글 중 공식 계정 답글이 아직 없는 것 (최근순)."""
    official = await _official_session(conn)
    if not official:
        return _no_official()
    mongo = get_mongo()
    oid = official["id"]
    feed_docs = await mongo.feeds.find({"author_id": oid}, {"title": 1, "blocks": 1}).to_list(length=None)
    feed_map = {str(f["_id"]): f for f in feed_docs}
    if not feed_map:
        return {"comments": []}
    comments = await mongo.feed_comments.find(
        {"feed_id": {"$in": list(feed_map)}}
    ).sort("created_at", -1).to_list(length=None)
    answered = {c.get("parent_id") for c in comments if c.get("author_id") == oid and c.get("parent_id")}
    out = []
    for c in comments:
        cid = str(c["_id"])
        if c.get("parent_id") or c.get("author_id") == oid or cid in answered:
            continue
        f = feed_map.get(c.get("feed_id")) or {}
        out.append({
            "id": cid,
            "feed_id": c.get("feed_id"),
            "feed_title": f.get("title") or _excerpt(f, 40),
            "author_nickname": c.get("author_nickname"),
            "text": c.get("text"),
            "created_at": _iso(c.get("created_at")),
        })
        if len(out) >= limit:
            break
    return {"comments": out}


@router.post("", status_code=201)
async def create_official_feed(
    background_tasks: BackgroundTasks,
    text: str = Form(""),
    title: str = Form(""),
    images: Optional[List[UploadFile]] = File(None),
    current_admin=Depends(get_admin_user),
    conn=Depends(get_pg),
):
    official = await _official_session(conn)
    if not official:
        return _no_official()
    files = [f for f in (images or []) if f and f.filename]
    if len(files) > MAX_IMAGES:
        return JSONResponse(status_code=400, content={"error": f"사진은 최대 {MAX_IMAGES}장까지 올릴 수 있습니다."})

    blocks = []
    for f in files:
        res = await upload_routes.upload_feed_image(file=f, current_user=official)
        if isinstance(res, JSONResponse):
            return res
        blocks.append({"type": "image", "object_name": res["object_name"]})
    if text.strip():
        blocks.append({"type": "text", "text": text})

    body = feeds_routes.FeedBody(title=title.strip() or None, blocks=blocks, is_public=True, kind="feed")
    res = await feeds_routes.create_feed(body, current_user=official, conn=conn)
    if isinstance(res, JSONResponse):
        return res
    feed_id = res["feed"]["id"]
    # 공지('[MAIDOL 공지]'로 시작)면 알림을 켠 기기에 푸시 — 실패해도 글 게시는 그대로
    if notice_push.is_notice(title, text):
        try:
            targets = await notice_push.active_user_ids(conn)
            background_tasks.add_task(
                notice_push.send_notice, get_mongo(), targets, feed_id,
                notice_push.build_payload(feed_id, title, text),
            )
        except Exception:
            logger.exception("[admin-feeds] notice push schedule failed feed=%s", feed_id[:8])
    await _log_admin_action(
        conn, current_admin["id"], "official_feed_create", "feed", feed_id,
        {"text_len": len(text), "images": len(files)},
    )
    logger.info("[admin-feeds] create feed=%s admin=%s images=%d", feed_id[:8], str(current_admin["id"])[:8], len(files))
    return res


# ── v3.456 [AdminDiary] 낙서장 관리 (대표 11-29 "관리자 페이지에서 낙서장을 관리하는 곳") ──────────────
#  낙서 = feeds 문서 중 kind='feed' + diary_date 있음. 지우지 않고 '숨기기'(신고 블라인드 관행: is_public=False·report_blinded=True,
#  숨기기 전 공개 상태는 admin_hidden_prev 에 보관 → '되돌리기'로 그대로 복원). 공지 올리기 = notice_pinned(작성자 그대로, 공개 글만).
#  - GET  /api/admin/feeds/diary                 목록·요약 (filter, q=닉네임·글, page)
#  - GET  /api/admin/feeds/diary/{feed_id}       상세(쓴 순서 그대로 글·사진·곡) — 댓글은 기존 /{feed_id}/comments
#  - POST /api/admin/feeds/diary/{feed_id}/hide  {hidden: bool, reason?}
#  - POST /api/admin/feeds/diary/{feed_id}/pin   {pinned: bool}
import re as _re
from datetime import timedelta as _td, timezone as _tz

DIARY_FILTERS = ("all", "public", "followers", "private", "hidden", "with_song", "unreleased_song", "pinned")
_DIARY_BASE = {"kind": {"$in": ["feed", None]}, "diary_date": {"$nin": [None, ""]}}


class DiaryHideBody(BaseModel):
    hidden: bool
    reason: Optional[str] = None


class DiaryPinBody(BaseModel):
    pinned: bool


def _diary_visibility(d: dict) -> str:
    v = d.get("visibility")
    if v in ("public", "followers", "private"):
        return v
    return "public" if d.get("is_public") is not False else "private"


def _diary_track_ids(d: dict) -> list:
    ids = [b.get("track_id") for b in d.get("blocks") or [] if isinstance(b, dict) and b.get("type") == "track" and b.get("track_id")]
    if d.get("bgm_track_id"):
        ids.append(d["bgm_track_id"])
    out = []
    for t in ids:
        if t not in out:
            out.append(t)
    return out


async def _diary_track_map(mongo, docs: list) -> dict:
    ids = {t for d in docs for t in _diary_track_ids(d) if ObjectId.is_valid(t)}
    if not ids:
        return {}
    rows = await mongo.tracks.find(
        {"_id": {"$in": [ObjectId(t) for t in ids]}},
        {"title": 1, "is_public": 1, "publish_auto": 1, "cover_image_url": 1, "uploader_id": 1, "report_blinded": 1},
    ).to_list(length=len(ids))
    return {str(r["_id"]): {
        "id": str(r["_id"]), "title": r.get("title"), "is_public": bool(r.get("is_public")),
        "never_released": bool(r.get("publish_auto")) and r.get("is_public") is False,
        "cover_image_url": r.get("cover_image_url"), "report_blinded": bool(r.get("report_blinded")),
    } for r in rows}


async def _nicknames(conn, ids) -> dict:
    ids = sorted({i for i in ids if i})
    if not ids:
        return {}
    try:
        rows = await conn.fetch("SELECT id::text, nickname, email FROM users WHERE id::text = ANY($1)", ids)
        return {r["id"]: r["nickname"] for r in rows}
    except Exception as e:  # noqa: BLE001
        logger.error("[AdminDiary] nickname lookup failed n=%d err=%s", len(ids), e)
        return {}


def _diary_item(d: dict, tracks: dict, nick: dict) -> dict:
    blocks = [b for b in d.get("blocks") or [] if isinstance(b, dict)]
    images = [b.get("object_name") for b in blocks if b.get("type") == "image" and b.get("object_name")]
    text_len = sum(len(str(b.get("text") or "")) for b in blocks if b.get("type") == "text")
    return {
        "id": str(d["_id"]),
        "author_id": d.get("author_id"),
        "author_nickname": nick.get(d.get("author_id")) or d.get("author_nickname"),
        "diary_date": d.get("diary_date"),
        "mood": d.get("mood"),
        "title": d.get("title"),
        "excerpt": _excerpt(d, 160),
        "text_len": text_len,
        "image_count": len(images),
        "first_image": images[0] if images else None,
        "tracks": [tracks[t] for t in _diary_track_ids(d) if t in tracks],
        "visibility": _diary_visibility(d),
        "hidden": bool(d.get("report_blinded")),
        "hidden_by_admin": bool(d.get("admin_hidden_at")),
        "notice_pinned": bool(d.get("notice_pinned")),
        "like_count": int(d.get("like_count") or 0),
        "comment_count": int(d.get("comment_count") or 0),
        "created_at": _iso(d.get("created_at")),
        "updated_at": _iso(d.get("updated_at")),
    }


@router.get("/diary")
async def admin_list_diary(
    filter: str = "all",
    q: Optional[str] = None,
    page: int = 1,
    limit: int = 20,
    current_admin=Depends(get_admin_user),
    conn=Depends(get_pg),
):
    page = max(1, page)
    limit = max(1, min(limit, 50))
    flt = filter if filter in DIARY_FILTERS else "all"
    mongo = get_mongo()
    conds = [dict(_DIARY_BASE)]
    if flt == "public":
        conds.append({"is_public": {"$ne": False}, "report_blinded": {"$ne": True}})
    elif flt == "followers":
        conds.append({"visibility": "followers", "report_blinded": {"$ne": True}})
    elif flt == "private":
        conds.append({"is_public": False, "visibility": {"$nin": ["followers", "public"]}, "report_blinded": {"$ne": True}})
    elif flt == "hidden":
        conds.append({"report_blinded": True})
    elif flt == "pinned":
        conds.append({"notice_pinned": True})
    elif flt in ("with_song", "unreleased_song"):
        conds.append({"$or": [{"blocks.type": "track"}, {"bgm_track_id": {"$nin": [None, ""]}}]})
    term = (q or "").strip()[:50]
    if term:
        rx = {"$regex": _re.escape(term), "$options": "i"}
        or_ = [{"blocks.text": rx}, {"title": rx}, {"author_nickname": rx}]
        try:
            rows = await conn.fetch("SELECT id::text FROM users WHERE nickname ILIKE $1 LIMIT 50", f"%{term}%")
            ids = [r["id"] for r in rows]
            if ids:
                or_.append({"author_id": {"$in": ids}})
        except Exception as e:  # noqa: BLE001
            logger.error("[AdminDiary] nickname search failed err=%s", e)
        conds.append({"$or": or_})
    query = {"$and": conds}

    if flt == "unreleased_song":
        # 곡 공개 여부는 tracks 쪽이라 후보를 모아 걸러 낸다(낙서 수가 적어 충분 — 최대 2,000건)
        cand = await mongo.feeds.find(query).sort("created_at", -1).limit(2000).to_list(length=2000)
        tmap = await _diary_track_map(mongo, cand)
        cand = [d for d in cand if any(not tmap.get(t, {}).get("is_public", True) for t in _diary_track_ids(d))]
        total = len(cand)
        docs = cand[(page - 1) * limit: page * limit]
    else:
        total = await mongo.feeds.count_documents(query)
        docs = await mongo.feeds.find(query).sort("created_at", -1).skip((page - 1) * limit).limit(limit).to_list(length=limit)
        tmap = await _diary_track_map(mongo, docs)
    nick = await _nicknames(conn, [d.get("author_id") for d in docs])
    items = [_diary_item(d, tmap, nick) for d in docs]

    # 요약(전체 낙서 기준)
    now = datetime.now(_tz.utc)
    kst_today = (now + _td(hours=9)).strftime("%Y-%m-%d")
    since7 = now - _td(days=7)
    summary = {
        "total": await mongo.feeds.count_documents(_DIARY_BASE),
        "today": await mongo.feeds.count_documents({**_DIARY_BASE, "diary_date": kst_today}),
        "last7d": await mongo.feeds.count_documents({**_DIARY_BASE, "created_at": {"$gte": since7.replace(tzinfo=None)}}),
        "with_song": await mongo.feeds.count_documents({**_DIARY_BASE, "$or": [{"blocks.type": "track"}, {"bgm_track_id": {"$nin": [None, ""]}}]}),
        "hidden": await mongo.feeds.count_documents({**_DIARY_BASE, "report_blinded": True}),
        "pinned": await mongo.feeds.count_documents({**_DIARY_BASE, "notice_pinned": True}),
        "writers7d": len(await mongo.feeds.distinct("author_id", {**_DIARY_BASE, "created_at": {"$gte": since7.replace(tzinfo=None)}})),
    }
    logger.info("[AdminDiary] list admin=%s filter=%s q=%s page=%d total=%d",
                str(current_admin["id"])[:8], flt, "y" if term else "n", page, total)
    return {
        "items": items,
        "summary": summary,
        "pagination": {"page": page, "limit": limit, "total": total, "totalPages": math.ceil(total / limit) if limit else 0},
    }


@router.get("/diary/{feed_id}")
async def admin_get_diary(feed_id: str, current_admin=Depends(get_admin_user), conn=Depends(get_pg)):
    if not ObjectId.is_valid(feed_id):
        return JSONResponse(status_code=400, content={"error": "유효하지 않은 낙서 ID입니다."})
    mongo = get_mongo()
    d = await mongo.feeds.find_one({"_id": ObjectId(feed_id)})
    if not d:
        return JSONResponse(status_code=404, content={"error": "낙서를 찾을 수 없습니다."})
    tmap = await _diary_track_map(mongo, [d])
    nick = await _nicknames(conn, [d.get("author_id")])
    item = _diary_item(d, tmap, nick)
    blocks = []
    for b in d.get("blocks") or []:
        if not isinstance(b, dict):
            continue
        if b.get("type") == "text":
            blocks.append({"type": "text", "text": b.get("text") or ""})
        elif b.get("type") == "image" and b.get("object_name"):
            blocks.append({"type": "image", "object_name": b["object_name"]})
        elif b.get("type") == "track" and b.get("track_id"):
            blocks.append({"type": "track", "track": tmap.get(b["track_id"]) or {"id": b["track_id"], "deleted": True}})
    item["blocks"] = blocks
    item["bgm_track"] = tmap.get(d.get("bgm_track_id")) if d.get("bgm_track_id") else None
    item["admin_hidden_reason"] = d.get("admin_hidden_reason")
    item["admin_hidden_at"] = _iso(d.get("admin_hidden_at"))
    return {"diary": item}


@router.post("/diary/{feed_id}/hide")
async def admin_hide_diary(feed_id: str, body: DiaryHideBody, current_admin=Depends(get_admin_user), conn=Depends(get_pg)):
    if not ObjectId.is_valid(feed_id):
        return JSONResponse(status_code=400, content={"error": "유효하지 않은 낙서 ID입니다."})
    mongo = get_mongo()
    d = await mongo.feeds.find_one({"_id": ObjectId(feed_id)}, {"is_public": 1, "report_blinded": 1, "admin_hidden_prev": 1, "diary_date": 1, "kind": 1})
    if not d or (d.get("kind") or "feed") != "feed":
        return JSONResponse(status_code=404, content={"error": "낙서를 찾을 수 없습니다."})
    now = datetime.now(_tz.utc)
    if body.hidden:
        if d.get("report_blinded"):
            return {"ok": True, "hidden": True, "already": True}
        await mongo.feeds.update_one({"_id": d["_id"]}, {"$set": {
            "is_public": False, "report_blinded": True, "notice_pinned": False,
            "admin_hidden_prev": {"is_public": bool(d.get("is_public", True))},
            "admin_hidden_at": now, "admin_hidden_by": current_admin["id"],
            "admin_hidden_reason": (body.reason or "").strip()[:200] or None,
            "updated_at": now,
        }})
        action = "diary_hide"
    else:
        if not d.get("report_blinded"):
            return {"ok": True, "hidden": False, "already": True}
        prev = d.get("admin_hidden_prev") or {}
        restored = bool(prev.get("is_public", False))
        await mongo.feeds.update_one({"_id": d["_id"]}, {
            "$set": {"is_public": restored, "report_blinded": False, "updated_at": now},
            "$unset": {"admin_hidden_prev": "", "admin_hidden_at": "", "admin_hidden_by": "", "admin_hidden_reason": ""},
        })
        action = "diary_unhide"
    await _log_admin_action(conn, current_admin["id"], action, "feed", feed_id, {"reason": (body.reason or "")[:200] or None})
    logger.info("[AdminDiary] %s feed=%s admin=%s", action, feed_id[:8], str(current_admin["id"])[:8])
    return {"ok": True, "hidden": body.hidden}


@router.post("/diary/{feed_id}/pin")
async def admin_pin_diary(feed_id: str, body: DiaryPinBody, current_admin=Depends(get_admin_user), conn=Depends(get_pg)):
    if not ObjectId.is_valid(feed_id):
        return JSONResponse(status_code=400, content={"error": "유효하지 않은 낙서 ID입니다."})
    mongo = get_mongo()
    d = await mongo.feeds.find_one({"_id": ObjectId(feed_id)}, {"is_public": 1, "report_blinded": 1, "kind": 1})
    if not d or (d.get("kind") or "feed") != "feed":
        return JSONResponse(status_code=404, content={"error": "낙서를 찾을 수 없습니다."})
    if body.pinned and (d.get("is_public") is False or d.get("report_blinded")):
        return JSONResponse(status_code=400, content={"error": "전체 공개 낙서만 공지에 올릴 수 있어요."})
    await mongo.feeds.update_one({"_id": d["_id"]}, {"$set": {"notice_pinned": bool(body.pinned), "updated_at": datetime.now(_tz.utc)}})
    action = "diary_pin" if body.pinned else "diary_unpin"
    await _log_admin_action(conn, current_admin["id"], action, "feed", feed_id, None)
    logger.info("[AdminDiary] %s feed=%s admin=%s", action, feed_id[:8], str(current_admin["id"])[:8])
    return {"ok": True, "notice_pinned": bool(body.pinned)}



@router.delete("/comments/{comment_id}")
async def delete_official_comment(comment_id: str, current_admin=Depends(get_admin_user), conn=Depends(get_pg)):
    official = await _official_session(conn)
    if not official:
        return _no_official()
    res = await feeds_routes.delete_feed_comment(comment_id, current_user=official)
    if not isinstance(res, JSONResponse):
        await _log_admin_action(conn, current_admin["id"], "official_comment_delete", "feed_comment", comment_id, None)
    return res


@router.delete("/{feed_id}")
async def delete_official_feed(feed_id: str, current_admin=Depends(get_admin_user), conn=Depends(get_pg)):
    official = await _official_session(conn)
    if not official:
        return _no_official()
    res = await feeds_routes.delete_feed(feed_id, current_user=official, conn=conn)
    if not isinstance(res, JSONResponse):
        await _log_admin_action(conn, current_admin["id"], "official_feed_delete", "feed", feed_id, None)
    return res


@router.get("/{feed_id}/comments")
async def feed_comments(feed_id: str, current_admin=Depends(get_admin_user), conn=Depends(get_pg)):
    official = await _official_session(conn)
    if not official:
        return _no_official()
    if not ObjectId.is_valid(feed_id):
        return JSONResponse(status_code=400, content={"error": "유효하지 않은 피드 ID입니다."})
    mongo = get_mongo()
    feed = await mongo.feeds.find_one({"_id": ObjectId(feed_id)})
    if not feed:
        return JSONResponse(status_code=404, content={"error": "피드를 찾을 수 없습니다."})
    docs = await mongo.feed_comments.find({"feed_id": feed_id}).sort("created_at", 1).to_list(length=500)
    comments = [{
        "id": str(c["_id"]),
        "parent_id": c.get("parent_id"),
        "author_id": c.get("author_id"),
        "author_nickname": c.get("author_nickname"),
        "is_official": c.get("author_id") == official["id"],
        "text": c.get("text"),
        "created_at": _iso(c.get("created_at")),
    } for c in docs]
    return {
        "feed": {
            "id": feed_id,
            "author_nickname": feed.get("author_nickname"),
            "is_official": feed.get("author_id") == official["id"],
            "title": feed.get("title"),
            "text": "\n\n".join(b.get("text", "") for b in feed.get("blocks") or [] if isinstance(b, dict) and b.get("type") == "text"),
            "images": [b.get("object_name") for b in feed.get("blocks") or [] if isinstance(b, dict) and b.get("type") == "image"],
            "created_at": _iso(feed.get("created_at")),
        },
        "comments": comments,
    }


@router.post("/{feed_id}/comments", status_code=201)
async def add_official_comment(
    feed_id: str,
    body: AdminCommentBody,
    current_admin=Depends(get_admin_user),
    conn=Depends(get_pg),
):
    official = await _official_session(conn)
    if not official:
        return _no_official()
    res = await feeds_routes.add_feed_comment(
        feed_id, feeds_routes.CommentBody(text=body.text, parent_id=body.parent_id), current_user=official,
    )
    if not isinstance(res, JSONResponse):
        await _log_admin_action(
            conn, current_admin["id"], "official_comment", "feed", feed_id,
            {"parent_id": body.parent_id, "text_len": len(body.text or "")},
        )
    return res

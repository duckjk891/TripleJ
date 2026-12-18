"""캐롤 크루 이벤트 API — 규칙은 services/carol_event.py 머리말.

사용자
- GET    /api/carol/status                 이벤트 정보·확률·내 신청·낼 수 있는 곡(비로그인도 조회)
- POST   /api/carol/submissions            {track_id} 신청(캐롤 크루 자동 가입)
- DELETE /api/carol/submissions/{id}       심사 전 신청 취소
- POST   /api/carol/submissions/{id}/spin  스타룰렛
관리자(공식)
- GET  /api/admin/carol                    상태·예산·크루
- POST /api/admin/carol/setup              공식 계정 크루·플레이리스트 만들기(한 번)
- POST /api/admin/carol/enabled            {enabled} 시작/멈춤
- GET  /api/admin/carol/submissions        ?status=pending|approved|rejected
- GET  /api/admin/carol/submissions/{id}/audio
- POST /api/admin/carol/submissions/{id}/approve | /reject {reason}
"""
from __future__ import annotations

import logging
import uuid
from typing import Optional

from bson import ObjectId
from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel

from ..auth import get_admin_user, get_current_user, get_current_user_optional
from ..config import settings
from ..database.minio import get_minio
from ..database.mongodb import get_mongo
from ..database.postgres import get_pg
from ..models.user import is_under_14
from ..services import age_rating, webpush
from ..services import carol_event as svc
from ..services.official import get_official_id
from . import clubs as clubs_routes
from . import playlists as playlists_routes
from .admin import _log_admin_action
from .admin_feeds import _official_session
from .notifications import push_notification

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/carol", tags=["carol"])
admin_router = APIRouter(prefix="/api/admin/carol", tags=["admin-carol"])

CREW_NAME = "MAIDOL 캐롤 크루"
CREW_DESC = ("MAIDOL이 여는 2026 캐롤 크루예요. 11월 24일부터 새로 만든 캐롤을 업로드하고 "
             "승인되면 스타룰렛을 돌려 스타를 받을 수 있어요.")
MAX_REASON = 60
IDENTITY_MSG = "본인확인을 마치면 캐롤을 업로드할 수 있어요."


class SubmitBody(BaseModel):
    track_id: str


class RejectBody(BaseModel):
    reason: str = ""


class EnabledBody(BaseModel):
    enabled: bool


class SetupBody(BaseModel):
    use_existing: bool = False


def _err(status: int, message: str, code: Optional[str] = None):
    return JSONResponse(status_code=status, content={"error": message, **({"code": code} if code else {})})


def _sub_out(s: dict) -> dict:
    return {"id": s["_id"], "track_id": s.get("track_id"), "title": s.get("title"), "status": s.get("status"),
            "reason": s.get("reason"), "spin": s.get("spin"), "amount": s.get("amount"),
            "created_at": svc.iso(s.get("created_at")), "decided_at": svc.iso(s.get("decided_at"))}


async def _person(conn, user_id: str) -> dict:
    """{'ok': 신청 가능, 'child': 만 14세 미만} — 본인확인 완료, 어린이는 본인확인한 보호자가 동의해야 ok."""
    uid = uuid.UUID(user_id)
    row = await conn.fetchrow("SELECT birth_date, is_verified FROM users WHERE id = $1", uid)
    if not row:
        return {"ok": False, "child": False}
    if row["is_verified"] and not is_under_14(row["birth_date"]):
        return {"ok": True, "child": False}
    guardian = bool(await conn.fetchval(
        """SELECT 1 FROM guardian_consents WHERE child_user_id = $1 AND status = 'agreed'
           AND guardian_verified_at IS NOT NULL LIMIT 1""", uid))
    child = is_under_14(row["birth_date"]) or (guardian and row["birth_date"] is None)
    return {"ok": guardian if child else False, "child": bool(child)}


# ───────────────────────────────────────── 사용자


@router.get("/status")
async def carol_status(current_user=Depends(get_current_user_optional), conn=Depends(get_pg)):
    cfg = await svc.get_config()
    club = None
    if cfg.get("club_id"):
        c = await get_mongo().clubs.find_one({"_id": ObjectId(cfg["club_id"])}, {"name": 1, "member_count": 1})
        if c:
            club = {"id": str(c["_id"]), "name": c.get("name"), "member_count": int(c.get("member_count") or 0)}
    out = {
        "active": svc.spin_open(cfg),
        "submit_open": svc.submit_open(cfg),
        "title": svc.EVENT_TITLE,
        "from": svc.EVENT_FROM.isoformat(), "submit_until": svc.SUBMIT_UNTIL.isoformat(),
        "spin_until": svc.SPIN_UNTIL.isoformat(),
        "wheel": [{"amount": a, "percent": w} for a, w in svc.WHEEL],
        "daily_limit": svc.DAILY_LIMIT, "min_seconds": svc.MIN_SECONDS, "child_reward": svc.CHILD_REWARD,
        "club": club, "playlist_id": cfg.get("playlist_id"),
        "submissions": [], "eligible": [], "ready": 0,
    }
    if not current_user or not out["active"]:
        return out
    uid = str(current_user["id"])
    subs = await get_mongo()[svc.SUBS].find({"user_id": uid}).sort("created_at", -1).to_list(length=100)
    out["submissions"] = [_sub_out(s) for s in subs]
    out["ready"] = sum(1 for s in subs if s.get("status") == svc.APPROVED and s.get("spin") == "ready")
    if out["submit_open"]:
        out["eligible"] = [playlists_routes._serialize_track(t) for t in await svc.eligible_tracks(uid)]
    p = await _person(conn, uid)
    out["identity_ok"], out["child"] = p["ok"], p["child"]
    return out


@router.post("/submissions", status_code=201)
async def carol_submit(body: SubmitBody, current_user=Depends(get_current_user), conn=Depends(get_pg)):
    uid = str(current_user["id"])
    cfg = await svc.get_config()
    if not svc.submit_open(cfg):
        return _err(400, "지금은 캐롤을 업로드할 수 있는 기간이 아니에요.", "closed")
    person = await _person(conn, uid)
    if not person["ok"]:
        if person["child"]:
            return _err(403, "보호자 동의를 마치면 캐롤을 업로드할 수 있어요.", "guardian_required")
        return _err(403, IDENTITY_MSG, "identity_required")
    track = await svc.load_track(body.track_id)
    bad = svc.track_problem(track, await svc.load_gen((track or {}).get("generation_id")), uid)
    if bad:
        return _err(400, bad[1], bad[0])
    if await svc.submitted_today(uid) >= svc.DAILY_LIMIT:
        return _err(400, f"하루에 {svc.DAILY_LIMIT}곡까지 업로드할 수 있어요. 내일 다시 올려 주세요.", "daily_limit")
    if (await svc.budget())["expected"] >= svc.TOTAL_CAP:
        return _err(400, "준비한 스타가 모두 나가서 업로드를 마감했어요. 함께해 주셔서 고마워요!", "cap")
    mongo = get_mongo()
    club = await mongo.clubs.find_one({"_id": ObjectId(cfg["club_id"])})
    if not club:
        return _err(400, "캐롤 크루를 준비하고 있어요. 잠시 후 다시 해 주세요.", "no_crew")
    cid = str(club["_id"])
    member = await clubs_routes.get_membership(mongo, cid, uid)
    if not member and await mongo.club_kicks.find_one({"club_id": cid, "user_id": uid}, {"_id": 1}):
        return _err(403, "캐롤 크루에 들어올 수 없어요. 공식 계정으로 문의해 주세요.", "kicked")
    await svc.ensure_indexes()
    sub = await svc.submit(uid, track)
    if sub is None:
        return _err(409, "이미 업로드한 곡이에요. 한 번 작곡한 곡(A·B)은 하나만 업로드할 수 있어요.", "duplicate")
    if not member:
        await clubs_routes._admit_member(mongo, club, uid)
    logger.info("[Carol] submit user=%s gen=%s track=%s", uid[:8], sub["_id"][:8], sub["track_id"][:8])
    return {"submission": _sub_out(sub), "club_id": cid}


@router.delete("/submissions/{sub_id}")
async def carol_cancel(sub_id: str, current_user=Depends(get_current_user)):
    r = await get_mongo()[svc.SUBS].delete_one(
        {"_id": sub_id, "user_id": str(current_user["id"]), "status": svc.PENDING})
    if not r.deleted_count:
        return _err(409, "이미 확인이 끝난 곡이라 취소할 수 없어요.")
    return {"ok": True}


@router.post("/submissions/{sub_id}/spin")
async def carol_spin(sub_id: str, current_user=Depends(get_current_user)):
    uid = str(current_user["id"])
    if not svc.spin_open(await svc.get_config()):
        return _err(400, "스타룰렛 기간이 끝났어요.", "closed")
    sub = await get_mongo()[svc.SUBS].find_one({"_id": sub_id, "user_id": uid})
    if not sub:
        return _err(404, "업로드한 곡을 찾을 수 없어요.")
    if sub.get("spin") == "ready":
        t = await svc.load_track(sub["track_id"])
        if not t or t.get("is_public") is False or t.get("report_blinded"):
            return _err(400, "곡이 공개되어 있어야 도전할 수 있어요. 곡을 다시 공개해 주세요.", "not_public")
    code, done = await svc.spin(uid, sub_id)
    if code == "not_ready":
        return _err(409, "아직 도전할 수 없어요. 공식 확인을 기다려 주세요.", code)
    if code == "pay_failed":
        return _err(500, "스타를 넣지 못했어요. 결과는 저장됐으니 다시 눌러 주세요.", code)
    if code == "already":
        return _err(409, f"이미 도전한 곡이에요. ⭐{done['amount']}를 받았어요.", code)
    balance = await svc.points_service.get_balance(uid)
    logger.info("[Carol] spin user=%s gen=%s amount=%s", uid[:8], sub_id[:8], done["amount"])
    return {"amount": done["amount"], "balance": balance, "submission": _sub_out(done)}


# ───────────────────────────────────────── 관리자


@admin_router.get("")
async def carol_admin_status(current_admin=Depends(get_admin_user)):
    cfg = await svc.get_config()
    mongo = get_mongo()
    counts = {s: await mongo[svc.SUBS].count_documents({"status": s}) for s in (svc.PENDING, svc.APPROVED, svc.REJECTED)}
    club = None
    if cfg.get("club_id"):
        c = await mongo.clubs.find_one({"_id": ObjectId(cfg["club_id"])}, {"name": 1, "member_count": 1})
        club = {"id": str(c["_id"]), "name": c.get("name"), "member_count": c.get("member_count")} if c else None
    return {
        "enabled": bool(cfg.get("enabled")), "counts": counts, "budget": await svc.budget(), "club": club,
        "playlist_id": cfg.get("playlist_id"), "wheel": [{"amount": a, "percent": w} for a, w in svc.WHEEL],
        "from": svc.EVENT_FROM.isoformat(), "submit_until": svc.SUBMIT_UNTIL.isoformat(),
        "spin_until": svc.SPIN_UNTIL.isoformat(),
        "ready": await mongo[svc.SUBS].count_documents({"status": svc.APPROVED, "spin": "ready"}),
    }


@admin_router.post("/setup")
async def carol_admin_setup(body: SetupBody, current_admin=Depends(get_admin_user), conn=Depends(get_pg)):
    """공식 계정으로 캐롤 크루와 플레이리스트를 만든다(있으면 그대로). 이벤트를 시작하지는 않는다."""
    cfg = await svc.get_config()
    if cfg.get("club_id") and cfg.get("playlist_id"):
        return {"club_id": cfg["club_id"], "playlist_id": cfg["playlist_id"], "created": False}
    official = await _official_session(conn)
    if not official:
        return _err(503, "공식 계정이 설정되어 있지 않습니다.")
    club_id = cfg.get("club_id")
    if not club_id:
        owned = await get_mongo().clubs.find_one({"owner_id": official["id"]}, {"name": 1})
        if owned and not body.use_existing:
            return _err(409, f"공식 계정이 이미 크루 「{owned.get('name')}」을 운영하고 있어요. 이 크루를 캐롤 크루로 쓸까요?", "owned")
        if owned:
            club_id = str(owned["_id"])
        else:
            res = await clubs_routes.create_club(
                clubs_routes.ClubCreate(name=CREW_NAME, description=CREW_DESC), official, conn)
            if isinstance(res, JSONResponse):
                return res
            club_id = res["id"]
        await svc.set_config(club_id=club_id)
    pl = await conn.fetchrow(
        "INSERT INTO playlists (user_id, title, description, is_public, club_id) VALUES ($1, $2, $3, $4, $5) RETURNING id",
        uuid.UUID(official["id"]), svc.PLAYLIST_TITLE, "공식 확인을 거친 캐롤이 여기에 모여요.", True, club_id)
    await svc.set_config(playlist_id=str(pl["id"]))
    await _log_admin_action(conn, current_admin["id"], "carol_setup", "club", club_id, {"playlist_id": str(pl["id"])})
    return {"club_id": club_id, "playlist_id": str(pl["id"]), "created": True}


@admin_router.post("/enabled")
async def carol_admin_enabled(body: EnabledBody, current_admin=Depends(get_admin_user), conn=Depends(get_pg)):
    cfg = await svc.get_config()
    if body.enabled and not (cfg.get("club_id") and cfg.get("playlist_id")):
        return _err(400, "먼저 캐롤 크루를 만들어 주세요.")
    await svc.set_config(enabled=body.enabled)
    await _log_admin_action(conn, current_admin["id"], "carol_enabled", "event", svc.EVENT_ID, {"enabled": body.enabled})
    return {"enabled": body.enabled}


@admin_router.get("/submissions")
async def carol_admin_list(status: str = "pending", current_admin=Depends(get_admin_user), conn=Depends(get_pg)):
    if status not in (svc.PENDING, svc.APPROVED, svc.REJECTED):
        return _err(400, "status 값이 올바르지 않습니다.")
    subs = await get_mongo()[svc.SUBS].find({"status": status}).sort(
        "created_at", 1 if status == svc.PENDING else -1).to_list(length=200)
    ids = list({s["user_id"] for s in subs})
    nick = {}
    if ids:
        rows = await conn.fetch("SELECT id::text AS id, nickname FROM users WHERE id::text = ANY($1::text[])", ids)
        nick = {r["id"]: r["nickname"] for r in rows}
    out = []
    for s in subs:
        t = await svc.load_track(s["track_id"])
        out.append({**_sub_out(s), "user_id": s["user_id"], "nickname": nick.get(s["user_id"]),
                    "track": None if not t else {
                        "title": t.get("title"), "artist_name": t.get("artist_name"), "genre": t.get("genre") or [],
                        "duration_sec": t.get("duration_sec"), "lyrics": t.get("lyrics"),
                        "cover_object": age_rating.cover_object_name(t.get("cover_image_url")),
                        "is_public": t.get("is_public") is not False and not t.get("report_blinded"),
                        "age_rating": t.get("age_rating")}})
    return {"submissions": out}


@admin_router.get("/submissions/{sub_id}/audio")
async def carol_admin_audio(sub_id: str, current_admin=Depends(get_admin_user)):
    sub = await get_mongo()[svc.SUBS].find_one({"_id": sub_id})
    t = await svc.load_track(sub["track_id"]) if sub else None
    if not t or not t.get("audio_url"):
        return _err(404, "곡 파일을 찾을 수 없습니다.")
    resp = None
    try:
        resp = get_minio().get_object(bucket_name=settings.minio_bucket_music, object_name=t["audio_url"])
        data = resp.read()
    except Exception:
        logger.exception("[Carol] audio read failed sub=%s", sub_id[:8])
        return _err(404, "곡 파일을 찾을 수 없습니다.")
    finally:
        if resp is not None:
            resp.close()
            resp.release_conn()
    wav = t["audio_url"].lower().endswith(".wav")
    return Response(content=data, media_type="audio/wav" if wav else "audio/mpeg")


async def _notify(sub: dict, conn, text: str) -> None:
    """앱 알림함 + 휴대폰 푸시 — 실패해도 심사 결과는 그대로."""
    try:
        official = await get_official_id(conn)
        cfg = await svc.get_config()
        await push_notification(
            get_mongo(), user_id=sub["user_id"], ntype="club_album", actor_id=official or "official",
            actor_nickname="MAIDOL", target_id=cfg.get("club_id"), target_type="carol", preview=text)
        await webpush.send_to_user(
            sub["user_id"], {"title": "MAIDOL", "body": text, "url": f"/app?carol={sub['_id']}", "tag": f"maidol-carol-{sub['_id']}"})
    except Exception:
        logger.exception("[Carol] notify failed sub=%s", sub["_id"][:8])


async def _add_to_playlist(conn, playlist_id: Optional[str], track_id: str, user_id: str) -> bool:
    if not playlist_id:
        return False
    try:
        pid = uuid.UUID(playlist_id)
        if await conn.fetchval("SELECT 1 FROM playlist_tracks WHERE playlist_id = $1 AND track_id = $2", pid, track_id):
            return True
        pos = await conn.fetchval("SELECT MAX(position) FROM playlist_tracks WHERE playlist_id = $1", pid)
        await conn.execute(
            "INSERT INTO playlist_tracks (playlist_id, track_id, position, added_by) VALUES ($1, $2, $3, $4)",
            pid, track_id, (pos or 0) + 1, uuid.UUID(user_id))
        return True
    except Exception:
        logger.exception("[Carol] playlist add failed track=%s", track_id[:8])
        return False


@admin_router.post("/submissions/{sub_id}/approve")
async def carol_admin_approve(sub_id: str, current_admin=Depends(get_admin_user), conn=Depends(get_pg)):
    sub = await get_mongo()[svc.SUBS].find_one({"_id": sub_id, "status": svc.PENDING})
    if not sub:
        return _err(409, "이미 처리된 신청이에요.")
    t = await svc.load_track(sub["track_id"])
    bad = svc.track_problem(t, await svc.load_gen((t or {}).get("generation_id")), sub["user_id"])
    if bad:
        return _err(400, f"지금은 승인할 수 없는 곡이에요 — {bad[1]}", bad[0])
    child = (await _person(conn, sub["user_id"]))["child"]
    done = await svc.decide(sub_id, str(current_admin["id"]), True, child=child)
    if not done:
        return _err(409, "이미 처리된 신청이에요.")
    if child:
        if await svc.pay(done):
            await svc.mark_paid(sub_id)
        else:
            logger.error("[Carol] child pay failed sub=%s", sub_id[:8])
    cfg = await svc.get_config()
    added = await _add_to_playlist(conn, cfg.get("playlist_id"), done["track_id"], done["user_id"])
    await _log_admin_action(conn, current_admin["id"], "carol_approve", "track", done["track_id"], {"child": child})
    title = (done.get("title") or "내 곡")[:40]
    await _notify(done, conn,
                  f"「{title}」이(가) 캐롤로 승인됐어요! ⭐{svc.CHILD_REWARD}를 넣어 드렸어요." if child
                  else f"「{title}」이(가) 캐롤로 승인됐어요! 스타룰렛을 돌려 보세요.")
    logger.info("[Carol] approve sub=%s admin=%s child=%s playlist=%s",
                sub_id[:8], str(current_admin["id"])[:8], child, added)
    return {"submission": _sub_out(done), "playlist_added": added}


@admin_router.post("/submissions/{sub_id}/reject")
async def carol_admin_reject(sub_id: str, body: RejectBody, current_admin=Depends(get_admin_user), conn=Depends(get_pg)):
    reason = " ".join((body.reason or "").split())[:MAX_REASON]
    if not reason:
        return _err(400, "반려 이유를 적어 주세요. 회원에게 보여요.")
    done = await svc.decide(sub_id, str(current_admin["id"]), False, reason=reason)
    if not done:
        return _err(409, "이미 처리된 신청이에요.")
    await _log_admin_action(conn, current_admin["id"], "carol_reject", "track", done["track_id"], {"reason": reason})
    await _notify(done, conn, f"「{(done.get('title') or '내 곡')[:30]}」은(는) 캐롤로 승인되지 않았어요 — {reason}")
    return {"submission": _sub_out(done)}

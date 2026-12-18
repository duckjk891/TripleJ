"""v3.233 보호자 관리 API(E5) — /api/guardian/manage/{manage_token} (+ 운영 admin API).

보호자 웹 페이지(https://maidol.ai.kr/guardian/?manage=…, 소스 maidol/www/guardian/index.html)가 부른다.
로그인(JWT)이 아니라 **관리 토큰 + 보호자 휴대폰 인증 세션**(Authorization: Bearer {session_token})으로 보호한다.
심사용 레코드(otp_exempt=true)는 세션 없이 열린다(§5).

응답 형식: 페이지는 `data.error`·`data.phone_masked`·`data.session_token`·`data.settings`·`data.message` 를 읽는다
→ 오류도 FastAPI 기본 {"detail"} 이 아닌 {"error": …} 평면 JSON 으로 돌려준다.

라우터 등록: main.py 무변경 원칙 — routes/referral.py 의 루트 public_router(프리픽스 없음, main.py 가 이미 include)에
합류시킨다(`public_router.include_router(router)` · `public_router.include_router(admin_router)`).

로그(§7): `[guardian-manage]` — 토큰 앞 8자, 자녀 id 앞 8자만. 보호자 이름·휴대폰·인증번호 값 없음(길이만).
uvicorn access 로그의 요청 경로 속 관리 토큰은 아래 필터가 마스킹한다(main.py 의 _TokenMaskFilter 와 같은 방식).
"""

import logging
import re
import secrets
import uuid
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from ..auth import ACCOUNT_SUSPENDED_KEY, ACCOUNT_SUSPENDED_TTL, get_admin_user
from ..database.mongodb import get_mongo
from ..database.postgres import get_pg
from ..database.redis import get_redis
from ..services import guardian_manage as G
from ..services.guardian_notify import send_guardian_manage_notification, send_guardian_otp

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/guardian/manage", tags=["GuardianManage"])
admin_router = APIRouter(prefix="/api/admin/guardian", tags=["admin-guardian"])


# ── access 로그 관리 토큰 마스킹 ──────────────────────────────────────────────
class _ManageTokenMaskFilter(logging.Filter):
    _pattern = re.compile(r"(/api/guardian/manage/)[^/\s\"?]+")

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            if record.args:
                record.args = tuple(
                    self._pattern.sub(r"\1<masked>", a) if isinstance(a, str) else a for a in record.args
                )
            if isinstance(record.msg, str):
                record.msg = self._pattern.sub(r"\1<masked>", record.msg)
        except Exception:  # noqa: BLE001
            pass
        return True


_access_logger = logging.getLogger("uvicorn.access")
if not any(isinstance(f, _ManageTokenMaskFilter) for f in _access_logger.filters):
    _access_logger.addFilter(_ManageTokenMaskFilter())


# ── 공용 ─────────────────────────────────────────────────────────────────────
def _err(status: int, message: str, **extra) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": message, **extra})


def _not_found() -> JSONResponse:
    return _err(404, G.MSG_NOT_FOUND)


def _verify_required(rec) -> JSONResponse:
    return _err(401, G.MSG_VERIFY_REQUIRED, phone_masked=G.mask_phone(rec["guardian_phone"]))


async def _json_body(request: Request) -> dict:
    try:
        data = await request.json()
    except Exception:  # noqa: BLE001
        return {}
    return data if isinstance(data, dict) else {}


def _bearer(request: Request) -> Optional[str]:
    auth = request.headers.get("authorization") or ""
    if auth.startswith("Bearer "):
        tok = auth[7:].strip()
        return tok or None
    return None


async def _load(conn, token: str):
    """관리 레코드(자녀·동의 정보 포함) 또는 None. 형식이 아닌 토큰은 DB 조회 없이 None."""
    if not G.valid_token_format(token):
        return None
    rec = await conn.fetchrow(G.LOAD_SQL, token)
    if not rec or (rec["account_status"] or "") == "withdrawn":
        return None
    return rec


async def _session_ok(request: Request, token: str) -> bool:
    sess = _bearer(request)
    if not sess:
        return False
    try:
        bound = await get_redis().get(f"gm:sess:{G.token_hash(sess)}")
    except Exception as e:  # noqa: BLE001
        logger.warning("[guardian-manage] session lookup failed token=%s err=%s", G.t8(token), type(e).__name__)
        return False
    return bool(bound) and secrets.compare_digest(str(bound), G.token_hash(token))


async def _authorize(request: Request, token: str, rec) -> Optional[str]:
    """인증 방식 'exempt' | 'otp' 또는 None(401)."""
    if rec["otp_exempt"]:
        return "exempt"
    if await _session_ok(request, token):
        return "otp"
    return None


async def _record_event(child_user_id, action: str, via: str, **fields) -> None:
    """운영 감사 기록(Mongo guardian_manage_events) — best-effort, 보호자 개인정보 없음."""
    try:
        await get_mongo().guardian_manage_events.insert_one({
            "child_user_id": str(child_user_id), "action": action, "via": via,
            "at": datetime.now(timezone.utc), **fields,
        })
    except Exception as e:  # noqa: BLE001
        logger.warning("[guardian-manage] event record failed child=%s action=%s err=%s",
                       G.u8(child_user_id), action, type(e).__name__)


# ── GET /api/guardian/manage/{manage_token} ─────────────────────────────────
@router.get("/{manage_token}")
async def manage_get(manage_token: str, request: Request, conn=Depends(get_pg)):
    try:
        rec = await _load(conn, manage_token)
        if not rec:
            logger.info("[guardian-manage] get not_found token=%s", G.t8(manage_token))
            return _not_found()
        via = await _authorize(request, manage_token, rec)
        if not via:
            logger.info("[guardian-manage] get verify_required token=%s", G.t8(manage_token))
            return _verify_required(rec)
        logger.info("[guardian-manage] get ok token=%s child=%s via=%s", G.t8(manage_token), G.u8(rec["child_user_id"]), via)
        return {
            "child_nickname": rec["nickname"],
            "age": G.child_age(rec["birth_date"]),
            "account_status": G.public_status(rec),
            "consented_at": G.kst_iso(rec["decided_at"]),
            "settings": G.settings_of(rec),
        }
    except Exception as e:  # noqa: BLE001
        logger.error("[guardian-manage] get failed token=%s err=%s", G.t8(manage_token), type(e).__name__)
        return _err(503, G.MSG_BUSY)


# ── POST /otp ────────────────────────────────────────────────────────────────
@router.post("/{manage_token}/otp")
async def manage_otp(manage_token: str, conn=Depends(get_pg)):
    try:
        rec = await _load(conn, manage_token)
        if not rec:
            logger.info("[guardian-manage] otp not_found token=%s", G.t8(manage_token))
            return _not_found()
        phone = rec["guardian_phone"] or ""
        masked = G.mask_phone(phone)
        if rec["otp_exempt"]:
            logger.info("[guardian-manage] otp skipped exempt token=%s", G.t8(manage_token))
            return {"phone_masked": masked}
        th = G.token_hash(manage_token)
        redis = get_redis()
        rl_key = f"gm:otp_rl:{th}"
        sent = await redis.incr(rl_key)
        if sent == 1 or await redis.ttl(rl_key) < 0:
            await redis.expire(rl_key, G.OTP_SEND_WINDOW)
        if sent > G.OTP_SEND_LIMIT:
            logger.info("[guardian-manage] otp rate_limited token=%s n=%d", G.t8(manage_token), sent)
            return _err(429, G.MSG_OTP_LIMIT)
        code = G.new_otp_code()
        await redis.setex(f"gm:otp:{th}", G.OTP_TTL, G.otp_digest(th, code))
        await redis.delete(f"gm:otp_try:{th}")
        notify = await send_guardian_otp(manage_token, phone, code)
        if not (notify or {}).get("sent"):
            await redis.delete(f"gm:otp:{th}")
            logger.warning("[guardian-manage] otp send failed token=%s phone_len=%d", G.t8(manage_token), len(phone))
            return _err(503, G.MSG_OTP_SEND_FAIL)
        logger.info("[guardian-manage] otp sent token=%s n=%d phone_len=%d", G.t8(manage_token), sent, len(phone))
        return {"phone_masked": masked}
    except Exception as e:  # noqa: BLE001
        logger.error("[guardian-manage] otp failed token=%s err=%s", G.t8(manage_token), type(e).__name__)
        return _err(503, G.MSG_OTP_SEND_FAIL)


# ── POST /otp/verify ─────────────────────────────────────────────────────────
@router.post("/{manage_token}/otp/verify")
async def manage_otp_verify(manage_token: str, request: Request, conn=Depends(get_pg)):
    try:
        rec = await _load(conn, manage_token)
        if not rec:
            logger.info("[guardian-manage] verify not_found token=%s", G.t8(manage_token))
            return _not_found()
        body = await _json_body(request)
        code = body.get("code")
        code = code.strip() if isinstance(code, str) else ""
        if not G.OTP_CODE_RE.match(code):
            logger.info("[guardian-manage] verify bad_format token=%s len=%d", G.t8(manage_token), len(code))
            return _err(400, G.MSG_OTP_FORMAT)
        th = G.token_hash(manage_token)
        redis = get_redis()
        otp_key, try_key = f"gm:otp:{th}", f"gm:otp_try:{th}"
        stored = await redis.get(otp_key)
        if not stored:
            logger.info("[guardian-manage] verify no_code token=%s", G.t8(manage_token))
            return _err(400, G.MSG_OTP_EXPIRED)
        if not secrets.compare_digest(str(stored), G.otp_digest(th, code)):
            tries = await redis.incr(try_key)
            if tries == 1 or await redis.ttl(try_key) < 0:
                await redis.expire(try_key, G.OTP_TTL)
            if tries >= G.OTP_MAX_TRIES:
                await redis.delete(otp_key, try_key)
                logger.info("[guardian-manage] verify wrong discarded token=%s tries=%d", G.t8(manage_token), tries)
                return _err(400, G.MSG_OTP_DISCARDED)
            logger.info("[guardian-manage] verify wrong token=%s tries=%d", G.t8(manage_token), tries)
            return _err(400, G.MSG_OTP_WRONG)
        await redis.delete(otp_key, try_key)
        session_token = secrets.token_urlsafe(32)
        await redis.setex(f"gm:sess:{G.token_hash(session_token)}", G.SESSION_TTL, th)
        logger.info("[guardian-manage] verify ok token=%s session=%s child=%s",
                    G.t8(manage_token), G.t8(session_token), G.u8(rec["child_user_id"]))
        return {"session_token": session_token, "expires_in": G.SESSION_TTL}
    except Exception as e:  # noqa: BLE001
        logger.error("[guardian-manage] verify failed token=%s err=%s", G.t8(manage_token), type(e).__name__)
        return _err(503, G.MSG_BUSY)


# ── PUT /settings ────────────────────────────────────────────────────────────
@router.put("/{manage_token}/settings")
async def manage_settings(manage_token: str, request: Request, conn=Depends(get_pg)):
    try:
        rec = await _load(conn, manage_token)
        if not rec:
            return _not_found()
        via = await _authorize(request, manage_token, rec)
        if not via:
            logger.info("[guardian-manage] settings verify_required token=%s", G.t8(manage_token))
            return _verify_required(rec)
        if G.public_status(rec) != "active":
            logger.info("[guardian-manage] settings blocked suspended token=%s", G.t8(manage_token))
            return _err(409, G.MSG_SUSPENDED_SETTINGS)
        body = await _json_body(request)
        changes = {k: body[k] for k in G.SETTING_KEYS if k in body}
        if not changes:
            return _err(400, G.MSG_SETTINGS_EMPTY)
        if any(not isinstance(v, bool) for v in changes.values()):
            return _err(400, G.MSG_SETTINGS_TYPE)
        row = await conn.fetchrow(
            "UPDATE guardian_manage SET feed_post = COALESCE($2, feed_post), dm_friends = COALESCE($3, dm_friends),"
            " updated_at = now() WHERE manage_token = $1 AND revoked_at IS NULL RETURNING feed_post, dm_friends",
            manage_token, changes.get("feed_post"), changes.get("dm_friends"),
        )
        if not row:
            return _err(409, G.MSG_SUSPENDED_SETTINGS)
        new_settings = G.settings_of(row)
        logger.info(
            "[guardian-manage] settings ok token=%s child=%s via=%s feed_post=%s dm_friends=%s",
            G.t8(manage_token), G.u8(rec["child_user_id"]), via, new_settings["feed_post"], new_settings["dm_friends"],
        )
        await _record_event(rec["child_user_id"], "settings", via, changes=changes, settings=new_settings)
        return {"settings": new_settings}
    except Exception as e:  # noqa: BLE001
        logger.error("[guardian-manage] settings failed token=%s err=%s", G.t8(manage_token), type(e).__name__)
        return _err(503, G.MSG_BUSY)


# ── POST /revoke ─────────────────────────────────────────────────────────────
@router.post("/{manage_token}/revoke")
async def manage_revoke(manage_token: str, request: Request, conn=Depends(get_pg)):
    try:
        rec = await _load(conn, manage_token)
        if not rec:
            return _not_found()
        via = await _authorize(request, manage_token, rec)
        if not via:
            logger.info("[guardian-manage] revoke verify_required token=%s", G.t8(manage_token))
            return _verify_required(rec)
        child = rec["child_user_id"]
        if rec["revoked_at"] is not None:
            logger.info("[guardian-manage] revoke already token=%s child=%s", G.t8(manage_token), G.u8(child))
            return {"message": G.MSG_REVOKED}
        async with conn.transaction():
            await conn.execute(
                "UPDATE guardian_manage SET revoked_at = now(), updated_at = now()"
                " WHERE manage_token = $1 AND revoked_at IS NULL",
                manage_token,
            )
            await conn.execute(
                "UPDATE users SET account_status = 'suspended', updated_at = now()"
                " WHERE id = $1 AND COALESCE(account_status, 'active') <> 'withdrawn'",
                child,
            )
            if rec["consent_id"] is not None:
                await conn.execute(
                    "UPDATE guardian_consents SET status = 'revoked' WHERE id = $1 AND status = 'agreed'",
                    rec["consent_id"],
                )
        # 기존 로그인 무효화: 세션 삭제 + 철회 표식(get_current_user 가 세션 없는 요청에 403)
        try:
            redis = get_redis()
            await redis.setex(ACCOUNT_SUSPENDED_KEY.format(uid=child), ACCOUNT_SUSPENDED_TTL, "1")
            await redis.delete(f"session:{child}")
        except Exception as e:  # noqa: BLE001
            logger.error("[guardian-manage] revoke session clear failed child=%s err=%s", G.u8(child), type(e).__name__)
        logger.info("[guardian-manage] revoke ok token=%s child=%s via=%s", G.t8(manage_token), G.u8(child), via)
        await _record_event(child, "revoke", via)
        return {"message": G.MSG_REVOKED}
    except Exception as e:  # noqa: BLE001
        logger.error("[guardian-manage] revoke failed token=%s err=%s", G.t8(manage_token), type(e).__name__)
        return _err(503, G.MSG_BUSY)


# ── POST /delete-request ─────────────────────────────────────────────────────
@router.post("/{manage_token}/delete-request")
async def manage_delete_request(manage_token: str, request: Request, conn=Depends(get_pg)):
    """계정 삭제 요청 → 운영 대기열(기존 오류 신고 저장소 Mongo issue_reports 재사용 — 관리자 웹 '신고' 목록에
    reason=account 로 보인다). 같은 자녀의 미처리(received·in_progress) 요청이 있으면 새로 만들지 않는다."""
    try:
        rec = await _load(conn, manage_token)
        if not rec:
            return _not_found()
        via = await _authorize(request, manage_token, rec)
        if not via:
            logger.info("[guardian-manage] delete verify_required token=%s", G.t8(manage_token))
            return _verify_required(rec)
        child = str(rec["child_user_id"])
        mongo = get_mongo()
        existing = await mongo.issue_reports.find_one({
            "user_id": child, "source": "guardian_manage", "kind": "account_delete_request",
            "status": {"$in": ["received", "in_progress"]},
        })
        if existing:
            logger.info("[guardian-manage] delete already queued token=%s child=%s", G.t8(manage_token), G.u8(child))
            return {"message": G.MSG_DELETE_REQUESTED}
        now = datetime.now(timezone.utc)
        due = G.add_business_days(now.astimezone(G.KST).date(), 10)
        exempt_note = " · 심사용 계정(otp_exempt) — 실제 삭제 전 확인" if rec["otp_exempt"] else ""
        doc = {
            "user_id": child,
            "reason": "account",
            "text": (
                f"[보호자 요청] 자녀 계정·데이터 삭제 요청 (보호자 관리 링크, 인증={via}{exempt_note}). "
                f"처리 기한(주말 제외 10일, 공휴일 미반영): {due.isoformat()}. 처리 후 보호자에게 문자 안내."
            ),
            "page_url": "guardian-manage",
            "recent_pages": [],
            "user_agent": (request.headers.get("user-agent") or "")[:400] or None,
            "app_version": None,
            "status": "received",
            "admin_note": None,
            "handled_by": None,
            "handled_at": None,
            "dm_conversation_id": None,
            "created_at": now,
            # v3.233 운영 대기열 표식(관리자 웹은 모르는 필드 — 무시됨)
            "source": "guardian_manage",
            "kind": "account_delete_request",
            "due_by": due.isoformat(),
            "otp_exempt": bool(rec["otp_exempt"]),
        }
        res = await mongo.issue_reports.insert_one(doc)
        logger.info("[guardian-manage] delete queued token=%s child=%s issue=%s via=%s",
                    G.t8(manage_token), G.u8(child), str(res.inserted_id), via)
        await _record_event(child, "delete_request", via, issue_id=str(res.inserted_id))
        return {"message": G.MSG_DELETE_REQUESTED}
    except Exception as e:  # noqa: BLE001
        logger.error("[guardian-manage] delete failed token=%s err=%s", G.t8(manage_token), type(e).__name__)
        return _err(503, G.MSG_BUSY)


# ════════════════════════════════════════════════════════════════════════════
# §6 운영 admin API (관리자 웹 화면은 다른 세션 소유 — API 만 제공)
#   GET  /api/admin/guardian/children                         어린이(보호자 관리) 목록
#   POST /api/admin/guardian/children/{child_user_id}/resend  관리 링크 재발송({"rotate": true} 면 새 토큰)
#   심사용 관리 링크 발급(otp_exempt)은 API 로 열지 않는다 — scripts/create_review_accounts_v3233.py 전용.
# ════════════════════════════════════════════════════════════════════════════
class ResendBody(BaseModel):
    rotate: bool = False


@admin_router.get("/children")
async def admin_children(page: int = 1, limit: int = 50, current_user=Depends(get_admin_user), conn=Depends(get_pg)):
    try:
        page = max(int(page), 1)
        limit = max(1, min(int(limit), 200))
    except (TypeError, ValueError):
        page, limit = 1, 50
    try:
        total = await conn.fetchval("SELECT COUNT(*) FROM guardian_manage")
        rows = await conn.fetch(
            "SELECT gm.child_user_id, gm.feed_post, gm.dm_friends, gm.otp_exempt, gm.revoked_at, gm.created_at,"
            " u.nickname, u.birth_date, u.account_status, gc.status AS consent_status, gc.decided_at, gc.guardian_phone"
            " FROM guardian_manage gm JOIN users u ON u.id = gm.child_user_id"
            " LEFT JOIN guardian_consents gc ON gc.id = gm.consent_id"
            " ORDER BY gm.created_at DESC LIMIT $1 OFFSET $2",
            limit, (page - 1) * limit,
        )
        items = [{
            "child_user_id": str(r["child_user_id"]),
            "nickname": r["nickname"],
            "age": G.child_age(r["birth_date"]),
            "account_status": r["account_status"] or "active",
            "consent_status": r["consent_status"],
            "consented_at": G.kst_iso(r["decided_at"]),
            "revoked_at": G.kst_iso(r["revoked_at"]),
            "feed_post": bool(r["feed_post"]),
            "dm_friends": bool(r["dm_friends"]),
            "otp_exempt": bool(r["otp_exempt"]),
            "phone_masked": G.mask_phone(r["guardian_phone"]),
        } for r in rows]
        logger.info("[admin-guardian] list admin=%s n=%d", G.u8(current_user.get("id")), len(items))
        return {"children": items, "pagination": {"page": page, "limit": limit, "total": int(total or 0)}}
    except Exception as e:  # noqa: BLE001
        logger.error("[admin-guardian] list failed err=%s", type(e).__name__)
        return _err(500, "목록을 불러올 수 없습니다.")


@admin_router.post("/children/{child_user_id}/resend")
async def admin_resend(child_user_id: str, body: Optional[ResendBody] = None,
                       current_user=Depends(get_admin_user), conn=Depends(get_pg)):
    rotate = bool(body and body.rotate)
    try:
        cid = uuid.UUID(str(child_user_id))
    except (TypeError, ValueError):
        return _err(404, "대상을 찾을 수 없습니다.")
    try:
        rec = await conn.fetchrow(
            "SELECT gm.manage_token, gc.guardian_name, gc.guardian_phone FROM guardian_manage gm"
            " LEFT JOIN guardian_consents gc ON gc.id = gm.consent_id WHERE gm.child_user_id = $1",
            cid,
        )
        if not rec:
            return _err(404, "대상을 찾을 수 없습니다.")
        token = rec["manage_token"]
        if rotate:
            token = G.new_manage_token()
            await conn.execute(
                "UPDATE guardian_manage SET manage_token = $2, updated_at = now() WHERE child_user_id = $1", cid, token,
            )
        notify = await send_guardian_manage_notification(token, rec["guardian_name"] or "", rec["guardian_phone"] or "")
        from .admin import _log_admin_action  # 지연 import(순환 방지)

        await _log_admin_action(conn, str(current_user["id"]), "guardian_link_resend", "user", str(cid),
                                {"rotate": rotate, "method": (notify or {}).get("method")})
        logger.info("[admin-guardian] resend admin=%s child=%s token=%s rotate=%s",
                    G.u8(current_user.get("id")), G.u8(cid), G.t8(token), rotate)
        out = {"sent": bool((notify or {}).get("sent")), "method": (notify or {}).get("method"), "rotated": rotate}
        if (notify or {}).get("manage_url"):
            out["manage_url"] = notify["manage_url"]  # 목 모드에서만(실발송이면 어댑터가 None)
        return out
    except Exception as e:  # noqa: BLE001
        logger.error("[admin-guardian] resend failed child=%s err=%s", G.u8(cid), type(e).__name__)
        return _err(500, "재발송하지 못했습니다.")

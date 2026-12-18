"""v3.233 보호자 관리(E5) — 관리 토큰·인증번호(OTP)·세션·설정 공용 로직.

정본 사양: 2_housing/백엔드_요청_보호자관리.md §1~§7 · 보호자 웹 페이지 maidol/www/guardian/index.html.

저장(PG, 대표 1줄 CREATE — DEPLOY §3-2): guardian_manage 1행/자녀
  child_user_id(UNIQUE) · consent_id(guardian_consents.id) · manage_token(UNIQUE, 만료 없음)
  · feed_post · dm_friends · otp_exempt(심사용 계정만 true) · revoked_at · created_at · updated_at
  기존 guardian_consents 는 열 추가 없이 status 만 'revoked' 로 바꾼다(동의 철회).

Redis(원문 토큰·인증번호는 저장하지 않는다 — 전부 해시 키/값):
  gm:otp:{th}      인증번호 HMAC (TTL 5분)          gm:otp_try:{th} 틀린 횟수 (TTL 5분, 5회면 폐기)
  gm:otp_rl:{th}   발송 횟수 (TTL 1시간, 5회 한도)   gm:sess:{sh}    세션 → th (TTL 30분)
  (th = sha256(manage_token) 앞 32자, sh = sha256(session_token) 앞 32자)

로그 규칙(§7): 토큰은 앞 8자만, 보호자 이름·휴대폰·인증번호 값은 남기지 않는다(길이만).
"""

import hashlib
import hmac
import logging
import re
import secrets
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Optional

from ..auth import JWT_SECRET
from ..models.user import age_years
from .guardian_notify import manage_link, send_guardian_manage_notification

logger = logging.getLogger(__name__)

KST = timezone(timedelta(hours=9))

OTP_TTL = 300               # 인증번호 유효 5분
OTP_MAX_TRIES = 5           # 5번 틀리면 폐기
OTP_SEND_LIMIT = 5          # 같은 토큰 1시간 5회
OTP_SEND_WINDOW = 3600
SESSION_TTL = 1800          # 세션 30분

MANAGE_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{20,128}$")
OTP_CODE_RE = re.compile(r"^\d{6}$")

MSG_NOT_FOUND = "보호자 관리 링크를 찾을 수 없습니다."
MSG_VERIFY_REQUIRED = "verification_required"
MSG_SUSPENDED_SETTINGS = "동의가 철회된 계정은 설정을 바꿀 수 없습니다."
MSG_OTP_LIMIT = "인증번호 요청이 너무 많습니다. 1시간 뒤에 다시 시도해 주세요."
MSG_OTP_SEND_FAIL = "인증번호를 보내지 못했습니다. 잠시 후 다시 시도해 주세요."
MSG_OTP_WRONG = "인증번호가 맞지 않습니다."
MSG_OTP_DISCARDED = "인증번호가 5번 틀려 사용할 수 없습니다. 인증번호를 다시 받아 주세요."
MSG_OTP_EXPIRED = "인증번호가 만료되었습니다. 인증번호를 다시 받아 주세요."
MSG_OTP_FORMAT = "인증번호 6자리를 입력해 주세요."
MSG_REVOKED = "동의가 철회되었습니다. 자녀 계정 이용이 중지되었습니다."
MSG_DELETE_REQUESTED = "삭제 요청이 접수되었습니다. 본인 확인 후 영업일 10일 이내에 처리하고 보호자 휴대폰으로 알려드립니다."
MSG_SETTINGS_EMPTY = "바꿀 설정이 없습니다."
MSG_SETTINGS_TYPE = "설정 값이 올바르지 않습니다."
MSG_BUSY = "잠시 후 다시 시도해 주세요."

SETTING_KEYS = ("feed_post", "dm_friends")

# 관리 레코드 조회 — 자녀 계정·동의 기록과 함께(보호자 이름은 읽지 않는다)
LOAD_SQL = (
    "SELECT gm.child_user_id, gm.consent_id, gm.feed_post, gm.dm_friends, gm.otp_exempt, gm.revoked_at,"
    " u.nickname, u.birth_date, u.account_status, gc.guardian_phone, gc.decided_at, gc.status AS consent_status"
    " FROM guardian_manage gm JOIN users u ON u.id = gm.child_user_id"
    " LEFT JOIN guardian_consents gc ON gc.id = gm.consent_id"
    " WHERE gm.manage_token = $1"
)
UPSERT_SQL = (
    "INSERT INTO guardian_manage (child_user_id, consent_id, manage_token) VALUES ($1, $2, $3)"
    " ON CONFLICT (child_user_id) DO UPDATE SET manage_token = EXCLUDED.manage_token,"
    " consent_id = EXCLUDED.consent_id, feed_post = false, dm_friends = false, revoked_at = NULL, updated_at = now()"
    " RETURNING manage_token"
)


def t8(token) -> str:
    return (token or "")[:8] or "-"


def u8(uid) -> str:
    return str(uid)[:8] if uid else "?"


def token_hash(token: str) -> str:
    return hashlib.sha256((token or "").encode("utf-8")).hexdigest()[:32]


def otp_digest(th: str, code: str) -> str:
    return hmac.new(JWT_SECRET.encode("utf-8"), f"gm-otp:{th}:{code}".encode("utf-8"), hashlib.sha256).hexdigest()


def new_manage_token() -> str:
    return secrets.token_urlsafe(32)


def new_otp_code() -> str:
    return f"{secrets.randbelow(10 ** 6):06d}"


def valid_token_format(token) -> bool:
    return isinstance(token, str) and bool(MANAGE_TOKEN_RE.match(token))


def mask_phone(phone) -> str:
    """'010-1234-5678' → '010-****-5678' (+82 표기는 0 으로 바꿔 계산). 값은 로그에 쓰지 않는다."""
    digits = re.sub(r"\D", "", phone or "")
    if digits.startswith("82") and len(digits) >= 11:
        digits = "0" + digits[2:]
    if len(digits) >= 10:
        return f"{digits[:3]}-****-{digits[-4:]}"
    if len(digits) >= 4:
        return f"***-****-{digits[-4:]}"
    return "***-****-****"


def kst_iso(dt) -> Optional[str]:
    if not isinstance(dt, datetime):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(KST).isoformat()


def child_age(birth) -> Optional[int]:
    if isinstance(birth, datetime):
        birth = birth.date()
    if not isinstance(birth, date):
        return None
    return age_years(birth, datetime.now(KST).date())


def public_status(rec) -> str:
    """페이지용 account_status: 'active' | 'suspended'(동의 철회·기타 비활성)."""
    if rec["revoked_at"] is not None:
        return "suspended"
    return "active" if (rec["account_status"] or "active") == "active" else "suspended"


def settings_of(rec) -> dict:
    return {"feed_post": bool(rec["feed_post"]), "dm_friends": bool(rec["dm_friends"])}


def add_business_days(start: date, n: int) -> date:
    """주말 제외 n 일 뒤(공휴일 미반영 — 운영 참고용 기한)."""
    d = start
    left = n
    while left > 0:
        d += timedelta(days=1)
        if d.weekday() < 5:
            left -= 1
    return d


async def issue_manage_link(conn, child_user_id, consent_id, guardian_name: str, guardian_phone: str) -> Optional[str]:
    """§2 — 가입 동의 완료 시 관리 토큰 발급(자녀 1행 — 다시 발급되면 새 토큰·설정 초기화) + 관리 링크 발송.
    반환: 목 모드면 manage_url, 실발송이면 None(어댑터가 돌려준 값 그대로)."""
    token = new_manage_token()
    saved = await conn.fetchval(
        UPSERT_SQL,
        child_user_id if isinstance(child_user_id, uuid.UUID) else uuid.UUID(str(child_user_id)),
        consent_id, token,
    )
    token = saved or token
    logger.info("[guardian-manage] issued child=%s token=%s", u8(child_user_id), t8(token))
    notify = await send_guardian_manage_notification(token, guardian_name, guardian_phone)
    return notify.get("manage_url")


__all__ = [
    "LOAD_SQL", "UPSERT_SQL", "SETTING_KEYS", "issue_manage_link", "manage_link", "mask_phone", "token_hash",
    "otp_digest", "new_otp_code", "valid_token_format", "public_status", "settings_of", "child_age", "kst_iso",
]

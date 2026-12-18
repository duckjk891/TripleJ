"""OfficialSquad — maidol_official 공식 계정 해석/시드 서비스.

CS 오류신고 → maidol_official DM 문의 채널의 백엔드 기반. 공식 계정은
`official_account_email` 로 users 에 단일 시드(role=admin, is_verified=true,
account_status=active)되며, 모든 유저와 양방향 맞팔 관계를 유지한다(가입 시
자동 맞팔 + startup 백필). 언팔 가드(follows.py)와 DM 인증 면제(dm_service)의
판정 기준으로 쓰인다.

해석된 공식 user_id 는 모듈 레벨 캐시(`_official_id`)에 담아 매 요청 DB 조회를
피한다. startup 의 ensure_official_account 가 채우고, 이후 요청은 get_official_id
/ is_official 로 캐시를 읽는다(콜드 캐시면 email 로 lazy 조회 후 캐시).

로그 prefix [official] — user_id 앞 8자만, 비밀번호/해시 원문 미로그(길이 무관).
"""

import logging
import re
import secrets
import unicodedata
import uuid

import bcrypt

from ..config import settings

logger = logging.getLogger(__name__)

# 해석된 공식 계정 user_id(str) 캐시 — startup 시드/최초 lazy 조회로 채워짐.
_official_id: str | None = None


def _short(value) -> str:
    return str(value)[:8] if value else "?"


def _hash_password(raw: str) -> str:
    """official_account_password(플레이스홀더) 해시. 빈값이면 랜덤 시크릿으로
    해시(로그인 불가 — DM 대응은 어드민 API 전용). 비밀번호 원문 미로그."""
    pw = raw or secrets.token_urlsafe(32)
    return bcrypt.hashpw(pw.encode(), bcrypt.gensalt()).decode()


async def ensure_official_account(conn) -> str:
    """공식 계정을 email 로 조회, 없으면 시드 INSERT 후 user_id(str) 반환 + 캐시.

    멱등 — 재기동마다 기존 계정을 재사용한다(중복 생성 없음).
    """
    global _official_id
    email = settings.official_account_email
    logger.info(
        "[official] ensure_official_account enter nickname=%s",
        settings.official_account_nickname,
    )
    row = await conn.fetchrow("SELECT id FROM users WHERE email = $1", email)
    if row:
        _official_id = str(row["id"])
        logger.info("[official] existing account resolved id=%s", _short(_official_id))
        return _official_id

    password_hash = _hash_password(settings.official_account_password)
    row = await conn.fetchrow(
        """INSERT INTO users (email, password_hash, nickname, role, is_verified,
                              verified_at, account_status)
           VALUES ($1, $2, $3, 'admin', TRUE, now(), 'active')
           RETURNING id""",
        email, password_hash, settings.official_account_nickname,
    )
    _official_id = str(row["id"])
    logger.info("[official] account created id=%s", _short(_official_id))
    return _official_id


async def get_official_id(conn=None) -> str | None:
    """캐시된 공식 user_id 반환. 콜드 캐시면 conn 으로 email lazy 조회 후 캐시.

    conn 미제공 + 콜드 캐시면 None(호출부가 503 등으로 처리).
    """
    global _official_id
    if _official_id:
        return _official_id
    if conn is None:
        return None
    try:
        row = await conn.fetchrow(
            "SELECT id FROM users WHERE email = $1", settings.official_account_email
        )
    except Exception:
        logger.exception("[official] get_official_id lazy lookup failed")
        return None
    if row:
        _official_id = str(row["id"])
        logger.info("[official] lazy resolved id=%s", _short(_official_id))
    return _official_id


def is_official(user_id) -> bool:
    """캐시된 공식 id 와 일치 여부(동기, DB 미접근). 콜드 캐시면 항상 False —
    호출부는 필요 시 get_official_id(conn) 으로 보강한다."""
    return bool(_official_id) and str(user_id) == _official_id


# ---------------------------------------------------------------------------
# v3.230b — 닉네임 정규화·예약어 판정 공용 구현(단일 소스).
#   가입(routes/auth.register·guardian_consent_request)·소셜 가입(routes/oauth._resolve_account)·
#   닉네임 변경(routes/auth.update_profile)이 모두 이 함수들을 쓴다. 앱 2조 사전 검사도 같은 규칙.
# ---------------------------------------------------------------------------
_NICK_WS_RE = re.compile(r"\s+")
# 보이지 않는 한글 채움·점자 공백 — 카테고리가 Lo/So 라 별도 지정(빈 닉네임 우회 방지)
NICK_INVISIBLE = frozenset("\u115f\u1160\u3164\uffa0\u2800")
NICK_REMOVE_CATEGORIES = ("Cc", "Cf")  # 제어·서식(제로폭·BOM·방향 제어 등) — 제거
# v3.230c — 길이·금지 문자 규칙도 공용(가입·보호자 가입·닉네임 변경 동일, 소셜 가입은 자르기/대체).
NICKNAME_MIN_LEN = 2
NICKNAME_MAX_LEN = 15
NICK_BAD_CATEGORIES = ("Cs", "Co")  # 서로게이트(PG 저장 불가)·사용자 정의 — 거부
# 예약어 추가 목록(공식 계정명 settings.official_account_nickname 은 별도로 항상 포함).
NICK_EXTRA_RESERVED = ("탈퇴한사용자", "MAIDOL", "MAIDOL공식", "관리자", "운영자", "admin")
_NICK_RESERVED_STRIP_RE = re.compile(r"[\s_.\-]+")


def clean_nickname(value) -> str:
    """저장용 정규화: NFC → 공백류 1칸 → Cc·Cf·채움 문자 제거 → 공백 1칸 → trim. 문자열 아니면 ""."""
    if not isinstance(value, str):
        return ""
    v = unicodedata.normalize("NFC", value)
    v = _NICK_WS_RE.sub(" ", v)
    v = "".join(
        ch for ch in v
        if ch not in NICK_INVISIBLE and unicodedata.category(ch) not in NICK_REMOVE_CATEGORIES
    )
    return _NICK_WS_RE.sub(" ", v).strip()


def reserved_key(value) -> str:
    """예약어 비교 키: NFKC → 공백류(\\s)·밑줄(_)·점(.)·하이픈(-) 전부 제거 → casefold."""
    v = unicodedata.normalize("NFKC", value if isinstance(value, str) else "")
    return _NICK_RESERVED_STRIP_RE.sub("", v).casefold()


_EXTRA_RESERVED_KEYS = frozenset(reserved_key(x) for x in NICK_EXTRA_RESERVED)


def is_reserved_nickname(nickname) -> bool:
    """예약 닉네임 여부 — clean_nickname 후 reserved_key 가 공식 계정명·추가 목록의 키와 **완전일치**.
    v3.230b: 구 규칙(trim+casefold)이 못 막던 공백·_·.·-·전각·제로폭 삽입 변형("maidol official" 등)까지 차단.
    (공식 계정 시드 ensure_official_account 는 이 함수를 거치지 않으므로 영향 없음.)"""
    if not nickname:
        return False
    key = reserved_key(clean_nickname(nickname))
    if not key:
        return False
    return key == reserved_key(settings.official_account_nickname) or key in _EXTRA_RESERVED_KEYS


def nickname_rule_reason(v):
    """clean_nickname 된 값의 규칙 위반 사유 — 통과면 None.
    판정 순서 empty → chars → length(코드포인트 2~15) → reserved (가입·변경 공통)."""
    if not v:
        return "empty"
    if any(unicodedata.category(ch) in NICK_BAD_CATEGORIES for ch in v):
        return "chars"
    if not (NICKNAME_MIN_LEN <= len(v) <= NICKNAME_MAX_LEN):
        return "length"
    if is_reserved_nickname(v):
        return "reserved"
    return None


def social_signup_nickname(raw, fallback: str) -> tuple:
    """소셜 신규 가입 닉네임 — 가입은 막지 않는다. (저장값, 사유, truncated).
    clean → 금지 문자면 대체 → 15 코드포인트 초과면 앞 15자로 자르고 끝 공백 제거 → 2자 미만(빈 값 포함)이면
    대체 → (자른 결과 포함) 예약어면 대체. 사유 ∈ ok|chars|short|reserved. 대체 이름도 15자로 보정."""
    fb = (fallback or "")[:NICKNAME_MAX_LEN]
    v = clean_nickname(raw)
    if any(unicodedata.category(ch) in NICK_BAD_CATEGORIES for ch in v):
        return fb, "chars", False
    truncated = len(v) > NICKNAME_MAX_LEN
    if truncated:
        v = v[:NICKNAME_MAX_LEN].rstrip()
    if len(v) < NICKNAME_MIN_LEN:
        return fb, "short", truncated
    if is_reserved_nickname(v):
        return fb, "reserved", truncated
    return v, "ok", truncated


async def ensure_mutual_follow(conn, user_id, provider: str = "local") -> None:
    """(user ↔ official) 양방향 follows 를 멱등 삽입. best-effort — 호출부가 예외 처리.

    공식 계정 미해석(콜드 캐시 + conn 조회 실패)이면 skip(가입 흐름 계속).
    자기 자신(공식==user)은 무시.
    """
    official_id = await get_official_id(conn)
    if not official_id:
        logger.warning(
            "[official] mutual-follow skip (official unresolved) user=%s", _short(user_id)
        )
        return
    if str(user_id) == official_id:
        return
    try:
        u = uuid.UUID(str(user_id))
        o = uuid.UUID(official_id)
    except (ValueError, TypeError):
        logger.warning("[official] mutual-follow skip (bad uuid) user=%s", _short(user_id))
        return

    # 방향① user → official
    await conn.execute(
        """INSERT INTO follows (follower_id, followee_id)
           SELECT $1, $2
           WHERE NOT EXISTS (
               SELECT 1 FROM follows WHERE follower_id = $1 AND followee_id = $2
           )""",
        u, o,
    )
    # 방향② official → user
    await conn.execute(
        """INSERT INTO follows (follower_id, followee_id)
           SELECT $1, $2
           WHERE NOT EXISTS (
               SELECT 1 FROM follows WHERE follower_id = $1 AND followee_id = $2
           )""",
        o, u,
    )
    logger.info("[official] mutual-follow user=%s provider=%s", _short(user_id), provider)

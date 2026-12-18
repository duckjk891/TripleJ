"""v3.232 어린이 모드(1차) — 연령 판정·제한 응답 공용 모듈 (PLAN v3.232 S0).

원칙(대표: "기존 기능에 문제가 절대 없도록"):
  - 킬 스위치 `settings.kids_mode_enabled` 가 False(기본)면 모든 판정 함수가 **DB·Redis 조회 없이**
    즉시 "어린이 아님/제한 없음"을 돌려준다 → 성인·어린이 모두 현행과 같은 동작.
  - 켜져 있어도 'adult'(만 14세 이상)·'teen'(만 13세)·'unknown'(생년월일 없음)은 제한 없음.
    어린이 = 만 13세 미만(KST 날짜 기준) 또는 QA 강제 목록(KIDS_TEST_CHILD_USER_IDS).
  - 라우트는 핸들러 첫 부분에 `kids_guard(...)` 한 번(어린이면 403 반환) 만 덧붙인다 — 성인은 None 을
    받아 기존 코드를 그대로 통과한다.
  - 판정 실패(DB 오류 등)는 "어린이 아님"(fail-open) + logger.error `[KidsGuard] age lookup failed`
    — 성인 기능을 절대 막지 않는다(오케스트레이터 결정).

응답 계약(앱 인터셉터는 code 로 판별, error 는 사람이 읽는 문구 — 기존 화면이 data.error 를 그대로 표시):
  403 {"error": "<한국어 안내>", "code": "child_restricted", "feature": "<기능 키>"}

로그 prefix `[kids]` — user_id 앞 8자만. 생년월일·실명·원문은 기록하지 않는다.
"""

import logging
import re
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Optional

import jwt
from fastapi.responses import JSONResponse

from ..auth import JWT_ALGORITHM, JWT_SECRET
from ..config import settings
from ..models.user import age_years

logger = logging.getLogger(__name__)

KST = timezone(timedelta(hours=9))
CHILD_AGE_LIMIT = 13      # 만 13세 미만 = child
TEEN_AGE_LIMIT = 14       # 만 13세 = teen, 만 14세 이상 = adult (기존 GUARDIAN_CONSENT_AGE 와 같은 기준)

AGE_CHILD = "child"
AGE_TEEN = "teen"
AGE_ADULT = "adult"
AGE_UNKNOWN = "unknown"

CHILD_RESTRICTED_CODE = "child_restricted"

# 보호자 허용 항목(v3.233: 보호자 관리 guardian_manage 의 feed_post·dm_friends 에서 계산 — 아래 GUARDIAN_PERMISSION_MAP)
KIDS_PERMISSION_KEYS = ("feed_write", "comment", "dm_friends")

_DEFAULT_MESSAGE = "어린이 계정에서는 쓸 수 없는 기능이에요."
_FEATURE_MESSAGES = {
    "dm": "어린이 계정은 공식 계정(MAIDOL)과만 메시지를 주고받을 수 있어요.",
    "dm_search": "어린이 계정은 공식 계정(MAIDOL)과만 메시지를 주고받을 수 있어요.",
    "dm_image": "어린이 계정에서는 사진을 보낼 수 없어요.",
    "feed_image": "어린이 계정에서는 사진을 올릴 수 없어요.",
    "feed_write": "어린이 계정은 보호자가 허용해야 글을 쓸 수 있어요.",
    "comment": "어린이 계정은 보호자가 허용해야 댓글을 쓸 수 있어요.",
    "photo": "어린이 계정에서는 사진을 올릴 수 없어요. 사진 없이 만들기를 이용해주세요.",
    "character_photo": "어린이 계정에서는 사진으로 아티스트를 만들 수 없어요. 사진 없이 만들기를 이용해주세요.",
    "location_photo": "어린이 계정에서는 장소 사진을 올릴 수 없어요.",
    "face_verify": "어린이 계정에서는 얼굴 인증을 쓸 수 없어요.",
    "voice_clone": "어린이 계정에서는 내 목소리 기능을 쓸 수 없어요. 간편 목소리를 이용해주세요.",
    "audio_upload": "어린이 계정에서는 음원 파일을 올릴 수 없어요.",
    "cover_photo": "어린이 계정에서는 사진을 올릴 수 없어요. 글로 설명하거나 건너뛰기를 이용해주세요.",
    "profile_image": "어린이 계정에서는 프로필 사진을 올릴 수 없어요. 기본 이미지를 이용해주세요.",
    # v3.247 [Club] — 어린이 클럽 개설 차단(대표 결정). 가입·활동은 기존대로 허용.
    # v3.252 — 노출 명칭 '클럽'→'크루'(대표 확정 — 코드 내부 키·라우트는 club 유지).
    "club_create": "어린이 계정은 크루를 만들 수 없어요. 크루에 가입해서 함께 즐기는 건 언제든 할 수 있어요.",
    # v3.252 [Club] — 크루 단톡방 어린이 전면 차단(PLAN 기본값 — 가입·게시판은 기존대로 허용).
    "club_chat": "어린이 계정은 크루 채팅을 쓸 수 없어요. 크루 게시판은 계속 이용할 수 있어요.",
}


def _u8(user_id) -> str:
    return str(user_id)[:8] if user_id else "?"


def kids_enabled() -> bool:
    """킬 스위치. 설정 키가 없거나(구 config) 빈값이면 False."""
    return bool(getattr(settings, "kids_mode_enabled", False))


def kst_today() -> date:
    return datetime.now(KST).date()


def age_group(birth_date, today: Optional[date] = None) -> str:
    """'child'(<13) · 'teen'(13) · 'adult'(≥14) · 'unknown'(None/해석 불가). KST 날짜 기준.

    기존 models.user.is_under_14(컨테이너 UTC date.today())는 건드리지 않는다.
    """
    if birth_date is None:
        return AGE_UNKNOWN
    if isinstance(birth_date, datetime):
        birth_date = birth_date.date()
    elif isinstance(birth_date, str):
        try:
            birth_date = date.fromisoformat(birth_date)
        except ValueError:
            return AGE_UNKNOWN
    if not isinstance(birth_date, date):
        return AGE_UNKNOWN
    years = age_years(birth_date, today or kst_today())
    if years < CHILD_AGE_LIMIT:
        return AGE_CHILD
    if years < TEEN_AGE_LIMIT:
        return AGE_TEEN
    return AGE_ADULT


_forced_cache = (None, frozenset())


def forced_child_ids() -> frozenset:
    """KIDS_TEST_CHILD_USER_IDS(쉼표 구분 UUID) → 소문자 집합. 원문 문자열이 같으면 캐시 재사용."""
    global _forced_cache
    raw = getattr(settings, "kids_test_child_user_ids", "") or ""
    if not isinstance(raw, str):
        raw = ""
    if raw == _forced_cache[0]:
        return _forced_cache[1]
    ids = frozenset(x.strip().lower() for x in raw.split(",") if x.strip())
    _forced_cache = (raw, ids)
    if ids:
        logger.info("[kids] forced test child ids loaded n=%d", len(ids))
    return ids


def is_forced_child(user_id) -> bool:
    if not user_id:
        return False
    return str(user_id).strip().lower() in forced_child_ids()


def is_child_from_row(user_id, birth_date) -> bool:
    """이미 읽어 둔 birth_date 로 판정(추가 DB 조회 없음). 킬 스위치 OFF 면 항상 False."""
    if not kids_enabled():
        return False
    if is_forced_child(user_id):
        return True
    return age_group(birth_date) == AGE_CHILD


async def is_child_user(user_id, conn=None) -> bool:
    """사용자가 어린이 모드 대상인가. 킬 스위치 OFF → DB 0회로 False.

    ON: 강제 목록 → PG `SELECT birth_date FROM users WHERE id=$1`(conn 없으면 풀에서 1회 acquire)
    → age_group=='child'. 'unknown'·'teen'·'adult' 는 False. 조회 실패는 False(fail-open) + error 로그.
    """
    if not kids_enabled():
        return False
    uid8 = _u8(user_id)
    if is_forced_child(user_id):
        logger.info("[kids] check user=%s child=True src=forced", uid8)
        return True
    try:
        uid = user_id if isinstance(user_id, uuid.UUID) else uuid.UUID(str(user_id))
    except (ValueError, TypeError, AttributeError):
        logger.warning("[kids] check invalid user id user=%s -> not child", uid8)
        return False
    try:
        if conn is not None:
            birth_date = await conn.fetchval("SELECT birth_date FROM users WHERE id = $1", uid)
        else:
            from ..database import postgres as _pgmod

            async with _pgmod._pool.acquire() as _conn:
                birth_date = await _conn.fetchval("SELECT birth_date FROM users WHERE id = $1", uid)
    except Exception as e:  # noqa: BLE001 — 판정 실패가 기능을 막지 않게(fail-open)
        # 오케스트레이터 결정(v3.232): 조회 오류 = 제한 없음(fail-open) — 성인 회귀 방지 최우선(현재 어린이 0명).
        logger.error("[KidsGuard] age lookup failed user=%s err=%s -> not child (fail-open)", uid8, type(e).__name__)
        return False
    child = age_group(birth_date) == AGE_CHILD
    logger.info("[kids] check user=%s child=%s src=pg", uid8, child)
    return child


async def birth_and_child(user_id, conn=None):
    """(birth_date, child, fetched) — 생년월일이 함께 필요한 경로(PATCH /auth/me/profile E4 잠금)용 1회 조회.

    킬 스위치 OFF → (None, False, False), DB 0회. ON → PG `SELECT birth_date` 1회(강제 목록이어도 조회 —
    잠금 비교에 기존 값이 필요) → child = 강제 목록 또는 age_group=='child'.
    조회 실패 → (None, 강제 여부, False) + error 로그(fail-open — 잠금 비교도 건너뛴다).
    """
    if not kids_enabled():
        return None, False, False
    uid8 = _u8(user_id)
    forced = is_forced_child(user_id)
    try:
        uid = user_id if isinstance(user_id, uuid.UUID) else uuid.UUID(str(user_id))
        if conn is not None:
            birth_date = await conn.fetchval("SELECT birth_date FROM users WHERE id = $1", uid)
        else:
            from ..database import postgres as _pgmod

            async with _pgmod._pool.acquire() as _conn:
                birth_date = await _conn.fetchval("SELECT birth_date FROM users WHERE id = $1", uid)
    except Exception as e:  # noqa: BLE001
        logger.error("[KidsGuard] age lookup failed user=%s err=%s -> not child (fail-open)", uid8, type(e).__name__)
        return None, forced, False
    child = forced or age_group(birth_date) == AGE_CHILD
    logger.info("[kids] check user=%s child=%s src=%s", uid8, child, "forced" if forced else "pg")
    return birth_date, child, True


async def optional_child_from_request(request) -> bool:
    """무인증 라우트(F8 광고·카탈로그)용 — Authorization Bearer(또는 ?token=) JWT 를 조용히 디코드.

    Redis 세션 조회·DAU 기록을 하지 않는다(get_current_user_optional 을 붙이면 DAU 통계가 바뀜).
    킬 스위치 OFF·토큰 없음·무효 토큰은 즉시 False.
    """
    if not kids_enabled():
        return False
    try:
        auth = request.headers.get("authorization") or ""
        raw = auth.split(" ", 1)[1].strip() if auth.startswith("Bearer ") else request.query_params.get("token")
    except Exception:  # noqa: BLE001
        return False
    if not raw:
        return False
    try:
        payload = jwt.decode(raw, JWT_SECRET, algorithms=[JWT_ALGORITHM], options={"verify_exp": True})
    except jwt.InvalidTokenError:
        return False
    uid = payload.get("id") if isinstance(payload, dict) else None
    if not uid:
        return False
    return await is_child_user(uid)


_LENIENT_DATE_RE = re.compile(
    r"^\s*(\d{4})\s*[-./년]\s*(\d{1,2})\s*[-./월]\s*(\d{1,2})\s*일?\s*(?:[T ].*)?$"
)
_COMPACT_DATE_RE = re.compile(r"^\s*(\d{4})(\d{2})(\d{2})\s*$")


def parse_birth_date_lenient(value) -> Optional[date]:
    """E4 잠금 비교 전용 관대한 날짜 해석 — "2000-01-02"·"2000-1-2"·"2000.01.02"·"2000/1/2"·
    "2000-01-02T00:00:00"·"20000102"·date/datetime → date. 해석 불가·빈값·None → None.
    (저장용 검증은 기존 models.user.parse_birth_date 그대로 — 이 함수는 '같은 날짜인가'만 판단)"""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if not isinstance(value, str):
        return None
    m = _LENIENT_DATE_RE.match(value) or _COMPACT_DATE_RE.match(value)
    if not m:
        return None
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def kids_permissions(user_id=None) -> dict:
    """기본 허용값(전부 False) — 어린이가 아니거나 보호자 관리 레코드가 없을 때의 값(동기, DB 0회).
    v3.233: 어린이의 실제 허용값은 kids_permissions_async(보호자 관리 테이블 guardian_manage 조회)."""
    return {k: False for k in KIDS_PERMISSION_KEYS}


def kids_allows(user_id, key: str) -> bool:
    """(v3.232 호환·동기) 항상 False. 서버 판정은 kids_allows_async 를 쓴다."""
    return bool(kids_permissions(user_id).get(key, False))


# ── v3.233 보호자 관리(E5) 연결 ────────────────────────────────────────────────
# guardian_manage(보호자 관리 1행/자녀): feed_post → feed_write·comment, dm_friends → dm_friends.
# 조회는 "어린이로 판정된 뒤"에만 한다(성인·킬 스위치 OFF 는 0회). 조회 실패·레코드 없음·철회(revoked_at)
# = 전부 False(fail-closed — 어린이 보호 우선, 성인 경로엔 영향 없음).
GUARDIAN_PERMISSION_MAP = {"feed_write": "feed_post", "comment": "feed_post", "dm_friends": "dm_friends"}
DM_FRIENDS_ONLY_MESSAGE = "어린이 계정은 서로 팔로우한 친구와만 메시지를 주고받을 수 있어요."
_GUARDIAN_SETTINGS_SQL = "SELECT feed_post, dm_friends, revoked_at FROM guardian_manage WHERE child_user_id = $1"
_MUTUAL_FOLLOW_SQL = (
    "SELECT (EXISTS(SELECT 1 FROM follows WHERE follower_id = $1 AND followee_id = $2)"
    " AND EXISTS(SELECT 1 FROM follows WHERE follower_id = $2 AND followee_id = $1))"
)


def _as_uuid(v):
    return v if isinstance(v, uuid.UUID) else uuid.UUID(str(v))


async def _pg_call(conn, method: str, sql: str, *args):
    if conn is not None:
        return await getattr(conn, method)(sql, *args)
    from ..database import postgres as _pgmod

    async with _pgmod._pool.acquire() as _conn:
        return await getattr(_conn, method)(sql, *args)


async def guardian_settings(user_id, conn=None):
    """보호자 관리 레코드 {feed_post, dm_friends, revoked_at} 또는 None(없음·조회 실패)."""
    try:
        return await _pg_call(conn, "fetchrow", _GUARDIAN_SETTINGS_SQL, _as_uuid(user_id))
    except Exception as e:  # noqa: BLE001 — 테이블 미생성(배포 순서)·DB 오류 → 허용 없음
        logger.warning("[kids] guardian settings lookup failed user=%s err=%s -> deny", _u8(user_id), type(e).__name__)
        return None


async def kids_permissions_async(user_id, conn=None) -> dict:
    """어린이의 보호자 허용값(서버 판정 단일 소스). 호출부는 어린이일 때만 부른다."""
    row = await guardian_settings(user_id, conn)
    if not row or row["revoked_at"] is not None:
        return kids_permissions(user_id)
    return {k: bool(row[col]) for k, col in GUARDIAN_PERMISSION_MAP.items()}


async def kids_allows_async(user_id, key: str, conn=None) -> bool:
    allowed = bool((await kids_permissions_async(user_id, conn)).get(key, False))
    logger.info("[kids] permission user=%s key=%s allowed=%s", _u8(user_id), key, allowed)
    return allowed


async def response_permissions(user_id, birth_date, conn=None):
    """E1 응답용 — 킬 스위치 ON && 어린이일 때만 guardian_manage 1회 조회해 dict, 그 외 None(추가 조회 0)."""
    if not is_child_from_row(user_id, birth_date):
        return None
    return await kids_permissions_async(user_id, conn)


async def is_mutual_follow(conn, a, b) -> bool:
    try:
        ua, ub = _as_uuid(a), _as_uuid(b)
    except (ValueError, TypeError, AttributeError):
        return False
    if ua == ub:
        return False
    try:
        return bool(await _pg_call(conn, "fetchval", _MUTUAL_FOLLOW_SQL, ua, ub))
    except Exception as e:  # noqa: BLE001
        logger.warning("[kids] mutual follow lookup failed user=%s err=%s -> deny", _u8(a), type(e).__name__)
        return False


async def child_dm_friend_status(conn, child_id, other_id) -> str:
    """F1(v3.233) — 어린이 child_id 가 other_id 와 DM 가능한가: 'ok' | 'not_allowed'(보호자 미허용) | 'not_mutual'."""
    if not await kids_allows_async(child_id, "dm_friends", conn):
        return "not_allowed"
    if not await is_mutual_follow(conn, child_id, other_id):
        return "not_mutual"
    return "ok"


def child_restricted(feature: str, user_id=None, message: Optional[str] = None) -> JSONResponse:
    logger.info("[kids] restricted feature=%s user=%s", feature, _u8(user_id))
    return JSONResponse(
        status_code=403,
        content={
            "error": message or _FEATURE_MESSAGES.get(feature, _DEFAULT_MESSAGE),
            "code": CHILD_RESTRICTED_CODE,
            "feature": feature,
        },
    )


def child_restricted_detail(feature: str, message: Optional[str] = None) -> dict:
    """HTTPException(detail=...) 경로용 본문(서비스 계층 방어 — 앱은 data.detail.code 로 판별)."""
    return {
        "error": message or _FEATURE_MESSAGES.get(feature, _DEFAULT_MESSAGE),
        "code": CHILD_RESTRICTED_CODE,
        "feature": feature,
    }


async def kids_guard(user_id, feature: str, conn=None) -> Optional[JSONResponse]:
    """어린이면 403 응답, 아니면 None. 킬 스위치 OFF 면 즉시 None(DB 0회)."""
    if not kids_enabled():
        return None
    if await is_child_user(user_id, conn):
        return child_restricted(feature, user_id)
    return None


async def kids_guard_permission(user_id, perm_key: str, feature: str, conn=None) -> Optional[JSONResponse]:
    """어린이 && 보호자 허용값(perm_key) False → 403. v3.233: 허용값 = 보호자 관리 설정."""
    if not kids_enabled():
        return None
    if await is_child_user(user_id, conn) and not await kids_allows_async(user_id, perm_key, conn):
        return child_restricted(feature, user_id)
    return None


def kids_response_fields(user_id, birth_date, is_verified, permissions: Optional[dict] = None) -> dict:
    """E1 — /auth/me·login·register·PATCH profile 응답에 덧붙이는 키 4종(추가 DB 조회 없음).

    age_group: 실제 나이 구분(킬 스위치 무관) · kids_restricted: 킬 스위치 && 어린이(강제 목록 포함)
    kids_permissions: 보호자 허용값 — v3.233: 호출부가 response_permissions() 로 구한 값(어린이만 조회)을
    permissions 로 넘기고, None 이면 전부 False(성인·킬 스위치 OFF — 추가 조회 0)
    · birth_date_locked: 킬 스위치 && 생년월일 있음 && 미인증 (본인인증 계정은 기존 잠금 규칙 그대로 — 이 키는 False).
    """
    enabled = kids_enabled()
    return {
        "age_group": age_group(birth_date),
        "kids_restricted": bool(enabled and is_child_from_row(user_id, birth_date)),
        "kids_permissions": dict(permissions) if permissions is not None else kids_permissions(user_id),
        "birth_date_locked": bool(enabled and birth_date is not None and not is_verified),
    }

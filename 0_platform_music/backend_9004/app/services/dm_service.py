"""DmSquad(v152) — 실시간 1:1 DM 서비스 계층 (Mongo/게이트/pub-sub 발행).

인스타(메타) 정책 벤치마킹 경량 실시간 DM MVP. 본인인증·관계·미성년·정지·차단
게이트를 대화 시작/전송 공통으로 강제(`assert_can_dm`). 실시간 push 는 REST
전송 핸들러가 Redis `dm:user:{peer}` 채널로 발행 → dm 라우터의 단일 pub/sub
리스너가 로컬 WebSocket 으로 팬아웃(멀티워커 대응).

v155(C안, 인스타 완전체): 전체 사용자 검색 + 메시지 요청함. 비팔로우 상대에게도
전송 가능하되 대화가 pending(요청)으로 생성 — 수신자는 수락 전 답장 불가,
메인 목록 대신 요청함 격리, 수락 → accepted / 거절 → 대화+메시지 hard delete
(발신자 미통지). legacy 문서(status 필드 부재)는 쿼리 레벨에서 accepted 취급.

Collections:
  - dm_conversations: 1:1 대화 헤더(pair_key unique, participants, unread map,
                      v155: status(accepted|pending)/requester_id/accepted_at)
  - dm_messages:      메시지 본문 (conversation_id, sender_id, text, read)
  - dm_blocks:        개별 차단 (blocker_id, blocked_id) — 대화 시작 전에도 가능

v3.407: 보낸 메시지 삭제(soft — deleted_at/deleted_by, 원문 DB 보존·응답에서만 가림)·수정
(edited_at, original_text 1회 보존, edit_history 최근 10개). 실시간 message_deleted/message_edited.

게이트/영속화는 REST 단일화. WS 는 서버→클라 push 전용(전송 안 함).
is_verified/is_banned/birth_date 는 매번 fresh Postgres 조회(세션 dict 불신).
로그 prefix [dm] — user_id/conversation_id 앞 8자만, 본문 텍스트 원문 미로그.
"""

import json
import logging
import uuid
from datetime import datetime, timezone
from typing import List, Optional

from bson import ObjectId
from bson.errors import InvalidId
from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

from ..config import settings
from ..database.minio import get_minio
from ..database.mongodb import get_mongo  # noqa: F401 (참조 편의)
from ..database.redis import get_redis
from ..models.user import is_under_14
from .media_urls import browser_image_url
from .official import get_official_id, is_official
from .referral_service import REFERRAL_CODE_RE, normalize_code
from . import kids_policy  # v3.232 F1 — 어린이 DM 방어(킬 스위치 OFF 면 no-op)

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# 상수
# ---------------------------------------------------------------------------
MAX_TEXT_LEN = 2000
LAST_MESSAGE_SUMMARY_LEN = 200
# v3.207 ⑥ — 이미지 첨부: feeds.py v3.111 image 블록 검증 관행 복제
# (본인 prefix + 길이 상한 + `..` 차단 + MinIO 실존).
MAX_IMAGE_OBJECT_NAME_LEN = 300
DM_IMAGE_PLACEHOLDER = "(사진)"  # 대화 목록 last_message_text 용 (텍스트 없는 이미지 메시지)
# v3.407 — 메시지 삭제·수정
DM_DELETED_PLACEHOLDER = "삭제된 메시지예요"  # 삭제 메시지 직렬화 text·대화 목록 요약 공용
EDIT_HISTORY_MAX = 10  # 수정 이력 보관 상한(최근 N개). 최초 원문은 original_text 로 별도 영구 보존
DEFAULT_MESSAGE_LIMIT = 30
MAX_MESSAGE_LIMIT = 100
MAX_CONVERSATIONS = 200

# 관계 게이트: 기본은 "상대가 나를 팔로우" 만 요구. True 로 바꾸면 상호 팔로우 필수.
DM_REQUIRE_MUTUAL = False

# Redis pub/sub 채널 — 사용자별 이벤트 팬아웃
DM_CHANNEL_PREFIX = "dm:user:"
DM_CHANNEL_PATTERN = "dm:user:*"

# v3.252 [Club] — 크루 단톡방 채널(클럽별). dm.py 단일 리스너가 함께 psubscribe 하고
# 수신 워커에서 해당 클럽 멤버이면서 접속 중인 소켓에만 전달(멤버십 60s 캐시 — dm.py).
CLUB_CHANNEL_PREFIX = "club:"
CLUB_CHANNEL_PATTERN = "club:*"

# 차단/정지/미성년 사실을 상대에게 드러내지 않는 일반 거부 문구
_GENERIC_DENY = "메시지를 보낼 수 없습니다."


_indexes_ready = False


async def ensure_dm_indexes():
    """Lazily create DM indexes once (points_service.ensure_indexes 패턴)."""
    global _indexes_ready
    if _indexes_ready:
        return
    mongo = get_mongo()
    await mongo.dm_conversations.create_index("pair_key", unique=True)
    await mongo.dm_conversations.create_index("participants")
    await mongo.dm_conversations.create_index("last_at")
    await mongo.dm_messages.create_index([("conversation_id", 1), ("created_at", 1)])
    await mongo.dm_messages.create_index("conversation_id")
    await mongo.dm_blocks.create_index(
        [("blocker_id", 1), ("blocked_id", 1)], unique=True
    )
    _indexes_ready = True
    logger.info("[dm] indexes ensured")


# ---------------------------------------------------------------------------
# 헬퍼
# ---------------------------------------------------------------------------
def _now() -> datetime:
    return datetime.now(timezone.utc)


def _short(value) -> str:
    return str(value)[:8] if value else "?"


def _pair_key(a, b) -> str:
    x, y = sorted([str(a), str(b)])
    return f"{x}_{y}"


def _participants(a, b) -> List[str]:
    return sorted([str(a), str(b)])


def _iso(dt) -> Optional[str]:
    if dt is None:
        return None
    if isinstance(dt, datetime):
        # Mongo 는 UTC 를 naive 로 돌려줌 — tz 미표기 시 프론트 new Date() 가
        # 로컬(KST)로 오해석해 9시간 밀림 → UTC 명시 후 직렬화 (v156.1 시간표시 픽스)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.isoformat()
    return str(dt)


def _user_channel(uid) -> str:
    return f"{DM_CHANNEL_PREFIX}{uid}"


def _serialize_message(doc: dict, *, for_admin: bool = False) -> dict:
    # v3.207 ⑥: image_object_name(sparse) → image_url 동봉. 텍스트 전용 메시지는
    # 두 필드 모두 None — 구 앱은 미지의 필드를 무시하고 text 만 렌더(안전 강등).
    image_object_name = doc.get("image_object_name")
    # v3.274: 다중 이미지 — 배열 없으면 단일 필드를 1원소 배열로 승격해 동봉(신 앱 렌더 단일화).
    # 구 앱은 미지의 image_object_names/image_urls 를 무시하고 단일 필드만 렌더(안전 강등).
    names = doc.get("image_object_names") or ([image_object_name] if image_object_name else [])
    text = doc.get("text")
    # v3.407 — 삭제된 메시지: DB 원문(text·이미지)은 신고·CS 대응용으로 보존하되 사용자 응답에는 절대 싣지 않는다.
    # text 는 빈 문자열 대신 안내 문구 — 구 앱(deleted 필드 모름)도 빈 말풍선 대신 "삭제된 메시지예요" 로 강등 렌더.
    # for_admin(관리자 CS 케이스 화면)만 원문 유지 + deleted 표식.
    deleted = bool(doc.get("deleted_at"))
    if deleted and not for_admin:
        text = DM_DELETED_PLACEHOLDER
        image_object_name = None
        names = []
    return {
        "id": str(doc["_id"]),
        "conversation_id": doc.get("conversation_id"),
        "sender_id": doc.get("sender_id"),
        "text": text,
        "created_at": _iso(doc.get("created_at")),
        "read": bool(doc.get("read")),
        "image_object_name": image_object_name,
        "image_url": browser_image_url(image_object_name) if image_object_name else None,
        "image_object_names": names,
        "image_urls": [browser_image_url(n) for n in names],
        # v3.359 [Governance] 상담 AI 가 보낸 답변 표식(앱: "AI 답변" 표시). 사람 답변·일반 메시지는 False.
        "ai_generated": bool(doc.get("ai_generated")),
        # v3.407 — 삭제·수정 표식(구 앱은 미지의 필드 무시)
        "deleted": deleted,
        "deleted_at": _iso(doc.get("deleted_at")),
        "edited": bool(doc.get("edited_at")) and not deleted,
        "edited_at": _iso(doc.get("edited_at")),
    }


async def _get_conv(mongo, conversation_id) -> Optional[dict]:
    try:
        oid = ObjectId(str(conversation_id))
    except (InvalidId, TypeError):
        return None
    return await mongo.dm_conversations.find_one({"_id": oid})


def _peer_of(conv: dict, me_id: str) -> Optional[str]:
    return next((p for p in (conv.get("participants") or []) if p != me_id), None)


# ---------------------------------------------------------------------------
# Postgres 게이트 조회 (매 게이트마다 fresh)
# ---------------------------------------------------------------------------
async def _fetch_gate_row(conn, uid):
    try:
        u = uuid.UUID(str(uid))
    except (ValueError, TypeError):
        return None
    return await conn.fetchrow(
        "SELECT is_verified, is_banned, birth_date FROM users WHERE id = $1", u
    )


async def _peer_follows_me(conn, peer_id, me_id) -> bool:
    """상대(peer)가 나(me)를 팔로우 중인가."""
    try:
        row = await conn.fetchrow(
            "SELECT 1 FROM follows WHERE follower_id = $1 AND followee_id = $2",
            uuid.UUID(str(peer_id)), uuid.UUID(str(me_id)),
        )
    except (ValueError, TypeError):
        return False
    return row is not None


async def _i_follow_peer(conn, me_id, peer_id) -> bool:
    try:
        row = await conn.fetchrow(
            "SELECT 1 FROM follows WHERE follower_id = $1 AND followee_id = $2",
            uuid.UUID(str(me_id)), uuid.UUID(str(peer_id)),
        )
    except (ValueError, TypeError):
        return False
    return row is not None


async def _is_blocked_either(mongo, me_id, peer_id) -> bool:
    doc = await mongo.dm_blocks.find_one(
        {
            "$or": [
                {"blocker_id": str(me_id), "blocked_id": str(peer_id)},
                {"blocker_id": str(peer_id), "blocked_id": str(me_id)},
            ]
        }
    )
    return doc is not None


def _deny(stage, me_id, peer_id, status_code, message):
    """게이트 거부 — 사유 코드만 로그(민감정보 X) 후 HTTPException raise."""
    logger.info(
        "[dm] gate denied stage=%s me=%s peer=%s", stage, _short(me_id), _short(peer_id)
    )
    raise HTTPException(status_code=status_code, detail=message)


async def assert_can_dm(conn, mongo, me_id, peer_id, existing_conv=None):
    """DM 안전 게이트. 실패 시 HTTPException(status_code, detail).

    ① 본인인증(me.is_verified)   ② 상대 존재 & 자기자신 아님
    ③ 둘 다 not is_banned        ④ 미성년 보호(peer 미성년이면 팔로우 필수 — 403 유지)
    ⑤ 관계 판정(v155 C안): deny 하지 않고 pending 판정용으로 계산만 —
       기존 대화가 있으면 skip(None), 없으면 "상대가 나를 팔로우" 여부 bool
    ⑥ 개별 차단(dm_blocks 양방향)
    ④·⑤ 를 위해 birth_date/is_banned/is_verified 는 fresh Postgres 조회.

    Returns: {"peer_follows_me": bool | None} — None 은 기존 대화 존재로 관계
    재검사 skip(기존 의미 유지). 호출부(get_or_create_conversation)가 이 값으로
    신규 대화 status(accepted|pending)를 결정.
    """
    me_id = str(me_id)
    peer_id = str(peer_id)

    # OfficialSquad — 상대가 maidol_official 공식 계정이면 CS 문의 채널이므로 ①
    # 본인인증을 면제(미인증 유저도 오류신고 DM 가능). 나머지 게이트는 그대로.
    peer_is_official = is_official(peer_id) or (peer_id == await get_official_id(conn))

    # ① 본인인증 (me) — 공식 상대면 is_verified 검사만 skip(계정 존재는 유지)
    me_row = await _fetch_gate_row(conn, me_id)
    if not me_row:
        _deny("verified", me_id, peer_id, 403, "본인인증 후 이용 가능합니다.")
    # v3.233 F1 — 어린이(킬 스위치 ON)는 보호자 '친구와 메시지'(dm_friends) 허용 + 서로 팔로우일 때만 공식 외 DM.
    # 어린이에게 ① 본인인증은 적용하지 않는다(보호자 동의·보호자 관리 확인으로 갈음 — 어린이는 본인인증 수단이 없음).
    # 허용·맞팔이 아니면 아래 어린이 단계가 child_restricted 로 거부한다(v3.232 의 "본인인증" 안내 대신 어린이 안내).
    # 성인·OFF 는 조회 0.
    _kids_me_dm = None
    if kids_policy.kids_enabled() and not peer_is_official and kids_policy.is_child_from_row(me_id, me_row["birth_date"]):
        _kids_me_dm = await kids_policy.child_dm_friend_status(conn, me_id, peer_id)
    if peer_is_official:
        logger.info("[dm] official exempt me=%s", _short(me_id))
    elif not me_row["is_verified"] and _kids_me_dm is None:
        _deny("verified", me_id, peer_id, 403, "본인인증 후 이용 가능합니다.")

    # ② 상대 존재 & 자기자신 아님
    if me_id == peer_id:
        _deny("self", me_id, peer_id, 400, "자기 자신에게는 메시지를 보낼 수 없습니다.")
    peer_row = await _fetch_gate_row(conn, peer_id)
    if not peer_row:
        _deny("peer_missing", me_id, peer_id, 404, "사용자를 찾을 수 없습니다.")

    # ③ 정지 계정 (사실 비노출 — 일반 문구)
    if me_row["is_banned"] or peer_row["is_banned"]:
        _deny("banned", me_id, peer_id, 403, _GENERIC_DENY)

    # v3.232 F1 — 어린이 보호(추가 단계, 킬 스위치 ON 에서만): 나 또는 상대가 어린이이고 어느 쪽도 공식 계정이
    # 아니면 거부. 공식 계정↔어린이는 양방향 허용(공지·고객센터 유지). 이미 읽은 행으로 판정(추가 조회는
    # 공식 id 캐시 미스 때만). ①~⑥ 순서·문구 불변.
    # 어린이 본인 → child_restricted 본문(앱 안내), 상대가 어린이 → 기존 ④와 같은 일반 문구(사실 비노출).
    if kids_policy.kids_enabled() and not peer_is_official:
        _me_child = kids_policy.is_child_from_row(me_id, me_row["birth_date"])
        _peer_child = kids_policy.is_child_from_row(peer_id, peer_row["birth_date"])
        if _me_child or _peer_child:
            me_is_official = is_official(me_id) or (me_id == await get_official_id(conn))
            if not me_is_official:
                # v3.233 — 어린이 쪽마다 보호자 dm_friends 허용 + 서로 팔로우여야 통과(아니면 v3.232 와 같은 거부).
                if _me_child and _kids_me_dm != "ok":
                    _deny("child", me_id, peer_id, 403, kids_policy.child_restricted_detail(
                        "dm", kids_policy.DM_FRIENDS_ONLY_MESSAGE if _kids_me_dm == "not_mutual" else None))
                if _peer_child and await kids_policy.child_dm_friend_status(conn, peer_id, me_id) != "ok":
                    _deny("child_peer", me_id, peer_id, 403, _GENERIC_DENY)
                logger.info("[dm] kids friend allowed me=%s peer=%s", _short(me_id), _short(peer_id))

    # ④ 미성년 보호 — 수신자 미성년이면 팔로우 관계 필수 (사실 비노출)
    if is_under_14(peer_row["birth_date"]) and not await _peer_follows_me(
        conn, peer_id, me_id
    ):
        _deny("minor", me_id, peer_id, 403, _GENERIC_DENY)

    # ⑤ 관계 판정(v155) — deny 없음. 기존 대화 있으면 skip(None — 상대 언팔해도
    #    기존 대화 유지), 없으면 pending 판정용 bool 계산만.
    relationship = None
    if existing_conv is None:
        ok = await _peer_follows_me(conn, peer_id, me_id)
        if DM_REQUIRE_MUTUAL:
            ok = ok and await _i_follow_peer(conn, me_id, peer_id)
        relationship = ok
        logger.info(
            "[dm] gate relationship me=%s peer=%s peer_follows_me=%s",
            _short(me_id), _short(peer_id), ok,
        )

    # ⑥ 개별 차단 (양방향, 사실 비노출)
    if await _is_blocked_either(mongo, me_id, peer_id):
        _deny("blocked", me_id, peer_id, 403, _GENERIC_DENY)

    return {"peer_follows_me": relationship}


# ---------------------------------------------------------------------------
# 유저 하이드레이션 (닉/프사)
# ---------------------------------------------------------------------------
async def hydrate_users(conn, ids) -> dict:
    """user_id 리스트 → {id: {id, nickname, profile_image, code}} (닉/프사/태그 일괄 조회).

    code = users.referral_code (v156 배틀태그 — 4자리, 비밀 아님).
    """
    uniq, seen = [], set()
    for i in ids:
        if i and i not in seen:
            seen.add(i)
            uniq.append(i)
    if not uniq:
        return {}
    uuids = []
    for i in uniq:
        try:
            uuids.append(uuid.UUID(str(i)))
        except (ValueError, TypeError):
            continue
    if not uuids:
        return {}
    rows = await conn.fetch(
        "SELECT id, nickname, profile_image, referral_code FROM users WHERE id = ANY($1::uuid[])",
        uuids,
    )
    return {
        str(r["id"]): {
            "id": str(r["id"]),
            "nickname": r["nickname"],
            "profile_image": r["profile_image"],
            "code": r["referral_code"],
        }
        for r in rows
    }


async def _serialize_conversation(conn, conv: dict, me_id: str) -> dict:
    me_id = str(me_id)
    peer_id = _peer_of(conv, me_id)
    users = await hydrate_users(conn, [peer_id]) if peer_id else {}
    peer = users.get(peer_id) or {
        "id": peer_id, "nickname": None, "profile_image": None, "code": None
    }
    unread = conv.get("unread") or {}
    return {
        "conversation_id": str(conv["_id"]),
        "peer": peer,
        "last_message_text": conv.get("last_message_text"),
        "last_sender_id": conv.get("last_sender_id"),
        "last_at": _iso(conv.get("last_at")),
        "unread": int(unread.get(me_id, 0) or 0),
        # v155: legacy 문서(status 필드 부재)는 accepted 로 정규화
        "status": conv.get("status") or "accepted",
        "requester_id": conv.get("requester_id"),
    }


# ---------------------------------------------------------------------------
# Redis pub/sub 발행
# ---------------------------------------------------------------------------
async def publish_to_user(uid, event: dict):
    """사용자 채널로 이벤트 발행. 실패는 흡수(실시간 끊겨도 REST 폴백)."""
    try:
        redis = get_redis()
        if redis is None:
            return
        await redis.publish(_user_channel(str(uid)), json.dumps(event))
    except Exception:
        logger.exception("[dm] publish failed uid=%s", _short(uid))


async def publish_to_club(club_id, event: dict):
    """v3.252 [Club] — 크루 채널(club:{club_id})로 이벤트 발행. 실패는 흡수(REST 폴백)."""
    try:
        redis = get_redis()
        if redis is None:
            return
        await redis.publish(f"{CLUB_CHANNEL_PREFIX}{club_id}", json.dumps(event))
    except Exception:
        logger.exception("[dm] club publish failed club=%s", _short(club_id))


# ---------------------------------------------------------------------------
# 대화 / 메시지
# ---------------------------------------------------------------------------
async def get_or_create_conversation(conn, mongo, me_id, peer_id) -> dict:
    """게이트 통과 시 기존 대화 반환 or 신규 생성. pair_key unique 로 중복 방지."""
    await ensure_dm_indexes()
    me_id, peer_id = str(me_id), str(peer_id)
    pair = _pair_key(me_id, peer_id)
    existing = await mongo.dm_conversations.find_one({"pair_key": pair})
    gate = await assert_can_dm(conn, mongo, me_id, peer_id, existing_conv=existing)
    if existing:
        logger.info(
            "[dm] conversation reuse conv=%s me=%s peer=%s",
            _short(existing["_id"]), _short(me_id), _short(peer_id),
        )
        return await _serialize_conversation(conn, existing, me_id)

    now = _now()
    parts = _participants(me_id, peer_id)
    # v155: 상대가 나를 팔로우 → 즉시 accepted, 아니면 pending(메시지 요청)
    status = "accepted" if gate.get("peer_follows_me") else "pending"
    doc = {
        "participants": parts,
        "pair_key": pair,
        "last_message_text": None,
        "last_sender_id": None,
        "last_at": now,
        "unread": {parts[0]: 0, parts[1]: 0},
        "status": status,
        "requester_id": me_id,
        "accepted_at": now if status == "accepted" else None,
        "created_at": now,
        "updated_at": now,
    }
    try:
        res = await mongo.dm_conversations.insert_one(doc)
        doc["_id"] = res.inserted_id
        logger.info(
            "[dm] conversation created conv=%s me=%s peer=%s status=%s",
            _short(doc["_id"]), _short(me_id), _short(peer_id), status,
        )
    except DuplicateKeyError:
        # 동시 생성 경쟁 — 재조회로 흡수
        doc = await mongo.dm_conversations.find_one({"pair_key": pair})
        logger.info(
            "[dm] conversation race resolved conv=%s me=%s peer=%s",
            _short(doc["_id"]) if doc else "?", _short(me_id), _short(peer_id),
        )
    return await _serialize_conversation(conn, doc, me_id)


def _conv_sort_key(item: dict):
    """대화 목록 정렬키 (v168) — 1차 last_at(분 단위 절삭) desc, 2차 닉네임 오름차순.

    브로드캐스트 fan-out 은 순차 발송이라 last_at 이 밀리초 단위로 전부 다르지만,
    화면 표시는 분 단위(오후 07:45)라 사용자에겐 "같은 시각인데 무순서"로 보인다.
    → 동률 판정을 표시 단위(분)로 묶는다: ISO(UTC) 문자열 앞 16자
    ("YYYY-MM-DDTHH:MM")로 절삭해 같은 분이면 닉네임순.
    닉네임은 casefold 후 유니코드 코드포인트 순 — 숫자 < 영문 < 한글(가나다)로
    사용자 기대 순서와 일치. 닉네임 없으면 뒤로.
    """
    minute = (item.get("last_at") or "")[:16]
    nick = ((item.get("peer") or {}).get("nickname") or "￿").casefold()
    return (minute, nick)


def sort_conversations(items: List[dict]) -> List[dict]:
    """1차 last_at(분) desc + 2차 닉네임 asc 정렬 (v168 공용 — 목록/요청함)."""
    # 파이썬 안정 정렬: 닉네임 asc 로 먼저 정렬한 뒤 분 단위 desc 재정렬.
    by_nick = sorted(items, key=lambda c: _conv_sort_key(c)[1])
    return sorted(by_nick, key=lambda c: _conv_sort_key(c)[0], reverse=True)


async def _hydrate_conversation_list(conn, convs, me_id) -> List[dict]:
    """대화 doc 리스트 → peer 닉/프사 일괄 하이드레이션 + serialize (v155 공용)."""
    peer_ids = [p for c in convs for p in (c.get("participants") or []) if p != me_id]
    users = await hydrate_users(conn, peer_ids)
    out = []
    for c in convs:
        peer_id = _peer_of(c, me_id)
        peer = users.get(peer_id) or {
            "id": peer_id, "nickname": None, "profile_image": None, "code": None
        }
        unread = c.get("unread") or {}
        out.append(
            {
                "conversation_id": str(c["_id"]),
                "peer": peer,
                "last_message_text": c.get("last_message_text"),
                "last_sender_id": c.get("last_sender_id"),
                "last_at": _iso(c.get("last_at")),
                "unread": int(unread.get(me_id, 0) or 0),
                "status": c.get("status") or "accepted",
                "requester_id": c.get("requester_id"),
            }
        )
    return out


async def list_conversations(conn, mongo, me_id) -> List[dict]:
    """내 대화 목록 (last_at desc, peer 닉/프사 일괄 하이드레이션).

    v155: 남이 보낸 pending(메시지 요청)은 제외 — 요청함(list_requests)에서만
    노출. 내가 보낸 pending 은 인스타처럼 내 목록에 표시(requester_id=me).
    legacy 문서(status 필드 부재)는 `$ne: "pending"` 으로 자동 accepted 취급.
    """
    await ensure_dm_indexes()
    me_id = str(me_id)
    convs = (
        await mongo.dm_conversations.find(
            {
                "participants": me_id,
                "$or": [{"status": {"$ne": "pending"}}, {"requester_id": me_id}],
            }
        )
        .sort("last_at", -1)
        .to_list(length=MAX_CONVERSATIONS)
    )
    hydrated = await _hydrate_conversation_list(conn, convs, me_id)
    # v168 — 동률(last_at 동일, 예: 브로드캐스트 동시발송) 2차 닉네임 정렬
    return sort_conversations(hydrated)


async def get_messages(mongo, conversation_id, me_id, before=None, limit=DEFAULT_MESSAGE_LIMIT) -> List[dict]:
    """대화 메시지 페이지네이션 (참여자 검증, created_at/_id desc → 프론트 reverse)."""
    me_id = str(me_id)
    conv = await _get_conv(mongo, conversation_id)
    if not conv:
        raise HTTPException(status_code=404, detail="대화를 찾을 수 없습니다.")
    if me_id not in (conv.get("participants") or []):
        raise HTTPException(status_code=403, detail="대화 참여자가 아닙니다.")

    try:
        limit = int(limit)
    except (ValueError, TypeError):
        limit = DEFAULT_MESSAGE_LIMIT
    limit = max(1, min(limit, MAX_MESSAGE_LIMIT))

    cid = str(conv["_id"])
    query = {"conversation_id": cid}
    if before:
        try:
            query["_id"] = {"$lt": ObjectId(str(before))}
        except (InvalidId, TypeError):
            pass
    docs = (
        await mongo.dm_messages.find(query)
        .sort("_id", -1)
        .limit(limit)
        .to_list(length=limit)
    )
    return [_serialize_message(d) for d in docs]


def _validate_image_object_name(me_id: str, image_object_name) -> Optional[str]:
    """v3.207 ⑥ — 이미지 첨부 검증 (feeds.py v3.111 image 블록 관행 복제).

    본인 업로드(`dm/{user_id}/`) prefix 필수 + `..` 차단 + 길이 상한 + MinIO 실존.
    빈값이면 None 반환(이미지 없음), 위반 시 HTTPException(400).
    object_name 은 UUID 경로라 로그 허용(코드/토큰 아님) — 꼬리 40자만.
    """
    obj = str(image_object_name or "").strip()
    if not obj:
        return None
    prefix = f"dm/{me_id}/"
    if (
        ".." in obj
        or len(obj) > MAX_IMAGE_OBJECT_NAME_LEN
        or not obj.startswith(prefix)
    ):
        logger.info("[dm] image_check invalid me=%s obj=%s", _short(me_id), obj[:40])
        raise HTTPException(status_code=400, detail="이미지 정보가 올바르지 않습니다.")
    try:
        get_minio().stat_object(
            bucket_name=settings.minio_bucket_images, object_name=obj,
        )
    except Exception:
        logger.info("[dm] image_check missing me=%s obj=%s", _short(me_id), obj[-40:])
        raise HTTPException(status_code=400, detail="존재하지 않는 이미지입니다.")
    return obj


MAX_IMAGES_PER_MESSAGE = 5  # v3.274: 한 메시지 이미지 상한 (앱 DM_MAX_IMAGES 와 짝)


async def send_message(
    conn, mongo, me_id, conversation_id, text, notice_id=None, image_object_name=None,
    image_object_names=None,
) -> dict:
    """메시지 전송 — 참여자 검증 + 게이트 재검사(대화존재 시 관계 skip) + 저장 +
    conversation last_* 갱신 + 상대 unread+1 + Redis publish `dm:user:{peer}`.

    v194 `notice_id`(optional, keyword): 공지(전체발송)로 배포된 사본만
    `notice_id` 필드를 갖는다 — 읽음 집계(notice_service._read_stats)의 유일한
    묶음 키. **값이 없으면 저장 문서는 기존과 완전히 동일**(사적 DM 무영향).

    v3.207 ⑥ `image_object_name`(optional, keyword): 이미지 첨부 — text 또는
    image 중 최소 1개 필수. image 는 본인 `dm/{user_id}/` prefix + MinIO 실존
    검증(_validate_image_object_name). 저장 문서에는 sparse 로만 기록되어
    **값이 없으면 저장 문서·직렬화 값 기존과 동일**(구 앱 하위호환 — 구 앱은
    image 필드를 무시하고 text 만 렌더). 이미지 단독 메시지의 대화 목록
    last_message_text 는 "(사진)"."""
    me_id = str(me_id)
    text = (text or "").strip()
    # v3.274: 단일+배열 병합 → 장별 검증(본인 prefix·실존), 중복 제거, 상한 5장.
    # 검증 실패 장은 조용히 버리지 않고 전체 거부 — 증빙 누락 오인 방지.
    merged: list = []
    for raw in ([image_object_name] if image_object_name else []) + list(image_object_names or []):
        v = _validate_image_object_name(me_id, raw)
        if not v:
            raise HTTPException(status_code=400, detail="첨부 이미지가 유효하지 않습니다.")
        if v not in merged:
            merged.append(v)
    if len(merged) > MAX_IMAGES_PER_MESSAGE:
        raise HTTPException(
            status_code=400,
            detail=f"이미지는 메시지당 최대 {MAX_IMAGES_PER_MESSAGE}장까지 첨부할 수 있습니다.",
        )
    image_object_name = merged[0] if merged else None
    if not text and not image_object_name:
        raise HTTPException(
            status_code=400, detail=f"메시지는 1~{MAX_TEXT_LEN}자여야 합니다."
        )
    if text and len(text) > MAX_TEXT_LEN:
        raise HTTPException(
            status_code=400, detail=f"메시지는 1~{MAX_TEXT_LEN}자여야 합니다."
        )
    conv = await _get_conv(mongo, conversation_id)
    if not conv:
        raise HTTPException(status_code=404, detail="대화를 찾을 수 없습니다.")
    if me_id not in (conv.get("participants") or []):
        raise HTTPException(status_code=403, detail="대화 참여자가 아닙니다.")
    peer_id = _peer_of(conv, me_id)

    # v155: pending 대화의 수신자(비요청자)는 수락 전 답장 불가
    if conv.get("status") == "pending" and me_id != conv.get("requester_id"):
        _deny(
            "pending_reply", me_id, peer_id, 403,
            "메시지 요청을 수락한 후에 답장할 수 있습니다.",
        )

    # 전송 시 게이트 재검사 (기존 대화 존재 → 관계 게이트 skip)
    await assert_can_dm(conn, mongo, me_id, peer_id, existing_conv=conv)

    now = _now()
    cid = str(conv["_id"])
    doc = {
        "conversation_id": cid,
        "sender_id": me_id,
        "text": text or None,
        "created_at": now,
        "read": False,
    }
    # v194: 공지 배포 사본만 묶음 키를 갖는다(sparse) — 값 없으면 doc 불변
    if notice_id:
        doc["notice_id"] = str(notice_id)
    # v3.207 ⑥: 이미지 첨부 사본만 필드를 갖는다(sparse) — 값 없으면 doc 불변
    if image_object_name:
        doc["image_object_name"] = image_object_name
    # v3.274: 2장 이상일 때만 배열 sparse 저장(1장·무첨부 문서는 기존과 동일)
    if len(merged) > 1:
        doc["image_object_names"] = merged
    res = await mongo.dm_messages.insert_one(doc)
    doc["_id"] = res.inserted_id

    # v3.207 ⑥: 이미지 단독 메시지는 목록 요약을 "(사진)" 으로 (구 앱 목록도 안전)
    last_summary = text[:LAST_MESSAGE_SUMMARY_LEN] if text else DM_IMAGE_PLACEHOLDER
    await mongo.dm_conversations.update_one(
        {"_id": conv["_id"]},
        {
            "$set": {
                "last_message_text": last_summary,
                "last_sender_id": me_id,
                "last_at": now,
                "updated_at": now,
            },
            "$inc": {f"unread.{peer_id}": 1},
        },
    )

    message = _serialize_message(doc)
    event = {
        "type": "message",
        "conversation_id": cid,
        "message": message,
        # v155: 수신측이 요청함/메인 목록 갱신을 분기할 수 있도록 상태 동봉
        "conversation_status": conv.get("status") or "accepted",
    }
    # 상대에게 실시간 push (본인은 REST 응답으로 echo)
    await publish_to_user(peer_id, event)
    logger.info(
        "[dm] message sent conv=%s me=%s peer=%s len=%d img=%s notice=%s",
        _short(cid), _short(me_id), _short(peer_id), len(text),
        "y" if image_object_name else "-",
        _short(notice_id) if notice_id else "-",
    )
    return message


# ---------------------------------------------------------------------------
# v3.407 — 보낸 메시지 삭제·수정 (발신자 본인만, 기한 없음, 공식 CS 대화 포함)
# ---------------------------------------------------------------------------
# 원문 보존 원칙: 삭제는 soft delete(deleted_at/deleted_by 만 기록, text·이미지 필드는 그대로 DB 보존 —
# 신고 증거·관리자 신고 큐(admin.py 원본 조회)·CS 대응용). 사용자 응답은 _serialize_message 가 가린다.
# 수정은 최초 원문을 original_text 로 1회 보존 + edit_history(직전 문구들, 최근 EDIT_HISTORY_MAX 개).
async def _get_own_message(mongo, conversation_id, message_id, me_id, action: str):
    """삭제·수정 공통 검증 — 대화 404 / 참여자 403 / 메시지 404(다른 대화 소속 포함) / 발신자 본인 403."""
    conv = await _get_conv(mongo, conversation_id)
    if not conv:
        logger.info("[dm] %s denied (conv not found) conv=%s me=%s", action, _short(conversation_id), _short(me_id))
        raise HTTPException(status_code=404, detail="대화를 찾을 수 없습니다.")
    if me_id not in (conv.get("participants") or []):
        logger.info("[dm] %s denied (not participant) conv=%s me=%s", action, _short(conv["_id"]), _short(me_id))
        raise HTTPException(status_code=403, detail="대화 참여자가 아닙니다.")
    cid = str(conv["_id"])
    try:
        moid = ObjectId(str(message_id))
    except (InvalidId, TypeError):
        moid = None
    msg = await mongo.dm_messages.find_one({"_id": moid, "conversation_id": cid}) if moid else None
    if not msg:
        logger.info("[dm] %s denied (msg not found) conv=%s msg=%s me=%s", action, _short(cid), _short(message_id), _short(me_id))
        raise HTTPException(status_code=404, detail="메시지를 찾을 수 없어요.")
    if str(msg.get("sender_id")) != me_id:
        logger.info("[dm] %s denied (not sender) conv=%s msg=%s me=%s", action, _short(cid), _short(message_id), _short(me_id))
        raise HTTPException(status_code=403, detail="내가 보낸 메시지만 바꿀 수 있어요.")
    return conv, msg


async def _update_preview_if_last(mongo, conv: dict, msg: dict, me_id: str, summary: str) -> bool:
    """이 메시지가 대화의 마지막 메시지면 목록 요약(last_message_text)만 교체. last_at·unread 는 불변(정렬 유지).

    send_message 는 메시지 created_at 과 대화 last_at 에 같은 now 를 쓰므로 (last_at==created_at && last_sender_id==me)
    조건부 갱신이 '마지막 메시지' 판정 + 동시 새 메시지 경쟁 방지를 원자적으로 겸한다."""
    created = msg.get("created_at")
    if created is None:
        return False
    res = await mongo.dm_conversations.update_one(
        {"_id": conv["_id"], "last_at": created, "last_sender_id": me_id},
        {"$set": {"last_message_text": summary, "updated_at": _now()}},
    )
    return res.matched_count > 0


async def _publish_message_change(conv: dict, me_id: str, event: dict) -> None:
    """상대 + 본인(다른 기기·탭) 모두에게 발행. 실패는 publish_to_user 가 흡수."""
    peer_id = _peer_of(conv, me_id)
    if peer_id:
        await publish_to_user(peer_id, event)
    await publish_to_user(me_id, event)


async def delete_message(mongo, conversation_id, message_id, me_id) -> dict:
    """보낸 메시지 삭제(soft) — 발신자만. 이미 삭제면 멱등 200. 마지막 메시지면 목록 요약 '삭제된 메시지예요'.
    실시간 `message_deleted` 를 상대·본인에게 발행."""
    me_id = str(me_id)
    conv, msg = await _get_own_message(mongo, conversation_id, message_id, me_id, "delete_message")
    cid = str(conv["_id"])
    mid = str(msg["_id"])
    if msg.get("deleted_at"):
        logger.info("[dm] delete_message already deleted conv=%s msg=%s me=%s", _short(cid), _short(mid), _short(me_id))
        return {"message": _serialize_message(msg), "preview_updated": False, "last_message_text": None}
    now = _now()
    res = await mongo.dm_messages.update_one(
        {"_id": msg["_id"], "deleted_at": None},
        {"$set": {"deleted_at": now, "deleted_by": me_id}},
    )
    msg["deleted_at"] = now
    msg["deleted_by"] = me_id
    preview = await _update_preview_if_last(mongo, conv, msg, me_id, DM_DELETED_PLACEHOLDER)
    message = _serialize_message(msg)
    event = {
        "type": "message_deleted",
        "conversation_id": cid,
        "message_id": mid,
        "message": message,
        "last_message_text": DM_DELETED_PLACEHOLDER if preview else None,
    }
    await _publish_message_change(conv, me_id, event)
    logger.info(
        "[dm] message deleted conv=%s msg=%s me=%s modified=%d preview=%s",
        _short(cid), _short(mid), _short(me_id), res.modified_count, "y" if preview else "-",
    )
    return {"message": message, "preview_updated": preview, "last_message_text": event["last_message_text"]}


async def edit_message(conn, mongo, conversation_id, message_id, me_id, text) -> dict:
    """보낸 메시지 수정 — 발신자만, 삭제된 메시지 불가(409). 사진 메시지는 글 부분만 수정(빈 글 허용).
    길이 규칙은 send_message 와 동일(1~MAX_TEXT_LEN, 사진 있으면 0 허용). 전송 게이트(assert_can_dm:
    정지·차단·어린이 보호)를 재검사 — 차단된 상대에게 수정으로 새 내용을 보내는 우회 차단.
    금칙어·어린이 검사(word_filter)는 라우트에서 send 와 같은 방식으로 선행."""
    me_id = str(me_id)
    text = (text or "").strip()
    if len(text) > MAX_TEXT_LEN:
        raise HTTPException(status_code=400, detail=f"메시지는 1~{MAX_TEXT_LEN}자여야 합니다.")
    conv, msg = await _get_own_message(mongo, conversation_id, message_id, me_id, "edit_message")
    cid = str(conv["_id"])
    mid = str(msg["_id"])
    if msg.get("deleted_at"):
        logger.info("[dm] edit_message denied (deleted) conv=%s msg=%s me=%s", _short(cid), _short(mid), _short(me_id))
        raise HTTPException(status_code=409, detail="삭제된 메시지는 수정할 수 없어요.")
    has_images = bool(msg.get("image_object_name") or msg.get("image_object_names"))
    if not text and not has_images:
        raise HTTPException(status_code=400, detail=f"메시지는 1~{MAX_TEXT_LEN}자여야 합니다.")
    old_text = msg.get("text") or ""
    if text == old_text:
        logger.info("[dm] edit_message no change conv=%s msg=%s me=%s", _short(cid), _short(mid), _short(me_id))
        return {"message": _serialize_message(msg), "preview_updated": False, "last_message_text": None}

    peer_id = _peer_of(conv, me_id)
    # pending 대화의 수신자는 원래 보낸 메시지가 없지만, 방어적으로 send 와 같은 규칙 유지
    if conv.get("status") == "pending" and me_id != conv.get("requester_id"):
        _deny("pending_edit", me_id, peer_id, 403, "메시지 요청을 수락한 후에 답장할 수 있습니다.")
    await assert_can_dm(conn, mongo, me_id, peer_id, existing_conv=conv)

    now = _now()
    set_fields = {"text": text or None, "edited_at": now}
    if "original_text" not in msg:
        set_fields["original_text"] = msg.get("text")  # 최초 원문 1회 영구 보존(이력 상한과 무관)
    res = await mongo.dm_messages.update_one(
        {"_id": msg["_id"], "deleted_at": None},
        {
            "$set": set_fields,
            "$push": {"edit_history": {
                "$each": [{"text": msg.get("text"), "replaced_at": now}],
                "$slice": -EDIT_HISTORY_MAX,
            }},
        },
    )
    if res.matched_count == 0:
        # 검증 직후 다른 기기에서 삭제된 경쟁
        logger.info("[dm] edit_message lost race (deleted) conv=%s msg=%s me=%s", _short(cid), _short(mid), _short(me_id))
        raise HTTPException(status_code=409, detail="삭제된 메시지는 수정할 수 없어요.")
    msg.update(set_fields)
    summary = text[:LAST_MESSAGE_SUMMARY_LEN] if text else DM_IMAGE_PLACEHOLDER
    preview = await _update_preview_if_last(mongo, conv, msg, me_id, summary)
    message = _serialize_message(msg)
    event = {
        "type": "message_edited",
        "conversation_id": cid,
        "message_id": mid,
        "message": message,
        "last_message_text": summary if preview else None,
    }
    await _publish_message_change(conv, me_id, event)
    logger.info(
        "[dm] message edited conv=%s msg=%s me=%s len=%d->%d preview=%s",
        _short(cid), _short(mid), _short(me_id), len(old_text), len(text), "y" if preview else "-",
    )
    return {"message": message, "preview_updated": preview, "last_message_text": event["last_message_text"]}


async def mark_read(mongo, conversation_id, me_id) -> dict:
    """내 unread=0 + 상대발신 미읽음 메시지 read=true 일괄.

    v195: 상대에게는 `read`(읽음표시 동기화), 본인에게는 `unread`(헤더 뱃지/다른 탭
    즉시 동기화, count 미동봉 — 프론트가 GET /unread-count 로 재조회한다).
    본인에게 `read` 를 발행하면 안 된다 — DmInboxPage 가 "상대가 내 메시지를 읽음"
    으로 해석해 거짓 읽음표시를 켠다.
    """
    me_id = str(me_id)
    conv = await _get_conv(mongo, conversation_id)
    if not conv:
        raise HTTPException(status_code=404, detail="대화를 찾을 수 없습니다.")
    if me_id not in (conv.get("participants") or []):
        raise HTTPException(status_code=403, detail="대화 참여자가 아닙니다.")
    cid = str(conv["_id"])

    # v155: pending 요청의 수신자 열람은 no-op — 요청 열람 사실을 발신자에게
    # 노출하지 않음(read 이벤트 미발행) + unread 는 수락 시점까지 보존.
    if conv.get("status") == "pending" and me_id != conv.get("requester_id"):
        logger.info(
            "[dm] mark_read skipped (pending request) conv=%s me=%s",
            _short(cid), _short(me_id),
        )
        return {"conversation_id": cid, "read": False, "marked": 0}

    # v195: 뱃지가 실제로 줄어드는 경우에만 본인 대상 이벤트를 발행하기 위해 직전값 캡처.
    prev_unread = int((conv.get("unread") or {}).get(me_id, 0) or 0)

    await mongo.dm_conversations.update_one(
        {"_id": conv["_id"]}, {"$set": {f"unread.{me_id}": 0}}
    )
    result = await mongo.dm_messages.update_many(
        {"conversation_id": cid, "sender_id": {"$ne": me_id}, "read": False},
        {"$set": {"read": True}},
    )
    peer_id = _peer_of(conv, me_id)
    # v196 ⑤: 실제로 읽음 처리된 상대 발신 메시지가 있을 때만 발행한다.
    # 조건은 반드시 `result.modified_count > 0` 단독 — prev_unread(내 뱃지 카운터)는
    # peer 의 읽음표시와 무관하므로 아래 self-unread 가드를 복사하면 안 된다.
    if peer_id and result.modified_count > 0:
        # 상대에게 "읽음" 알림 (읽음표시 동기화)
        await publish_to_user(peer_id, {"type": "read", "conversation_id": cid})
        logger.info(
            "[dm] mark_read peer-read published conv=%s me=%s marked=%d",
            _short(cid), _short(me_id), result.modified_count,
        )
    else:
        logger.info(
            "[dm] mark_read peer-read skipped (nothing marked) conv=%s me=%s",
            _short(cid), _short(me_id),
        )
    # v195: 본인의 헤더 뱃지/다른 탭 즉시 동기화.
    # 타입은 반드시 "unread" — "read" 를 본인에게 보내면 DmInboxPage 가
    # "상대가 내 메시지를 읽음" 으로 해석해 거짓 읽음표시를 켠다.
    # count 는 동봉하지 않는다 — 프론트가 GET /unread-count 로 재조회하며
    # 그 응답만이 {count, requests} 를 함께 갖는 단일 진실원천이다.
    if prev_unread > 0 or result.modified_count > 0:
        await publish_to_user(me_id, {"type": "unread", "conversation_id": cid})
        logger.info(
            "[dm] mark_read self-unread published conv=%s me=%s prev_unread=%d marked=%d",
            _short(cid), _short(me_id), prev_unread, result.modified_count,
        )
    else:
        logger.info(
            "[dm] mark_read self-unread skipped (nothing to clear) conv=%s me=%s",
            _short(cid), _short(me_id),
        )
    logger.info(
        "[dm] mark_read conv=%s me=%s marked=%d",
        _short(cid), _short(me_id), result.modified_count,
    )
    return {"conversation_id": cid, "read": True, "marked": result.modified_count}


async def unread_total(mongo, me_id) -> int:
    """헤더 배지용 총 unread 합 — v155: accepted(및 legacy) 대화만 집계."""
    me_id = str(me_id)
    total = 0
    cursor = mongo.dm_conversations.find(
        {"participants": me_id, "status": {"$ne": "pending"}}, {"unread": 1}
    )
    async for c in cursor:
        total += int((c.get("unread") or {}).get(me_id, 0) or 0)
    return total


# ---------------------------------------------------------------------------
# 메시지 요청함 (v155 — 인스타 C안: pending 격리 / 수락 / 거절)
# ---------------------------------------------------------------------------
def _requests_filter(me_id: str) -> dict:
    """내가 '받은' pending 요청 필터 (내가 보낸 pending 은 내 메인 목록 소관)."""
    return {
        "participants": me_id,
        "status": "pending",
        "requester_id": {"$ne": me_id},
    }


async def requests_count(mongo, me_id) -> int:
    """헤더/탭 배지용 — 내가 받은 pending 메시지 요청 수."""
    me_id = str(me_id)
    return await mongo.dm_conversations.count_documents(_requests_filter(me_id))


async def list_requests(conn, mongo, me_id) -> List[dict]:
    """내가 받은 메시지 요청 목록 (pending && requester != me, last_at desc)."""
    await ensure_dm_indexes()
    me_id = str(me_id)
    convs = (
        await mongo.dm_conversations.find(_requests_filter(me_id))
        .sort("last_at", -1)
        .to_list(length=MAX_CONVERSATIONS)
    )
    logger.info("[dm] list_requests me=%s count=%d", _short(me_id), len(convs))
    hydrated = await _hydrate_conversation_list(conn, convs, me_id)
    # v168 — 요청함도 동일 규칙(1차 last_at desc, 2차 닉네임 asc)
    return sort_conversations(hydrated)


def _assert_request_receiver(conv, me_id, cid_hint, action: str) -> None:
    """accept/decline 공통 검증 — 참여자 404/403, pending 400, 수신자 본인 403."""
    if not conv:
        logger.info("[dm] %s denied (not found) conv=%s me=%s", action, _short(cid_hint), _short(me_id))
        raise HTTPException(status_code=404, detail="대화를 찾을 수 없습니다.")
    if me_id not in (conv.get("participants") or []):
        logger.info("[dm] %s denied (not participant) conv=%s me=%s", action, _short(conv["_id"]), _short(me_id))
        raise HTTPException(status_code=403, detail="대화 참여자가 아닙니다.")
    if (conv.get("status") or "accepted") != "pending":
        logger.info("[dm] %s denied (not pending) conv=%s me=%s", action, _short(conv["_id"]), _short(me_id))
        raise HTTPException(status_code=400, detail="이미 처리된 요청입니다.")
    if me_id == conv.get("requester_id"):
        logger.info("[dm] %s denied (requester self) conv=%s me=%s", action, _short(conv["_id"]), _short(me_id))
        raise HTTPException(status_code=403, detail="메시지 요청의 수신자만 처리할 수 있습니다.")


async def accept_request(conn, mongo, cid, me_id) -> dict:
    """메시지 요청 수락 — 수신자만. status→accepted, 요청자에게 WS accepted 발행."""
    me_id = str(me_id)
    conv = await _get_conv(mongo, cid)
    _assert_request_receiver(conv, me_id, cid, "accept")
    now = _now()
    await mongo.dm_conversations.update_one(
        {"_id": conv["_id"]},
        {"$set": {"status": "accepted", "accepted_at": now, "updated_at": now}},
    )
    conv["status"] = "accepted"
    conv["accepted_at"] = now
    requester_id = conv.get("requester_id")
    if requester_id:
        # 요청자 UI 의 대화 상태 갱신용 (수락 통지)
        await publish_to_user(
            requester_id, {"type": "accepted", "conversation_id": str(conv["_id"])}
        )
    logger.info(
        "[dm] request accepted conv=%s me=%s requester=%s",
        _short(conv["_id"]), _short(me_id), _short(requester_id),
    )
    return await _serialize_conversation(conn, conv, me_id)


async def decline_request(mongo, cid, me_id) -> dict:
    """메시지 요청 거절 — 수신자만. 대화+메시지 hard delete, 발신자 미통지.

    인스타식 무통지 삭제. 기접수 신고는 reports.py 가 접수 시점에 evidence
    스냅샷(PG jsonb)을 저장하므로 삭제와 증거 충돌 없음.
    """
    me_id = str(me_id)
    conv = await _get_conv(mongo, cid)
    _assert_request_receiver(conv, me_id, cid, "decline")
    cid_str = str(conv["_id"])
    msg_result = await mongo.dm_messages.delete_many({"conversation_id": cid_str})
    await mongo.dm_conversations.delete_one({"_id": conv["_id"]})
    # WS 이벤트 미발행 — 발신자에게 거절 사실 비노출(인스타 방식)
    logger.info(
        "[dm] request declined conv=%s me=%s deleted_msgs=%d",
        _short(cid_str), _short(me_id), msg_result.deleted_count,
    )
    return {"declined": True, "deleted_messages": msg_result.deleted_count}


# ---------------------------------------------------------------------------
# 관리자 브로드캐스트 (대상별 전체발송) — 백그라운드 fan-out
# ---------------------------------------------------------------------------
# audience → 대상 role 튜플. admin 은 어떤 audience 에도 포함되지 않아 자연 제외.
BROADCAST_AUDIENCES = {
    "all": ("user", "customer"),
    "users": ("user",),
    "customers": ("customer",),
}


def _broadcast_roles(audience: str):
    """audience → 대상 role 튜플. 미허용 audience 는 ValueError(라우트 400)."""
    roles = BROADCAST_AUDIENCES.get(audience)
    if roles is None:
        raise ValueError(f"invalid audience: {audience}")
    return roles


async def count_broadcast_targets(conn, me_id, audience: str) -> int:
    """발송 대상 수 선계산 — 라우트 즉시 응답(queued)용 빠른 COUNT."""
    roles = _broadcast_roles(audience)
    try:
        me_uuid = uuid.UUID(str(me_id))
    except (ValueError, TypeError):
        return 0
    row = await conn.fetchrow(
        """
        SELECT COUNT(*) AS n
        FROM users
        WHERE role = ANY($1)
          AND NOT is_banned
          AND account_status = 'active'
          AND id <> $2
        """,
        list(roles), me_uuid,
    )
    return int(row["n"]) if row else 0


async def _deliver_official_message(
    conn, mongo, me_id, target_id, text, log_prefix="[dm-broadcast]", notice_id=None
):
    """공식 발신 1건 전달 — broadcast_message per-target 루프 본문의 순수 추출(v177).

    get_or_create_conversation(assert_can_dm 풀 게이트 — 우회 없음) → pending 인
    경우만 accepted 승격(기존 accepted 대화 status 훼손 방지) → send_message.
    실패 시 예외 전파 — sent/failed 집계(try/except)는 호출측 책임.

    v194 `notice_id`: 마지막 send_message 로만 pass-through(pending 승격 블록
    무수정). 지정발송(send_to_users)은 전달하지 않는다 — 공지 이력은 전체발송 전용.
    """
    conv = await get_or_create_conversation(conn, mongo, me_id, target_id)
    conv_id = conv.get("conversation_id") or conv.get("_id")
    if not conv_id:
        raise RuntimeError("conversation id missing")
    # accepted 보장 — pending 인 경우만 승격(기존 accepted 대화 status 훼손 방지)
    if (conv.get("status") or "accepted") == "pending":
        now = _now()
        await mongo.dm_conversations.update_one(
            {"_id": ObjectId(str(conv_id)), "status": "pending"},
            {"$set": {"status": "accepted", "accepted_at": now, "updated_at": now}},
        )
        logger.info(
            "%s promote pending->accepted conv=%s target=%s",
            log_prefix, _short(conv_id), _short(target_id),
        )
    await send_message(conn, mongo, me_id, str(conv_id), text, notice_id=notice_id)


async def broadcast_message(conn, mongo, me_id, audience, text, notice_id=None) -> dict:
    """관리자 대상별 전체발송 — 대상 각각 1:1 대화 확보(accepted 보장) 후 전송.

    audience: all|users|customers (그 외 ValueError→라우트 400). text 는 strip 후
    빈값/과도길이면 ValueError. 대상은 role 필터로 admin 자연 제외 + 발신자 제외 +
    비밴/active 만. best-effort per target(try/except 로 1명 실패가 전체를 막지
    않게 sent/failed 집계). 반환 {audience, targets, sent, failed}.
    text 원문 미로그(길이만).

    v194 `notice_id`: 배포되는 모든 사본에 묶음 키로 심어 읽음 집계를 가능하게
    한다(pass-through only). 반환값은 불변 — 영속화는 호출측(admin_cs) 책임.
    """
    me_id = str(me_id)
    notice_tag = _short(notice_id) if notice_id else "-"
    roles = _broadcast_roles(audience)  # ValueError → 라우트 400
    text = (text or "").strip()
    if not text or len(text) > MAX_TEXT_LEN:
        raise ValueError("invalid broadcast text")
    try:
        me_uuid = uuid.UUID(me_id)
    except (ValueError, TypeError) as e:
        raise ValueError("invalid sender") from e

    rows = await conn.fetch(
        """
        SELECT id
        FROM users
        WHERE role = ANY($1)
          AND NOT is_banned
          AND account_status = 'active'
          AND id <> $2
        """,
        list(roles), me_uuid,
    )
    targets = [str(r["id"]) for r in rows]
    logger.info(
        "[dm-broadcast] start admin=%s audience=%s targets=%d notice=%s",
        _short(me_id), audience, len(targets), notice_tag,
    )

    sent, failed = 0, 0
    for target_id in targets:
        try:
            await _deliver_official_message(
                conn, mongo, me_id, target_id, text, notice_id=notice_id
            )
            sent += 1
        except Exception:
            failed += 1
            logger.exception(
                "[dm-broadcast] target failed admin=%s target=%s notice=%s",
                _short(me_id), _short(target_id), notice_tag,
            )

    logger.info(
        "[dm-broadcast] done admin=%s audience=%s sent=%d failed=%d notice=%s",
        _short(me_id), audience, sent, failed, notice_tag,
    )
    return {"audience": audience, "targets": len(targets), "sent": sent, "failed": failed}


# ---------------------------------------------------------------------------
# CS 지정발송 (v177) — 명시 user_ids 대상 공식 메시지 발송 (동기)
# ---------------------------------------------------------------------------
async def send_to_users(conn, mongo, me_id, user_ids, text) -> dict:
    """CS 지정발송 — 브로드캐스트와 동일 전달 경로(_deliver_official_message:
    assert_can_dm 풀 게이트 우회 없음 + pending 조건부 승격)를 명시 user_ids 로 실행.

    per-target 실패(게이트 거부·미성년 비팔로우·차단 등 포함)는 집계만 —
    1명 실패가 전체를 막지 않음. 검증(dedupe/상한/텍스트)은 라우트 책임.
    반환 {requested, sent, failed, failed_ids}. text 원문 미로그(길이만).
    """
    me_id = str(me_id)
    ids = [str(u) for u in (user_ids or [])]
    logger.info(
        "[dm-send] start sender=%s targets=%d text_len=%d",
        _short(me_id), len(ids), len(text or ""),
    )
    sent, failed = 0, 0
    failed_ids: List[str] = []
    for target_id in ids:
        try:
            await _deliver_official_message(
                conn, mongo, me_id, target_id, text, log_prefix="[dm-send]"
            )
            sent += 1
        except Exception:
            failed += 1
            failed_ids.append(target_id)
            logger.exception(
                "[dm-send] target failed sender=%s target=%s",
                _short(me_id), _short(target_id),
            )

    logger.info(
        "[dm-send] done sender=%s sent=%d failed=%d",
        _short(me_id), sent, failed,
    )
    return {"requested": len(ids), "sent": sent, "failed": failed, "failed_ids": failed_ids}


# ---------------------------------------------------------------------------
# 사용자 검색 (v155 — 새 메시지 대상 전체 닉네임 검색)
# ---------------------------------------------------------------------------
def _escape_like(q: str) -> str:
    """ILIKE 패턴 메타문자 이스케이프 (Postgres 기본 escape = backslash)."""
    return q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


async def search_users(conn, mongo, me_id, q, limit: int = 20) -> List[dict]:
    """DM 대상 전체 사용자 닉네임 부분일치 검색 + 배틀태그 정확 매칭 (v156).

    게이트: 인증 유저 + is_verified(게이트① 준용 — 미인증 유저의 전체 닉네임
    열람 방지). active/비밴만, 자기 자신 제외, dm_blocks 양방향 관계 일괄
    후필터. 검색어 원문 미로그(name 모드는 길이만 — tag 모드 코드값은
    비밀 아님이라 로그 허용).

    v156 태그 파싱: q 에 '#' 포함 시 마지막 '#' 기준 분리 → 뒷부분을
    normalize_code(trim+upper) 후 REFERRAL_CODE_RE 풀매치면 태그 정확 매칭
    모드(`referral_code = tag`, 닉네임부 무시 — 태그 전역 유일이라 최대 1명).
    무효 태그면 전체 문자열 그대로 기존 ILIKE 닉네임 검색 폴백
    ('#' 은 LIKE 메타문자 아님 — 닉네임에 '#' 포함 유저 검색 유지).
    """
    me_id = str(me_id)
    q = (q or "").strip()

    # v156: 배틀태그 파싱 — 마지막 '#' 기준 분리 후 형식 검증
    tag = ""
    if "#" in q:
        _, _, tail = q.rpartition("#")
        cand = normalize_code(tail)
        if REFERRAL_CODE_RE.match(cand):
            tag = cand
    mode = "tag" if tag else "name"
    logger.info(
        "[dm] user_search me=%s qlen=%d mode=%s%s",
        _short(me_id), len(q), mode, f" code={tag}" if tag else "",
    )
    if not q:
        return []

    # 게이트① 준용 — is_verified fresh 확인
    me_row = await _fetch_gate_row(conn, me_id)
    if not me_row or not me_row["is_verified"]:
        _deny("verified", me_id, None, 403, "본인인증 후 이용 가능합니다.")

    try:
        me_uuid = uuid.UUID(me_id)
    except (ValueError, TypeError):
        _deny("verified", me_id, None, 403, "본인인증 후 이용 가능합니다.")

    # 후필터(차단)로 줄어들 수 있어 limit 의 2배 조회 후 절단
    if tag:
        # 태그 정확 매칭 모드 — 게이트/자기제외 조건은 name 모드와 동일
        rows = await conn.fetch(
            """
            SELECT id, nickname, profile_image, referral_code
            FROM users
            WHERE referral_code = $1
              AND account_status = 'active'
              AND NOT is_banned
              AND id != $2
            LIMIT $3
            """,
            tag, me_uuid, limit * 2,
        )
    else:
        pattern = f"%{_escape_like(q)}%"
        rows = await conn.fetch(
            """
            SELECT id, nickname, profile_image, referral_code
            FROM users
            WHERE nickname ILIKE $1
              AND account_status = 'active'
              AND NOT is_banned
              AND id != $2
            ORDER BY nickname
            LIMIT $3
            """,
            pattern, me_uuid, limit * 2,
        )

    # dm_blocks 양방향 관계 일괄 후필터 (1회 조회 → set 제외)
    blocked = set()
    cursor = mongo.dm_blocks.find(
        {"$or": [{"blocker_id": me_id}, {"blocked_id": me_id}]},
        {"blocker_id": 1, "blocked_id": 1},
    )
    async for b in cursor:
        blocked.add(b.get("blocker_id"))
        blocked.add(b.get("blocked_id"))
    blocked.discard(me_id)

    out = []
    for r in rows:
        uid = str(r["id"])
        if uid in blocked:
            continue
        out.append(
            {
                "id": uid,
                "nickname": r["nickname"],
                "profile_image": r["profile_image"],
                "code": r["referral_code"],
            }
        )
        if len(out) >= limit:
            break
    logger.info(
        "[dm] user_search done me=%s qlen=%d mode=%s results=%d",
        _short(me_id), len(q), mode, len(out),
    )
    return out


# ---------------------------------------------------------------------------
# 차단
# ---------------------------------------------------------------------------
async def block_user(mongo, me_id, target_id) -> dict:
    me_id, target_id = str(me_id), str(target_id)
    if me_id == target_id:
        raise HTTPException(status_code=400, detail="자기 자신을 차단할 수 없습니다.")
    await ensure_dm_indexes()
    try:
        await mongo.dm_blocks.update_one(
            {"blocker_id": me_id, "blocked_id": target_id},
            {
                "$setOnInsert": {
                    "blocker_id": me_id,
                    "blocked_id": target_id,
                    "created_at": _now(),
                }
            },
            upsert=True,
        )
    except DuplicateKeyError:
        pass
    logger.info("[dm] block me=%s target=%s", _short(me_id), _short(target_id))
    return {"blocked": True}


async def unblock_user(mongo, me_id, target_id) -> dict:
    me_id, target_id = str(me_id), str(target_id)
    await mongo.dm_blocks.delete_one({"blocker_id": me_id, "blocked_id": target_id})
    logger.info("[dm] unblock me=%s target=%s", _short(me_id), _short(target_id))
    return {"blocked": False}

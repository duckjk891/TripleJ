"""v3.251 — 아티스트 인지도(RP)·레벨 중앙 모듈 (기획안 v2.0, 2026-09-28 대표 확정).

레벨 = 5티어 × 세부 5→1 (총 25스텝, 임계 v2.1): 연습생(trainee) → 신인(newcomer) → 루키(rookie)
→ 라이징(rising) → 아이돌(idol). 각 티어 안에서 5가 시작, 1이 정점 — "연습생 5" → "아이돌 1".

RP 이벤트(Phase 1, 훅은 각 라우트에 한 줄):
  발매 +100 · 실재생(타인) +2 · 하트 +20(취소 -20, floor 0) · 유효 다운로드 +30(본인 제외)
  · 공유(=공연) +10(유저·곡·KST일 1회). 가상 팬덤은 Phase 1 서버 미이관(클라 연출 유지).

저장: characters.recognition = {rp: float, tier: str, sub: int, label: str, updated_at}.
집계: 이벤트 증분($inc) + 레벨 즉시 재계산. RP 음수 금지(하트 취소 floor 0), 강등 허용.
모든 award 는 best-effort — 본 응답(발매/재생/하트/다운로드)에 절대 영향 없음(NEVER raises).

v3.253 크루 플리 혜택(대표 확정) — 파일 하단 "크루 RP" 섹션:
  clubs.recognition = {rp: float, level: 1..5, label, updated_at} (아티스트 RP 와 완전 분리 —
  위 아티스트용 함수·임계는 바이트 불변). 이벤트 = 비멤버 청취자의 크루 플리 재생 +2
  (유저·크루·KST일 상한 30) · 재생 시작(담기) +10(유저·플리·KST일 1회). 로그 [CrewRecog] id 8자.
"""

import logging
from datetime import datetime, timedelta, timezone

from pymongo.errors import DuplicateKeyError

logger = logging.getLogger(__name__)

KST = timezone(timedelta(hours=9))

# ── RP 단가 (기획안 §2 — 하향은 박탈감이라 상향만 가능, 보수적 시작) ────────────
RP_RELEASE = 100    # 곡 발매 (character_id 귀속 곡)
RP_PLAY = 2         # 실재생 1회 — 타인만(본인 재생 미지급, 차트 v3.230 기준 재사용)
RP_LIKE = 20        # 하트 (취소 시 -20, floor 0)
RP_DOWNLOAD = 30    # 유효 다운로드 — 본인 제외(다운로드 차트 관행)
RP_SHARE = 10       # 공유 = 공연 (유저·곡·KST일 1회)

# ── 레벨 테이블 (기획안 §3 v2.0 — 대표 확정) ──────────────────────────────────
TIER_ORDER = ("trainee", "newcomer", "rookie", "rising", "idol")
TIER_LABELS = {
    "trainee": "연습생",
    "newcomer": "신인",
    "rookie": "루키",
    "rising": "라이징",
    "idol": "아이돌",
}
# 티어별 세부 5→1 진입 RP (오름차순) — "연습생 5"=0 … "아이돌 1"=100,000
# v2.1 (2026-09-28 대표 수정 — "간격을 높여야"): 신인 이상 임계 상향. 첫 발매(+100)=신인 5 는 유지.
THRESHOLDS = {
    "trainee": (0, 20, 40, 60, 80),
    "newcomer": (100, 300, 600, 1000, 1600),
    "rookie": (2400, 3500, 5000, 7000, 9500),
    "rising": (12500, 16500, 21500, 28000, 36000),
    "idol": (45000, 56000, 70000, 85000, 100000),
}

# STEPS: (min_rp, tier, sub, step 1..25) 오름차순 — resolve 의 단일 원천
STEPS = []
_step = 0
for _tier in TIER_ORDER:
    for _i, _min_rp in enumerate(THRESHOLDS[_tier]):
        _step += 1
        STEPS.append((float(_min_rp), _tier, 5 - _i, _step))
del _step, _tier, _i, _min_rp

TRACK_CID_CACHE_TTL = 3600  # Redis recog:tcid:{track_id} — _track_owner(charts) 관행 동일


def make_label(tier: str, sub: int) -> str:
    """'연습생 5' · '루키 3' · '아이돌 1' 표기 (기획안 §3)."""
    return "{} {}".format(TIER_LABELS.get(tier, tier), sub)


def resolve(rp) -> tuple:
    """RP → (tier, sub, label, step 1..25). 음수·None 은 0 취급."""
    try:
        val = max(0.0, float(rp or 0))
    except (TypeError, ValueError):
        val = 0.0
    cur = STEPS[0]
    for entry in STEPS:
        if val >= entry[0]:
            cur = entry
        else:
            break
    _min_rp, tier, sub, step = cur
    return tier, sub, make_label(tier, sub), step


def _payload(rp: float, updated_at=None) -> dict:
    """recognition 응답 오브젝트 — /character/list·상세·share-performed 공용 확정 shape."""
    rp = max(0.0, float(rp or 0))
    tier, sub, label, step = resolve(rp)
    if isinstance(updated_at, datetime):
        updated_at = updated_at.isoformat()
    return {
        "rp": round(rp, 1),
        "tier": tier,
        "sub": sub,
        "label": label,
        "tier_label": TIER_LABELS[tier],
        "step": step,
        "updated_at": updated_at,
    }


def serialize_recognition(stored) -> dict:
    """characters.recognition(없으면 None) → 응답 오브젝트.

    레벨은 항상 rp 에서 재계산(저장 tier/sub 가 낡아도 자가 치유). 부재 시 연습생 5 기본.
    """
    if not isinstance(stored, dict):
        return _payload(0.0, None)
    return _payload(stored.get("rp") or 0, stored.get("updated_at"))


async def award_rp(mongo, character_id, delta, reason: str, actor: str = None, ref: str = None):
    """RP 증분($inc) + 레벨 즉시 재계산. best-effort — NEVER raises.

    - character_id 부재/캐릭터 미존재/delta 0 → None (미지급).
    - RP 음수 금지: 하트 취소로 0 밑돌면 0 으로 클램프(floor). 강등은 허용(단순화).
    - 반환: 갱신된 recognition 응답 오브젝트(dict) 또는 None.
    """
    try:
        cid = str(character_id or "").strip()
        if not cid or not delta:
            return None
        res = await mongo.characters.update_one(
            {"character_id": cid},
            {"$inc": {"recognition.rp": float(delta)}},
        )
        if not getattr(res, "matched_count", 0):
            logger.info("[Recog] award skip cid=%s reason=%s (character not found)", cid[:8], reason)
            return None
        doc = await mongo.characters.find_one({"character_id": cid}, {"recognition": 1})
        rp = float(((doc or {}).get("recognition") or {}).get("rp") or 0)
        clamped = rp < 0
        if clamped:
            rp = 0.0
        tier, sub, label, _stp = resolve(rp)
        now = datetime.now(timezone.utc)
        set_fields = {
            "recognition.tier": tier,
            "recognition.sub": sub,
            "recognition.label": label,
            "recognition.updated_at": now,
        }
        if clamped:
            set_fields["recognition.rp"] = 0.0
        await mongo.characters.update_one({"character_id": cid}, {"$set": set_fields})
        logger.info(
            "[Recog] award cid=%s delta=%+g reason=%s actor=%s ref=%s rp=%g label=%s%s",
            cid[:8], float(delta), reason, str(actor or "-")[:8], str(ref or "-")[:8],
            rp, label, " floor0" if clamped else "",
        )
        return _payload(rp, now)
    except Exception as exc:  # noqa: BLE001 — 본 응답(발매/재생/하트/다운로드) 절대 비영향
        logger.warning(
            "[Recog] award failed cid=%s reason=%s: %s",
            str(character_id or "?")[:8], reason, exc,
        )
        return None


async def get_recognition(mongo, character_id):
    """캐릭터 현재 recognition 응답 오브젝트 — 캐릭터 미존재 시 None. NEVER raises."""
    try:
        cid = str(character_id or "").strip()
        if not cid:
            return None
        doc = await mongo.characters.find_one({"character_id": cid}, {"recognition": 1})
        if doc is None:
            return None
        return serialize_recognition(doc.get("recognition"))
    except Exception as exc:  # noqa: BLE001
        logger.warning("[Recog] get failed cid=%s: %s", str(character_id or "?")[:8], exc)
        return None


async def get_track_character_id(mongo, redis, track_id: str):
    """곡 → 귀속 아티스트 cid. Redis 1h 캐시(charts._track_owner 관행 — 미귀속 곡은 "").

    조회 실패는 None(미지급 fail-closed — 재생 응답 비영향). NEVER raises.
    """
    ck = "recog:tcid:{}".format(track_id)
    if redis is not None:
        try:
            cached = await redis.get(ck)
            if cached is not None:
                return cached or None
        except Exception as exc:  # noqa: BLE001
            logger.warning("[Recog] tcid cache read failed track=%s: %s", str(track_id)[:8], exc)
    try:
        from bson import ObjectId

        doc = await mongo.tracks.find_one({"_id": ObjectId(track_id)}, {"character_id": 1})
    except Exception as exc:  # noqa: BLE001
        logger.warning("[Recog] tcid lookup failed track=%s: %s", str(track_id)[:8], exc)
        return None
    if doc is None:
        return None
    cid = str(doc.get("character_id") or "").strip()
    if redis is not None:
        try:
            await redis.setex(ck, TRACK_CID_CACHE_TTL, cid)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[Recog] tcid cache write failed track=%s: %s", str(track_id)[:8], exc)
    return cid or None


def _kst_day() -> str:
    """KST 오늘 '%Y%m%d' (points_service._kst_day 동일 규약)."""
    return datetime.now(KST).strftime("%Y%m%d")


_share_indexes_ready = False


async def ensure_share_indexes(mongo) -> None:
    """recognition_events 유니크 인덱스 lazy 1회 생성 (points_service.ensure_indexes 관행)."""
    global _share_indexes_ready
    if _share_indexes_ready:
        return
    await mongo.recognition_events.create_index(
        [("user_id", 1), ("action", 1), ("track_id", 1), ("day", 1)],
        unique=True,
    )
    _share_indexes_ready = True


async def claim_share_once(mongo, user_id: str, track_id: str) -> bool:
    """공유(=공연) 일 1회 클레임 — 유저·곡·KST일 유니크(point_events 패턴).

    True = 오늘 첫 공유(지급 진행) / False = 이미 지급됨(또는 실패 — 미지급이 안전).
    """
    try:
        await ensure_share_indexes(mongo)
        day = _kst_day()
        key = {"user_id": user_id, "action": "share", "track_id": track_id, "day": day}
        existing = await mongo.recognition_events.find_one(key)
        if existing is not None:
            return False
        try:
            await mongo.recognition_events.insert_one({
                **key,
                "amount": RP_SHARE,
                "created_at": datetime.now(timezone.utc),
            })
        except DuplicateKeyError:
            return False
        return True
    except Exception as exc:  # noqa: BLE001 — 실패 = 미지급(안전측), 공유 응답은 rp_granted 0
        logger.warning(
            "[Recog] share claim failed user=%s track=%s: %s",
            str(user_id or "?")[:8], str(track_id or "?")[:8], exc,
        )
        return False


# ═════════════════════════════════════════════════════════════════════════════
# v3.253 크루 RP — 크루(클럽) 플레이리스트 혜택 (대표 확정, 2026-09-29)
#
# 저장: clubs.recognition = {rp: float, level: 1..5, label: str, updated_at}.
# 이벤트(적립은 모두 "비멤버 청취자" 한정 — 멤버 자기 재생·담기 미적립, 곡 소유자 여부 무관):
#   재생 +2  — charts.record-play body.source={type:'club_playlist'} 검증 전부 통과 시
#              (유저·크루·KST일 상한 +30 RP, Redis crewrp:{club}:{uid}:{yyyymmdd} INCRBY·EXPIRE 2일)
#   담기 +10 — POST /api/clubs/{id}/playlists/{plid}/play-start (유저·플리·KST일 1회 —
#              Mongo crew_rp_events 유니크 인덱스, recognition_events/point_events 관행)
# 위 아티스트 RP(characters) 경로와 완전 분리 — 기존 함수·임계 불변. 로그 [CrewRecog] id 8자.
# ═════════════════════════════════════════════════════════════════════════════

RP_CREW_PLAY = 2            # 비멤버 크루 플리 실재생(record-play 30초 dedup 통과분만)
RP_CREW_PLAYLIST = 10       # 비멤버 크루 플리 재생 시작(담기) — 유저·플리·KST일 1회
CREW_PLAY_DAILY_CAP = 30    # 재생 적립 상한 — 유저·크루·KST일 +30 RP(초과분 미적립)
CREW_CAP_TTL = 2 * 86400    # crewrp:{club}:{uid}:{yyyymmdd} EXPIRE 2일(자정 경계 여유)

# Lv1..Lv5 진입 RP(오름차순) — 대표 확정 임계(EQ 고정: 아티스트 THRESHOLDS 와 무관)
CREW_THRESHOLDS = (0, 100, 500, 2000, 8000)
CREW_LABELS = {
    1: "신생 크루",
    2: "떠오르는 크루",
    3: "인기 크루",
    4: "대세 크루",
    5: "전설 크루",
}


def crew_resolve(rp) -> tuple:
    """크루 RP → (level 1..5, label). 음수·None·비수치는 0 취급."""
    try:
        val = max(0.0, float(rp or 0))
    except (TypeError, ValueError):
        val = 0.0
    level = 1
    for i, min_rp in enumerate(CREW_THRESHOLDS, start=1):
        if val >= min_rp:
            level = i
        else:
            break
    return level, CREW_LABELS[level]


def crew_payload(rp, updated_at=None) -> dict:
    """크루 recognition 응답 오브젝트 — 목록·상세·mine·play-start 공용 확정 shape."""
    rp = max(0.0, float(rp or 0))
    level, label = crew_resolve(rp)
    if isinstance(updated_at, datetime):
        updated_at = updated_at.isoformat()
    return {"rp": round(rp, 1), "level": level, "label": label, "updated_at": updated_at}


def crew_serialize(stored) -> dict:
    """clubs.recognition(없으면 None) → 응답 오브젝트. 부재 = Lv1 '신생 크루' rp 0.

    레벨은 항상 rp 에서 재계산(저장 level/label 이 낡아도 자가 치유 — serialize_recognition 관행).
    """
    if not isinstance(stored, dict):
        return crew_payload(0.0, None)
    return crew_payload(stored.get("rp") or 0, stored.get("updated_at"))


async def crew_award(mongo, club_id, delta, reason: str, actor: str = None, ref: str = None):
    """크루 RP 증분($inc) + 레벨 즉시 재계산 — clubs.recognition. best-effort, NEVER raises.

    - club_id 비정상/크루 미존재/delta 0 → None (미지급).
    - RP 음수 금지(floor 0 — award_rp 관행 동일. 현 이벤트는 전부 양수라 방어용).
    - 반환: 갱신된 크루 recognition 응답 오브젝트(dict) 또는 None.
    """
    try:
        from bson import ObjectId

        cid = str(club_id or "").strip()
        if not cid or not delta or not ObjectId.is_valid(cid):
            return None
        res = await mongo.clubs.update_one(
            {"_id": ObjectId(cid)},
            {"$inc": {"recognition.rp": float(delta)}},
        )
        if not getattr(res, "matched_count", 0):
            logger.info("[CrewRecog] award skip club=%s reason=%s (club not found)", cid[:8], reason)
            return None
        doc = await mongo.clubs.find_one({"_id": ObjectId(cid)}, {"recognition": 1})
        rp = float(((doc or {}).get("recognition") or {}).get("rp") or 0)
        clamped = rp < 0
        if clamped:
            rp = 0.0
        level, label = crew_resolve(rp)
        now = datetime.now(timezone.utc)
        set_fields = {
            "recognition.level": level,
            "recognition.label": label,
            "recognition.updated_at": now,
        }
        if clamped:
            set_fields["recognition.rp"] = 0.0
        await mongo.clubs.update_one({"_id": ObjectId(cid)}, {"$set": set_fields})
        logger.info(
            "[CrewRecog] award club=%s delta=%+g reason=%s actor=%s ref=%s rp=%g level=%d%s",
            cid[:8], float(delta), reason, str(actor or "-")[:8], str(ref or "-")[:8],
            rp, level, " floor0" if clamped else "",
        )
        return crew_payload(rp, now)
    except Exception as exc:  # noqa: BLE001 — 본 응답(재생/재생 시작) 절대 비영향
        logger.warning(
            "[CrewRecog] award failed club=%s reason=%s: %s",
            str(club_id or "?")[:8], reason, exc,
        )
        return None


async def crew_play_cap_claim(redis, club_id, user_id, amount) -> bool:
    """재생 적립 상한 클레임 — 유저·크루·KST일 +30 RP. True = 적립 가능(이번 amount 포함 상한 이내).

    Redis INCRBY 후 총량이 CREW_PLAY_DAILY_CAP 초과면 미적립(카운터는 유지 — 이후 호출도 전부 초과).
    Redis 미가용·오류 = False(fail-closed — 검증 전부 통과 시에만 적립하는 설계 원칙).
    """
    if redis is None:
        return False
    try:
        key = "crewrp:{}:{}:{}".format(club_id, user_id, _kst_day())
        total = int(await redis.incrby(key, int(amount)) or 0)
        await redis.expire(key, CREW_CAP_TTL)
        if total > CREW_PLAY_DAILY_CAP:
            logger.info(
                "[CrewRecog] play cap club=%s user=%s total=%d (cap %d)",
                str(club_id)[:8], str(user_id)[:8], total, CREW_PLAY_DAILY_CAP,
            )
            return False
        return True
    except Exception as exc:  # noqa: BLE001 — 실패 = 미적립(안전측)
        logger.warning(
            "[CrewRecog] play cap failed club=%s user=%s: %s",
            str(club_id or "?")[:8], str(user_id or "?")[:8], exc,
        )
        return False


_crew_indexes_ready = False


async def ensure_crew_indexes(mongo) -> None:
    """crew_rp_events 유니크 인덱스 lazy 1회 생성 (ensure_share_indexes 관행)."""
    global _crew_indexes_ready
    if _crew_indexes_ready:
        return
    await mongo.crew_rp_events.create_index(
        [("user_id", 1), ("action", 1), ("playlist_id", 1), ("day", 1)],
        unique=True,
    )
    _crew_indexes_ready = True


async def crew_claim_playlist_once(mongo, user_id: str, playlist_id: str, club_id: str = None) -> bool:
    """담기(+10) 일 1회 클레임 — 유저·플리·KST일 유니크(claim_share_once 패턴).

    Redis SETNX 대신 Mongo 를 택한 이유(설계 결정): 재시작·페일오버에도 멱등 기록이 남고,
    KST일 경계가 TTL 오차 없이 정확하며, point_events/recognition_events 관행과 감사 추적이 일관된다.
    True = 오늘 첫 재생 시작(지급 진행) / False = 이미 지급됨(또는 실패 — 미지급이 안전).
    """
    try:
        await ensure_crew_indexes(mongo)
        day = _kst_day()
        key = {"user_id": user_id, "action": "club_playlist_save", "playlist_id": playlist_id, "day": day}
        existing = await mongo.crew_rp_events.find_one(key)
        if existing is not None:
            return False
        try:
            await mongo.crew_rp_events.insert_one({
                **key,
                "club_id": club_id,
                "amount": RP_CREW_PLAYLIST,
                "created_at": datetime.now(timezone.utc),
            })
        except DuplicateKeyError:
            return False
        return True
    except Exception as exc:  # noqa: BLE001 — 실패 = 미지급(안전측), play-start 응답은 granted 0
        logger.warning(
            "[CrewRecog] playlist claim failed user=%s plid=%s: %s",
            str(user_id or "?")[:8], str(playlist_id or "?")[:8], exc,
        )
        return False

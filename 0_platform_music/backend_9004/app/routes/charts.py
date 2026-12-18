"""
AIMU Chart System - Melon-style chart algorithm.

Scoring formula: streaming * 40% + download * 60%

Chart types:
  - TOP100: Daytime (08-24 KST) = (24h score * 50% + 1h score * 50%)
            Nighttime (01-07 KST) = 24h score * 100%
            where score = stream_unique * 0.4 + download_unique * 0.6
  - HOT100: 1h score (stream * 0.4 + download * 0.6), songs released within 30 days only
  - Daily:  Today's (stream_unique * 0.4 + download_unique * 0.6)
  - Weekly: This week's (stream_unique * 0.4 + download_unique * 0.6)
  - Monthly: This month's (stream_unique * 0.4 + download_unique * 0.6)

v3.230 S2 (대표 결정 D5):
  - 본인 곡 재생·다운로드는 모든 차트에서 제외(쓰기 시 셋 미가산 + 읽기 시 업로더 id 제거).
    play_count·download_count·재생 ⭐ 적립·play_logs/download_logs(is_owner 기록)는 현행 유지.
  - TOP100 의 "24h" = 롤링 24시간(최근 24개 시간 셋 ∪ 오늘 일간 셋). 시간 셋 TTL 26h.
  - 동점 정렬 = score → listeners_1h → listeners_24h → track_id. 점수 0·비공개·삭제 곡 제외.
  - 빈 차트 폴백: TOP100 = 주간 점수 → 총 재생수, 일/주/월간 = 총 재생수. 좋아요는 반영하지 않음.

v3.253 크루 플리 혜택:
  - record-play 가 선택 body 필드 source={type:'club_playlist', playlist_id, club_id} 를 받는다.
    검증 전부 통과(인증·플리 실존·club_id 일치·비멤버·30초 dedup 통과·일 상한 30) 시에만
    크루 RP +2 조용한 적립 — 응답 shape 불변({"ok": True}), 검증 실패·예외는 무시(재생 기록은 기존대로).
"""

import hashlib
import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from bson import ObjectId
from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from ..auth import get_current_user
from ..database.redis import get_redis
from ..database.mongodb import get_mongo
from ..services import age_rating

router = APIRouter(prefix="/api/charts")

logger = logging.getLogger(__name__)

KST = timezone(timedelta(hours=9))

CHART_CACHE_TTL = 300  # 5 minutes


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _serialize_track(doc: dict) -> dict:
    if doc is None:
        return None
    doc = dict(doc)  # shallow copy to avoid mutating the original
    doc["id"] = str(doc.pop("_id"))
    for key in ("created_at", "updated_at"):
        if key in doc and isinstance(doc[key], datetime):
            doc[key] = doc[key].isoformat()
    # Add aliases for frontend compatibility
    doc["artist_id"] = doc.get("uploader_id")
    # v236 — 곡에 기록된 아티스트명 우선, 없으면 기획사명(닉네임) 폴백 (tracks._serialize_track 동일)
    doc["agency_name"] = doc.get("uploader_nickname", "AI")
    doc["artist_name"] = doc.get("artist_name") or doc.get("uploader_nickname", "AI")
    doc["cover_image"] = doc.get("cover_image_url")
    # B-11 — 소속 앨범 (기본 null, tracks._attach_album_info 배치 첨부가 채움)
    doc.setdefault("album_id", None)
    doc.setdefault("album_title", None)
    return doc


def _now_kst() -> datetime:
    return datetime.now(KST)


def _time_keys(now: datetime) -> dict:
    """Return all Redis key time-component strings for a given KST datetime."""
    # ISO week: YYYY-W## (zero-padded)
    year, week, _ = now.isocalendar()
    return {
        "hourly": now.strftime("%Y%m%d%H"),
        "daily": now.strftime("%Y%m%d"),
        "weekly": f"{year}-W{week:02d}",
        "monthly": now.strftime("%Y%m"),
    }


async def _get_optional_user(
    request: Request,
    authorization: str = Header(None),
) -> Optional[dict]:
    """Like get_current_user but returns None instead of raising 401."""
    try:
        return await get_current_user(request, authorization)
    except Exception:
        return None


async def _fetch_tracks_by_ids(mongo, track_ids: list[str]) -> dict[str, dict]:
    """Batch fetch tracks from MongoDB and return a dict keyed by string id."""
    if not track_ids:
        return {}
    oids = []
    for tid in track_ids:
        if ObjectId.is_valid(tid):
            oids.append(ObjectId(tid))
    if not oids:
        return {}
    docs = await mongo.tracks.find({"_id": {"$in": oids}}).to_list(length=len(oids))
    return {str(d["_id"]): d for d in docs}


def _build_chart_response(
    ranked: list[tuple],
    docs_map: dict[str, dict],
    chart_type: str,
    update_time: str,
) -> list[dict]:
    """Build the final chart response list from ranked (track_id, score, stats) tuples."""
    # Filter first, then assign ranks (no gaps)
    filtered = []
    for item in ranked:
        tid, score = item[0], item[1]
        stats = item[2] if len(item) > 2 else {}
        doc = docs_map.get(tid)
        if not doc:
            continue
        if not doc.get("is_public", True):
            continue
        filtered.append((tid, score, doc, stats))

    result = []
    for rank, (tid, score, doc, stats) in enumerate(filtered, 1):
        t = _serialize_track(doc)
        t["rank"] = rank
        t["score"] = round(score, 2)
        t["change"] = 0  # placeholder for rank change tracking
        t["chart_type"] = chart_type
        t["chart_update_time"] = update_time
        t["listeners_24h"] = stats.get("listeners_24h", 0)
        t["listeners_1h"] = stats.get("listeners_1h", 0)
        t["downloads"] = stats.get("downloads", 0)
        if "listeners_total" in stats:
            t["listeners_total"] = int(stats.get("listeners_total") or 0)
        if "chart_plays" in stats:
            # v3.311 TOP100 — 차트 재생수(1인·1곡·하루 1회, 본인 포함, 로그인만). 앱 TOP100 행 숫자 = 순위 기준
            t["chart_plays"] = int(stats.get("chart_plays") or 0)
        result.append(t)
    return result


# ---------------------------------------------------------------------------
# 1. Record Play API
# ---------------------------------------------------------------------------

class RecordPlayRequest(BaseModel):
    track_id: str
    # v3.253 크루 플리 혜택 — 선택. {type:'club_playlist', playlist_id, club_id} 외 형태는 전부 무시
    # (Any: 구·비정상 클라이언트가 무엇을 보내도 record-play 는 422 없이 기존대로 동작해야 한다).
    source: Optional[Any] = None


# v3.229 P — 재생 기록 중복 방지. 같은 사용자(비로그인은 클라이언트 IP 해시)×같은 곡이
# PLAY_DEDUP_SEC 안에 다시 기록되면 play_count·ES·play_logs 를 올리지 않는다(앱 재마운트·
# 연타·큐 재시작 이중 호출 흡수). 30초 = 가장 짧은 곡 길이보다 짧게 잡아 "끝까지 듣고 다시
# 재생"은 항상 집계되게 한다. 리스너 셋(sadd)·포인트(award_point)는 원래 멱등이라 그대로 수행.
PLAY_DEDUP_SEC = 30
# v3.311 (대표 10-09, 멜론 기준·다운로드 비중 제외): 재생수 = 한 사람(비로그인은 IP 해시)×같은 곡×KST 하루 1회.
#   본인 곡도 하루 1회는 센다. 하루 첫 재생만 play_count·ES·play_logs 를 올린다(30초 창은 하루 창에 포함).
PLAY_DAY_DEDUP_TTL = 26 * 3600


def _play_client_key(request: Optional[Request]) -> Optional[str]:
    """비로그인 중복 방지 키 — nginx X-Forwarded-For/X-Real-IP 우선, 없으면 소켓 주소. IP 원문 대신 해시."""
    if request is None:
        return None
    try:
        ip = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
        ip = ip or (request.headers.get("x-real-ip") or "").strip()
        if not ip and request.client:
            ip = request.client.host or ""
    except Exception:
        ip = ""
    if not ip:
        return None
    return "ip:" + hashlib.sha256(ip.encode("utf-8")).hexdigest()[:16]


async def _play_dedup_hit(redis, who: Optional[str], track_id: str) -> bool:
    """True = 창 안 재호출(집계 생략). Redis 장애·식별 불가면 False(현행대로 집계 — fail-open)."""
    if not who or redis is None:
        return False
    try:
        day = _now_kst().strftime("%Y%m%d")
        fresh = await redis.set(f"playday:{who}:{track_id}:{day}", "1", ex=PLAY_DAY_DEDUP_TTL, nx=True)
        return not fresh
    except Exception as e:
        logger.warning("[PlayCount] dedup check failed track=%s: %s", track_id[:8], e)
        return False


# v3.230 S2 — 본인 곡 차트 제외·롤링 24시간.
HOURLY_SET_TTL = 26 * 3600      # 시간 셋 보존(롤링 24h + 여유 2h). 구 2h.
ROLLING_HOURS = 24
TRACK_OWNER_CACHE_TTL = 3600    # track:owner:{id} — 업로더는 바뀌지 않음


def _rolling_hour_keys(now: datetime, hours: int = ROLLING_HOURS) -> list[str]:
    """now(KST) 가 속한 시각부터 과거로 hours 개의 시간 키(YYYYMMDDHH). 현재 시각 포함."""
    base = now.replace(minute=0, second=0, microsecond=0)
    return [(base - timedelta(hours=i)).strftime("%Y%m%d%H") for i in range(hours)]


async def _track_owner(mongo, redis, track_id: str) -> tuple:
    """(found, owner_id) — found: True=곡 있음 / False=곡 없음 / None=조회 실패(fail-open).
    Redis `track:owner:{id}` 1h 캐시(업로더 없는 곡은 빈 문자열)."""
    ck = f"track:owner:{track_id}"
    if redis is not None:
        try:
            cached = await redis.get(ck)
            if cached is not None:
                return True, (cached or None)
        except Exception as e:
            logger.warning("[ChartOwnerExclude] owner cache read failed track=%s: %s", track_id[:8], e)
    try:
        doc = await mongo.tracks.find_one({"_id": ObjectId(track_id)}, {"uploader_id": 1})
    except Exception as e:
        logger.warning("[ChartOwnerExclude] owner lookup failed track=%s: %s — fail-open", track_id[:8], e)
        return None, None
    if doc is None:
        return False, None
    owner = str(doc.get("uploader_id") or "")
    if redis is not None:
        try:
            await redis.setex(ck, TRACK_OWNER_CACHE_TTL, owner)
        except Exception as e:
            logger.warning("[ChartOwnerExclude] owner cache write failed track=%s: %s", track_id[:8], e)
    return True, (owner or None)


# v3.253 크루 플리 혜택 — record-play body.source={type:'club_playlist', playlist_id, club_id}.
# 검증 체인(fail-closed — 전부 통과 시에만 크루 RP +2, 실패·불일치·예외는 조용히 미적립):
#   ① 인증 유저(호출측 보장) ② 플리 실존 + playlist.club_id == club_id (PG 1쿼리)
#   ③ 청취자 비멤버(club_members — 멤버 자기 재생 미적립) ④ 30초 dedup 통과분만(호출측 보장)
#   ⑤ 유저·크루·KST일 상한 +30 RP(Redis crewrp:{club}:{uid}:{yyyymmdd} INCRBY, EXPIRE 2일).
# 곡 소유자 여부는 무관(크루 RP 는 멤버십만 본다 — 아티스트 RP 경로와 독립). 재생 응답 절대 비영향.
async def _crew_source_award(mongo, redis, user_id: str, source) -> None:
    try:
        import uuid as _uuid

        from ..services.recognition import RP_CREW_PLAY, crew_award, crew_play_cap_claim

        if not isinstance(source, dict) or source.get("type") != "club_playlist":
            return
        playlist_id = str(source.get("playlist_id") or "").strip()
        club_id = str(source.get("club_id") or "").strip()
        if not playlist_id or not club_id:
            return
        try:
            pl_uuid = _uuid.UUID(playlist_id)
        except (TypeError, ValueError, AttributeError):
            return
        from ..database import postgres as _pgmod

        pool = getattr(_pgmod, "_pool", None)
        if pool is None:
            return
        async with pool.acquire() as conn:
            row = await conn.fetchrow("SELECT club_id FROM playlists WHERE id = $1", pl_uuid)
        if not row or not row["club_id"] or str(row["club_id"]) != club_id:
            logger.info("[CrewRecog] play source mismatch plid=%s club=%s", playlist_id[:8], club_id[:8])
            return
        member = await mongo.club_members.find_one({"club_id": club_id, "user_id": user_id})
        if member is not None:
            logger.info("[CrewRecog] play member_skip club=%s user=%s", club_id[:8], user_id[:8])
            return
        if not await crew_play_cap_claim(redis, club_id, user_id, RP_CREW_PLAY):
            return
        await crew_award(mongo, club_id, RP_CREW_PLAY, "club_playlist_play", actor=user_id, ref=playlist_id)
    except Exception as e:  # noqa: BLE001 — 재생 응답 절대 비영향
        logger.warning("[CrewRecog] play hook failed user=%s: %s", str(user_id or "?")[:8], e)


@router.post("/record-play")
async def record_play(
    body: RecordPlayRequest,
    request: Request,
    user: Optional[dict] = Depends(_get_optional_user),
):
    """Record a track play for chart calculation.

    Authenticated users get their play counted toward unique listener sets.
    Anonymous requests still increment the legacy play_count but do NOT
    contribute to chart scoring.
    """
    track_id = body.track_id
    if not ObjectId.is_valid(track_id):
        return JSONResponse(status_code=400, content={"error": "유효하지 않은 트랙 ID입니다."})

    mongo = get_mongo()
    redis = get_redis()

    _uid_raw = (user or {}).get("id") or (user or {}).get("user_id")
    _who = ("u:" + str(_uid_raw)) if _uid_raw else _play_client_key(request)
    deduped = await _play_dedup_hit(redis, _who, track_id)
    logger.info(
        "[PlayCount] record track=%s user=%s dedup=%s",
        track_id[:8], (str(_uid_raw)[:8] if _uid_raw else ("anon" if _who else "anon-noid")), deduped,
    )

    # v3.311: 본인 곡 재생도 하루 1회는 재생수에 센다(v3.309 본인 재생 제외 철회 — 대표 10-09).
    if not deduped:
        # Increment legacy play_count in MongoDB regardless of auth status
        await mongo.tracks.update_one(
            {"_id": ObjectId(track_id)},
            {"$inc": {"play_count": 1}},
        )

        # v169 — best-effort ES play_count mirror refresh (function_score popularity
        # boost). One extra Mongo read for the post-$inc value, then a partial
        # es.update. MUST NOT affect the play response on any failure.
        try:
            doc = await mongo.tracks.find_one({"_id": ObjectId(track_id)}, {"play_count": 1})
            if doc is not None:
                from ..services.search_service import es_update_play_count
                await es_update_play_count(track_id, int(doc.get("play_count") or 0))
        except Exception as _es_exc:
            logger.warning("[search.es.playcount] track=%s hook failed: %s", track_id, _es_exc)

    # Only count for charts if user is authenticated
    if user is None:
        # v3.312 (대표 10-09 "지금부터 비로그인으로 듣는 건 날짜별로 카운팅"): 비로그인 재생도 날짜별 기록을 남긴다
        # (IP 해시 × 곡 × KST 날짜 1건 — 하루 첫 재생만). 재생수 재계산·감사용. best-effort, 응답 불변.
        if not deduped and _who:
            try:
                await mongo.guest_play_logs.update_one(
                    {"anon_key": _who, "track_id": track_id, "day": _now_kst().strftime("%Y-%m-%d")},
                    {"$setOnInsert": {"played_at": datetime.now(timezone.utc)}},
                    upsert=True,
                )
            except Exception as e:
                logger.warning("[PlayCount] guest day log failed track=%s: %s", track_id[:8], str(e)[:120])
        return {"ok": True}

    user_id = str(user.get("id") or user.get("user_id"))
    if not user_id:
        return {"ok": True}

    now = _now_kst()
    keys = _time_keys(now)

    # v3.230 S2(D5) — 본인 곡 재생은 차트(리스너 셋) 미가산. play_count·play_logs·재생 ⭐ 적립은 현행 유지.
    # 소유자 조회 실패(Mongo/Redis 장애)는 fail-open(현행대로 가산) — 차트 계산이 읽기 시점에 소유자를
    # 한 번 더 빼므로 차트에는 결국 반영되지 않는다.
    owner_found, owner_id = await _track_owner(mongo, redis, track_id)
    is_owner = bool(owner_id) and owner_id == user_id
    if owner_found is False:
        logger.info("[ChartOwnerExclude] play track=%s user=%s track_missing skip_chart=True", track_id[:8], user_id[:8])
    elif is_owner:
        logger.info("[ChartOwnerExclude] play track=%s user=%s owner=True skip_chart=True", track_id[:8], user_id[:8])
    else:
        # Redis pipeline for atomicity and performance
        pipe = redis.pipeline()

        # --- Listener dedup sets ---
        # v3.230 S2 — hourly TTL 2h→26h: 롤링 24시간(최근 24개 시간 셋 합집합) 계산 원천.
        listener_keys_ttl = [
            (f"chart:listeners:hourly:{keys['hourly']}:{track_id}", HOURLY_SET_TTL),
            (f"chart:listeners:daily:{keys['daily']}:{track_id}", 2 * 86400),
            (f"chart:listeners:weekly:{keys['weekly']}:{track_id}", 8 * 86400),
            (f"chart:listeners:monthly:{keys['monthly']}:{track_id}", 32 * 86400),
        ]
        for key, ttl in listener_keys_ttl:
            pipe.sadd(key, user_id)
            pipe.expire(key, ttl)

        # --- Track index sets (so we know which tracks have plays) ---
        index_keys_ttl = [
            (f"chart:tracks:hourly:{keys['hourly']}", HOURLY_SET_TTL),
            (f"chart:tracks:daily:{keys['daily']}", 2 * 86400),
            (f"chart:tracks:weekly:{keys['weekly']}", 8 * 86400),
            (f"chart:tracks:monthly:{keys['monthly']}", 32 * 86400),
        ]
        for key, ttl in index_keys_ttl:
            pipe.sadd(key, track_id)
            pipe.expire(key, ttl)

        await pipe.execute()

    # Best-effort point award (idempotent / daily-deduped inside the service).
    # MUST NOT affect the play response or chart logic on failure.
    try:
        from ..services.points_service import award_point
        # StarEcon(v158) — 재생 +1 은 하루 5곡 상한 (곡별 멱등은 기존 유지)
        await award_point(user_id, "play", track_id, daily_cap=5)
    except Exception as _pt_exc:
        logger.warning("[points] play hook failed user=%s track=%s: %s", user_id, track_id, _pt_exc)

    # Save to MongoDB for persistence (fire-and-forget style)
    # v3.229 P — 창 안 재호출은 재생 이력(play_logs — 관리자 통계·차트 복구 원천)에도 남기지 않는다.
    # v3.230 S2 — is_owner 기록(차트 복구가 같은 기준으로 제외).
    if not deduped:
        await mongo.play_logs.insert_one({
            "user_id": user_id,
            "track_id": track_id,
            "played_at": now,
            "is_owner": is_owner,
        })

        # v3.251 인지도 — 타인 실재생 +2 RP (본인 재생 미지급 — v3.230 차트 기준 재사용,
        # dedup 통과분만 = play_logs 와 동일 게이트. best-effort, 재생 응답 불변)
        if not is_owner:
            try:
                from ..services.recognition import RP_PLAY, award_rp, get_track_character_id
                _cid = await get_track_character_id(mongo, redis, track_id)
                if _cid:
                    await award_rp(mongo, _cid, RP_PLAY, "play", actor=user_id, ref=track_id)
            except Exception as e:
                logger.warning("[Recog] play hook failed track=%s: %s", track_id[:8], e)

        # v3.253 크루 플리 혜택 — source 검증 전부 통과 시에만 크루 RP +2(조용한 적립 —
        # 응답 shape 불변, 검증 실패·예외 무시). 인증 + dedup 통과 분기 안(게이트 명세).
        if body.source is not None:
            await _crew_source_award(mongo, redis, user_id, body.source)

    return {"ok": True}


# ---------------------------------------------------------------------------
# Genre chart (declared before /{chart_type} to avoid route shadowing)
# ---------------------------------------------------------------------------

@router.get("/genre/{genre}")
async def genre_chart(genre: str, request: Request, limit: int = 50):
    mongo = get_mongo()
    _age_level = await age_rating.viewer_max_from_request(request)  # age1 — 어린이는 전체 등급만
    cursor = mongo.tracks.find(
        age_rating.with_filter({"is_public": True, "genre": genre}, _age_level)
    ).sort("play_count", -1).limit(limit)
    tracks = await cursor.to_list(length=limit)
    from .tracks import _attach_album_info
    serialized = [_serialize_track(t) for t in tracks]
    await _attach_album_info(mongo, serialized)  # B-11 — 배치 1쿼리
    return serialized


# ---------------------------------------------------------------------------
# Category chart (v77) — fixed 10-item whitelist
# (declared before /{chart_type} to avoid route shadowing)
# ---------------------------------------------------------------------------

@router.get("/categories")
async def list_categories():
    """Return the fixed 10-item category whitelist."""
    from ..constants.categories import CATEGORIES
    return {"categories": CATEGORIES}


@router.get("/category/{category}")
async def category_chart(category: str, request: Request, limit: int = 50):
    """Tracks whose ``categories`` array contains the given category.

    Mirrors the genre-chart pattern (array membership on the `categories`
    field). A category outside the fixed whitelist returns an empty list.
    """
    from ..constants.categories import CATEGORY_SET

    if category not in CATEGORY_SET:
        logger.info("[charts] category=%s count=%s (not in whitelist)", category, 0)
        return []

    mongo = get_mongo()
    _age_level = await age_rating.viewer_max_from_request(request)  # age1 — 어린이는 전체 등급만
    cursor = mongo.tracks.find(
        age_rating.with_filter({"is_public": True, "categories": category}, _age_level)
    ).sort("play_count", -1).limit(limit)
    tracks = await cursor.to_list(length=limit)
    logger.info("[charts] category=%s count=%s", category, len(tracks))
    from .tracks import _attach_album_info
    serialized = [_serialize_track(t) for t in tracks]
    await _attach_album_info(mongo, serialized)  # B-11 — 배치 1쿼리
    return serialized


# ---------------------------------------------------------------------------
# 2. Chart APIs
# ---------------------------------------------------------------------------

VALID_CHART_TYPES = {"top100", "hot100", "daily", "weekly", "monthly"}


@router.get("/{chart_type}")
async def get_chart(chart_type: str, request: Request, limit: int = 100):
    """Return a chart of the given type.

    Supported chart_type: top100, hot100, daily, weekly, monthly.
    """
    if chart_type not in VALID_CHART_TYPES:
        return JSONResponse(
            status_code=400,
            content={"error": f"chart_type은 {', '.join(sorted(VALID_CHART_TYPES))} 중 하나여야 합니다."},
        )

    # v201-r: limit 클램프 — 422 거부가 아닌 클램프인 이유: 기존 호출자 무영향 +
    # 앱팀 클라이언트가 임의 값을 보내도 안 깨짐. v201 이후 limit 가 캐시 키에
    # 들어가므로 무검증 상태면 ?limit=999999999 류로 Redis 키 무한 생성,
    # 음수 limit 는 음수 슬라이스 오동작. 클램프로 키 공간이 5종×100=최대 500개로 유한.
    limit = max(1, min(limit, 100))

    redis = get_redis()

    # --- Check cache ---
    # v201: limit 를 키에 포함 — 빠지면 먼저 온 요청의 limit 로 잘린 목록이
    # TTL(300s) 동안 다른 limit 요청에도 그대로 서빙된다 (limit=10 이 캐시를
    # 선점하면 limit=100 사용자가 10곡만 받음). 무효화 2곳(admin.py:868,
    # tracks.py:651)은 cache:chart:* 패턴 삭제라 새 형식도 잡는다.
    cache_key = f"cache:chart:{chart_type}:{limit}"
    # age1 — 연령 필터가 붙는 보는 사람(어린이 등)은 별도 캐시(공유 캐시는 필터 없는 목록 그대로).
    #   무효화는 기존 cache:chart:* 패턴 삭제가 그대로 잡는다.
    _age_level = await age_rating.viewer_max_from_request(request)
    _age_q = age_rating.mongo_filter(_age_level)
    if _age_q:
        cache_key = f"cache:chart:age{_age_level}:{chart_type}:{limit}"
    cached = await redis.get(cache_key)
    if cached:
        return json.loads(cached)

    now = _now_kst()
    keys = _time_keys(now)
    mongo = get_mongo()
    update_time = now.isoformat()

    async def _age_keep(ranked: list) -> list:
        """age1 — 자르기(limit) 전에 등급 초과 곡을 빼야 어린이 차트도 limit 곡을 채운다."""
        oids = [ObjectId(it[0]) for it in ranked if ObjectId.is_valid(it[0])]
        if not oids:
            return []
        ok = await mongo.tracks.find({"_id": {"$in": oids}, **_age_q}, {"_id": 1}).to_list(length=len(oids))
        keep = {str(d["_id"]) for d in ok}
        return [it for it in ranked if it[0] in keep]

    async def _finalize(ranked: list, basis: str) -> list[dict]:
        if _age_q:
            ranked = await _age_keep(ranked)
        ranked = ranked[:limit]
        docs_map = await _fetch_tracks_by_ids(mongo, [item[0] for item in ranked])
        out = _build_chart_response(ranked, docs_map, chart_type, update_time)
        for t in out:
            t["chart_basis"] = basis  # v3.230 — 가산 키: alltime(v3.286 top100)|hourly|daily|weekly|monthly|play_count
        return out

    # v3.230 S2(D5) — 빈 차트 폴백 = (top100) 주간 점수 → 총 재생수, (daily/weekly/monthly) 총 재생수.
    # "빈" = 소유자 제외·비공개 제외 후 결과 0곡. hot100 은 현행대로 폴백 없음.
    if chart_type == "top100":
        # v3.286 (대표 확정 10-06 "top100은 지금까지 누적된 전체 곡 반영"): 롤링 24h(=일간과 사실상 동일)
        # → 전체 기간 누적. 점수식(본인 제외 순 청취자×0.4 + 다운로더×0.6)은 v3.230 그대로, 기간만 전체.
        basis = "alltime"
        result = await _finalize(await _calc_top100_alltime(mongo, limit), basis)
    elif chart_type == "hot100":
        basis = "hourly"
        result = await _finalize(await _calc_hot100(redis, mongo, now, keys), basis)
    elif chart_type == "daily":
        # v3.431 (대표 11-19 "일간 차트가 TOP100이랑 똑같이 보여"): 오늘 0시부터 재생이 0건이면(새벽·한산한 날)
        # 빈 차트 폴백(총 재생수 = TOP100 과 사실상 같은 순서)으로 떨어졌다. → 일간 = 최근 24시간 재생수 순.
        # 24시간도 0건이면 어제 하루 → 최근 7일 순으로 대신 채우고, 그래도 없을 때만 아래 총 재생수 폴백.
        # 재생수 규칙(1계정·1곡·KST 하루 1회, 본인 포함, 비로그인 IP 하루 1회)은 그대로.
        basis = "daily"
        ranked = await _calc_period(redis, mongo, "daily", keys["daily"], start=now - timedelta(hours=24))
        if not ranked:
            y0 = now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=1)
            basis = "daily_prev"
            ranked = await _calc_period(redis, mongo, "daily", keys["daily"], start=y0, end=y0 + timedelta(days=1))
        if not ranked:
            basis = "weekly"
            ranked = await _calc_period(redis, mongo, "weekly", keys["weekly"])
        result = await _finalize(ranked, basis)
    else:
        basis = chart_type
        result = await _finalize(await _calc_period(redis, mongo, chart_type, keys[chart_type]), basis)

    if not result and chart_type != "hot100":
        logger.info("[ChartCalc] %s empty %s -> fallback play_count", chart_type, basis)
        basis = "play_count"
        result = await _finalize(await _fallback_play_count(limit), basis)

    logger.info("[ChartCalc] %s done basis=%s n=%d limit=%d", chart_type, basis, len(result), limit)

    # B-11 — album 소속 배치 첨부 (1쿼리). 캐시에 포함 — 최대 TTL(300s) 지연 허용.
    from .tracks import _attach_album_info
    await _attach_album_info(mongo, result)

    # Cache the result
    await redis.setex(cache_key, CHART_CACHE_TTL, json.dumps(result, default=str))

    return result


# ---------------------------------------------------------------------------
# Chart calculation helpers
# v3.230 S2 — ① 읽기 시점 소유자 제외(셋 멤버에서 곡 업로더 id 를 뺀다 — 배포 전 쌓인 본인 기록도
#   즉시 무효), ② 롤링 24시간(최근 24개 시간 셋 + 오늘 일간 셋 합집합 — 오늘 0시 이후는 항상 최근 24h
#   안이라 전환기에도 과대 집계 없음), ③ 점수 0 곡 제외, ④ 결정적 정렬
#   score → listeners_1h → listeners_24h → track_id, ⑤ 비공개·삭제 곡은 점수 계산 전에 제외해
#   limit 자리를 차지하지 않게. 반환은 자르지 않은 전체 순위(get_chart 가 limit 로 자름).
# ---------------------------------------------------------------------------

def _rank_key(item: tuple):
    tid, score, stats = item[0], item[1], item[2]
    return (-round(score, 6), -int(stats.get("listeners_1h", 0)), -int(stats.get("listeners_24h", 0)), tid)


async def _track_meta(mongo, track_ids) -> dict[str, dict]:
    """{tid: {"owner": uploader_id|"", "public": bool}} — 삭제된 곡은 빠진다."""
    oids = [ObjectId(t) for t in track_ids if ObjectId.is_valid(t)]
    if not oids:
        return {}
    docs = await mongo.tracks.find(
        {"_id": {"$in": oids}}, {"_id": 1, "uploader_id": 1, "is_public": 1}
    ).to_list(length=len(oids))
    return {
        str(d["_id"]): {"owner": str(d.get("uploader_id") or ""), "public": d.get("is_public", True) is not False}
        for d in docs
    }


def _eligible(meta: dict, tid: str) -> bool:
    m = meta.get(tid)
    return bool(m) and m["public"]


def _drop_owner(members, owner: str) -> set:
    s = set(members or ())
    if owner:
        s.discard(owner)
    return s


async def _calc_top100_alltime(mongo, limit: int = 100) -> list[tuple]:
    """v3.311 TOP100 누적 — 재생수 순(대표 10-09: 멜론 기준에서 다운로드 비중 제외).

    차트 재생수 = play_logs 의 (사용자, 곡, KST 날짜) 고유 조합 수 — 한 사람이 하루에 여러 번 들어도 1회,
    본인 곡도 하루 1회 포함. 로그인 사용자 재생만(비로그인은 기기 바꾸기로 부풀리기 쉬워 제외 — 멜론 유료 회원 기준).
    동점 → 들은 사람 수 → 총 재생수 → _id. 차트 재생수 0 곡은 총 재생수 순으로 뒤에 채움. 비공개·삭제 제외.
    """
    plays: dict = {}
    people: dict = {}
    try:
        pipeline = [
            {"$match": {"user_id": {"$nin": [None, ""]}, "played_at": {"$type": "date"}}},
            {"$group": {"_id": {
                "t": "$track_id", "u": "$user_id",
                "d": {"$dateToString": {"format": "%Y-%m-%d", "date": "$played_at", "timezone": "+09:00"}},
            }}},
            {"$group": {"_id": "$_id.t", "n": {"$sum": 1}, "users": {"$addToSet": "$_id.u"}}},
        ]
        async for r in mongo.play_logs.aggregate(pipeline, allowDiskUse=True):
            if r.get("_id"):
                tid = str(r["_id"])
                plays[tid] = int(r.get("n") or 0)
                people[tid] = len(r.get("users") or [])
    except Exception as e:
        logger.warning("[ChartCalc] top100 daily-unique aggregate failed: %s", str(e)[:160])

    # v3.312 (대표 10-09 "비로그인도 더해도 상관없는데 한 계정당 하루 1회만"): 순위 = 재생수(play_count).
    #   play_count 자체가 record-play 하루 창(계정·비로그인 IP 해시 × 곡 × KST 날짜 1회, 본인 포함)으로 쌓이므로
    #   화면 재생수 = 순위 기준. 로그인 재생의 하루 고유 수(plays)·들은 사람 수(people)는 동점 정렬에만.
    pc_docs = await mongo.tracks.find(
        {"is_public": True, "report_blinded": {"$ne": True}}, {"_id": 1, "play_count": 1}
    ).to_list(length=None)
    play_count = {str(d["_id"]): int(d.get("play_count") or 0) for d in pc_docs}

    scored: list[tuple] = []
    for tid, pc in play_count.items():
        if pc <= 0:
            continue
        scored.append((tid, float(pc), {"listeners_24h": 0, "listeners_1h": 0, "downloads": 0,
                                        "chart_plays": pc, "listeners_total": people.get(tid, 0),
                                        "login_plays": plays.get(tid, 0), "play_count": pc}))
    scored.sort(key=lambda it: (-it[2]["play_count"], -it[2]["listeners_total"], -it[2]["login_plays"], it[0]))
    filled = 0
    logger.info(
        "[ChartCalc] top100 alltime(play_count, day-dedup) tracks=%d login_tracks=%d",
        len(scored), len(plays),
    )
    return scored


async def _calc_top100(redis, mongo, now: datetime, keys: dict) -> list[tuple]:
    """TOP100: score = stream*0.4 + download*0.6 (순 이용자, 본인 제외).
    Daytime(08~24시·00시): 롤링24h_score*50% + 1h_score*50%, Nighttime(01~07시): 롤링24h_score*100%.
    """
    hour = now.hour
    is_night = 1 <= hour <= 7
    hours = _rolling_hour_keys(now)
    cur_h = keys["hourly"]
    day = keys["daily"]

    idx_keys = (
        [f"chart:tracks:hourly:{h}" for h in hours]
        + [f"chart:dl_tracks:hourly:{h}" for h in hours]
        + [f"chart:tracks:daily:{day}", f"chart:dl_tracks:daily:{day}"]
    )
    candidates = set(await redis.sunion(*idx_keys) or ())
    if not candidates:
        logger.info("[ChartCalc] top100 no candidates night=%s hours=%d", is_night, len(hours))
        return []

    meta = await _track_meta(mongo, candidates)
    track_list = sorted(t for t in candidates if _eligible(meta, t))
    skipped = len(candidates) - len(track_list)

    pipe = redis.pipeline()
    for tid in track_list:
        pipe.sunion(*([f"chart:listeners:hourly:{h}:{tid}" for h in hours] + [f"chart:listeners:daily:{day}:{tid}"]))
        pipe.sunion(*([f"chart:downloads:hourly:{h}:{tid}" for h in hours] + [f"chart:downloads:daily:{day}:{tid}"]))
        if not is_night:
            pipe.smembers(f"chart:listeners:hourly:{cur_h}:{tid}")
            pipe.smembers(f"chart:downloads:hourly:{cur_h}:{tid}")
    res = await pipe.execute() if track_list else []

    step = 2 if is_night else 4
    scored: list[tuple] = []
    owner_dropped = 0
    for i, tid in enumerate(track_list):
        owner = meta[tid]["owner"]
        raw_l24, raw_d24 = res[i * step], res[i * step + 1]
        l24 = _drop_owner(raw_l24, owner)
        d24 = _drop_owner(raw_d24, owner)
        if len(l24) != len(set(raw_l24 or ())) or len(d24) != len(set(raw_d24 or ())):
            owner_dropped += 1
        score_24 = len(l24) * 0.4 + len(d24) * 0.6
        if is_night:
            l1 = set()
            score = score_24
        else:
            l1 = _drop_owner(res[i * step + 2], owner)
            d1 = _drop_owner(res[i * step + 3], owner)
            score = score_24 * 0.5 + (len(l1) * 0.4 + len(d1) * 0.6) * 0.5
        if score <= 0:
            continue
        stats = {"listeners_24h": len(l24), "listeners_1h": len(l1), "downloads": len(d24)}
        scored.append((tid, score, stats))

    scored.sort(key=_rank_key)
    logger.info(
        "[ChartCalc] top100 night=%s candidates=%d skipped_private_or_missing=%d owner_dropped=%d scored=%d",
        is_night, len(candidates), skipped, owner_dropped, len(scored),
    )
    return scored


async def _calc_hot100(redis, mongo, now: datetime, keys: dict) -> list[tuple]:
    """HOT100: 1h score (stream*0.4 + download*0.6, 본인 제외), only tracks released within last 30 days."""
    hourly_index_key = f"chart:tracks:hourly:{keys['hourly']}"
    hourly_dl_index_key = f"chart:dl_tracks:hourly:{keys['hourly']}"
    stream_ids = await redis.smembers(hourly_index_key)
    dl_ids = await redis.smembers(hourly_dl_index_key)
    track_ids = set(stream_ids or ()) | set(dl_ids or ())

    if not track_ids:
        return []

    # Filter: only tracks created within last 30 days
    cutoff = now - timedelta(days=30)
    # Convert cutoff to naive UTC for MongoDB comparison (MongoDB stores naive datetimes)
    cutoff_utc = cutoff.astimezone(timezone.utc).replace(tzinfo=None)

    oids = [ObjectId(tid) for tid in track_ids if ObjectId.is_valid(tid)]
    if not oids:
        return []

    recent_docs = await mongo.tracks.find(
        {"_id": {"$in": oids}, "created_at": {"$gte": cutoff_utc}},
        {"_id": 1, "uploader_id": 1, "is_public": 1},
    ).to_list(length=len(oids))
    meta = {
        str(d["_id"]): {"owner": str(d.get("uploader_id") or ""), "public": d.get("is_public", True) is not False}
        for d in recent_docs
    }
    tid_list = sorted(t for t in meta if meta[t]["public"])
    if not tid_list:
        return []

    pipe = redis.pipeline()
    for tid in tid_list:
        pipe.smembers(f"chart:listeners:hourly:{keys['hourly']}:{tid}")
        pipe.smembers(f"chart:downloads:hourly:{keys['hourly']}:{tid}")
    res = await pipe.execute()

    scored = []
    for i, tid in enumerate(tid_list):
        owner = meta[tid]["owner"]
        hourly_stream = len(_drop_owner(res[i * 2], owner))
        hourly_dl = len(_drop_owner(res[i * 2 + 1], owner))
        score = hourly_stream * 0.4 + hourly_dl * 0.6
        if score > 0:
            stats = {"listeners_24h": 0, "listeners_1h": hourly_stream, "downloads": hourly_dl}
            scored.append((tid, score, stats))
    scored.sort(key=_rank_key)
    logger.info("[ChartCalc] hot100 candidates=%d scored=%d", len(track_ids), len(scored))
    return scored


def _period_start_kst(period: str, now: Optional[datetime] = None) -> datetime:
    """기간 시작(KST aware) — daily=오늘 0시.

    v3.378 (대표 10-19, 오리쟁이 신고 "주간차트 플레이수가 일간과 같아요"): weekly·monthly 를 달력 기간
    (이번 주 월요일·이번 달 1일 0시 — 월요일/1일엔 일간과 같아짐)에서 **최근 7일·최근 30일**(오늘 포함, 날짜
    경계 0시 기준)로. 날짜 경계인 이유: 재생수가 (계정·곡·KST 날짜) 단위이고 비로그인 기록도 day 단위라서.
    """
    now = now or _now_kst()
    day0 = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if period == "weekly":
        return day0 - timedelta(days=6)
    if period == "monthly":
        return day0 - timedelta(days=29)
    return day0


async def _calc_period(redis, mongo, period: str, period_key: str,
                       start: Optional[datetime] = None, end: Optional[datetime] = None) -> list[tuple]:
    """v3.313 (대표 10-09 "다른 차트들도 모두 이 방식으로"): 일간·주간·월간 = 기간 재생수 순.

    재생수 = 기간 안 (계정, 곡, KST 날짜) 고유 수(본인 포함) + 비로그인 날짜별 기록(guest_play_logs, IP 해시·곡·날짜).
    한 계정이 같은 곡을 하루에 여러 번 들어도 1회 — TOP100(play_count)과 같은 규칙, 다운로드 비중 없음.
    동점 → 들은 사람 수 → _id. 비공개·삭제 제외.
    """
    # v3.431: start/end 를 주면 그 구간 [start, end) — 일간 최근 24시간·어제 하루용. 안 주면 종전 기간.
    explicit = start is not None
    start = start or _period_start_kst(period)
    start_utc = start.astimezone(timezone.utc)
    end_utc = end.astimezone(timezone.utc) if end is not None else None
    start_day = start.strftime("%Y-%m-%d")
    played_range = {"$gte": start_utc}
    if end_utc is not None:
        played_range["$lt"] = end_utc
    plays: dict = {}
    people: dict = {}
    try:
        pipeline = [
            {"$match": {"played_at": played_range, "user_id": {"$nin": [None, ""]}}},
            {"$group": {"_id": {
                "t": "$track_id", "u": "$user_id",
                "d": {"$dateToString": {"format": "%Y-%m-%d", "date": "$played_at", "timezone": "+09:00"}},
            }}},
            {"$group": {"_id": "$_id.t", "n": {"$sum": 1}, "users": {"$addToSet": "$_id.u"}}},
        ]
        async for r in mongo.play_logs.aggregate(pipeline, allowDiskUse=True):
            if r.get("_id"):
                plays[str(r["_id"])] = int(r.get("n") or 0)
                people[str(r["_id"])] = len(r.get("users") or [])
        # 비로그인 기록은 (IP·곡·날짜) 1건이고 played_at = 그날 첫 재생 시각 → 구간 지정 시 played_at 으로 거른다.
        gmatch = {"played_at": played_range} if explicit else {"day": {"$gte": start_day}}
        gpipe = [
            {"$match": gmatch},
            {"$group": {"_id": "$track_id", "n": {"$sum": 1}}},
        ]
        async for r in mongo.guest_play_logs.aggregate(gpipe):
            if r.get("_id"):
                tid = str(r["_id"])
                plays[tid] = plays.get(tid, 0) + int(r.get("n") or 0)
    except Exception as e:
        logger.warning("[ChartCalc] %s aggregate failed: %s", period, str(e)[:160])
        return []
    if not plays:
        logger.info("[ChartCalc] %s no plays since=%s%s", period, start.isoformat() if explicit else start_day,
                    (" until=" + end.isoformat()) if end is not None else "")
        return []
    meta = await _track_meta(mongo, set(plays))
    scored = []
    for tid, n in plays.items():
        if n <= 0 or not _eligible(meta, tid):
            continue
        scored.append((tid, float(n), {"listeners_24h": people.get(tid, 0), "listeners_1h": 0, "downloads": 0,
                                       "chart_plays": n, "listeners_total": people.get(tid, 0)}))
    scored.sort(key=lambda it: (-it[2]["chart_plays"], -it[2]["listeners_total"], it[0]))
    logger.info("[ChartCalc] %s(plays, day-dedup) since=%s tracks=%d scored=%d", period, start_day, len(plays), len(scored))
    return scored


async def _fallback_play_count(limit: int) -> list[tuple]:
    """Fallback: use MongoDB play_count when no chart data is available (동점은 _id 순 — 결정적)."""
    mongo = get_mongo()
    cursor = mongo.tracks.find({"is_public": True}).sort([("play_count", -1), ("_id", 1)]).limit(limit)
    tracks = await cursor.to_list(length=limit)
    return [(str(t["_id"]), float(t.get("play_count", 0) or 0), {"listeners_24h": 0, "listeners_1h": 0, "downloads": 0}) for t in tracks]

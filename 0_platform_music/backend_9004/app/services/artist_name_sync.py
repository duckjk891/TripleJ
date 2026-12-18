"""v3.229 N1 — 아티스트 개명 → 그 아티스트(character_id) 곡 표기 일괄 갱신 (write-through).

사용자 결정(2026-09-25): 아티스트 이름을 바꾸면 그 아티스트의 곡 표기가 새 이름을 따라간다.
발매 시점에 이름을 복사해 두는 비정규화(v236) 필드들을 개명 시 한 번에 맞춘다.

갱신 대상 (전부 소유자 user_id + character_id 로 한정):
  tracks.artist_name                       ← 새 이름 (빈 이름이면 None → 직렬화가 기획사명 폴백)
  tracks.user_character_snapshot.name      ← 새 이름 (스냅샷이 object 인 곡만 — null 스냅샷 점 경로 $set 오류 방지)
  tracks.source_meta.artist_name           ← 새 이름 (source_meta 가 object 이고 키가 이미 있는 곡만)
  mv_jobs.user_character_snapshot.name     ← 새 이름 (스냅샷이 object 인 MV 만)
착장·외형·나이·성격·시트 등 나머지 스냅샷 필드는 발매 당시 이력으로 **보존**한다(불변).

부수 처리 (best-effort):
  - 영향 곡(+ 영향 MV 가 부착된 곡) 상세 캐시 `cache:track:{id}`·`cache:track:v4:{id}` 삭제
  - 영향 곡 중 공개 곡이 있으면 차트 캐시 `cache:chart:*`·`cache:top100:*` 삭제
  - 영향 곡 ES 재색인(`artist` 필드) — es_mode="background"(기본, 요청 지연 없음) | "inline" | "off"

멱등: 각 update_many 의 필터가 "이미 새 이름이 아닌 것" 이라 재실행하면 0건.
PATCH(character.py)와 소급 스크립트(scripts/backfill_artist_names_v3229.py)가 같이 쓴다.
실패해도 raise 하지 않는다 — 결과 dict 의 `errors` 에 단계명만 남기고 경고 로그.
로그에는 이름 원문을 쓰지 않는다(길이만).
"""
import asyncio
import logging
from typing import Optional

logger = logging.getLogger(__name__)

LOG_PREFIX = "[ArtistNameSync]"

_UNSET = object()
# 백그라운드 재색인 태스크 강한 참조(가비지 컬렉션으로 중간 취소되는 것 방지)
_BG_TASKS: set = set()


def _u8(v) -> str:
    return str(v or "")[:8]


def normalize_name(new_name) -> tuple:
    """(snapshot_name:str, artist_name:str|None) — 앞뒤 공백 제거, 빈 이름은 artist_name None."""
    name = str(new_name or "").strip()
    return name, (name or None)


def build_filters(user_id: str, character_id: str, name: str, artist_value: Optional[str]) -> dict:
    """각 갱신 단계의 필터(멱등 — 이미 맞는 문서는 제외). 소급 dry-run 도 같은 필터를 쓴다."""
    base = {"uploader_id": user_id, "character_id": character_id}
    return {
        "artist": {**base, "artist_name": {"$ne": artist_value}},
        "snap": {
            **base,
            "user_character_snapshot": {"$type": "object"},
            "user_character_snapshot.name": {"$ne": name},
        },
        "meta": {
            **base,
            "source_meta": {"$type": "object"},
            "source_meta.artist_name": {"$exists": True, "$ne": name},
        },
        "mv": {
            "user_id": user_id,
            "character_id": character_id,
            "user_character_snapshot": {"$type": "object"},
            "user_character_snapshot.name": {"$ne": name},
        },
    }


def _modified(res) -> int:
    try:
        return int(getattr(res, "modified_count", 0) or 0)
    except Exception:
        return 0


def _default_redis():
    try:
        from ..database.redis import get_redis

        return get_redis()
    except Exception:
        return None


def _default_es():
    try:
        from ..database.elasticsearch import get_es

        return get_es()
    except Exception:
        return None


async def _reindex_tracks(mongo, es, track_ids: list) -> tuple:
    """영향 곡을 ES `tracks` 인덱스에 재색인 — 게시 경로와 같은 `_track_to_doc` 사용. (ok, err)"""
    if es is None or not track_ids:
        if track_ids:
            logger.warning("%s es reindex skipped: ES client not initialized n=%d", LOG_PREFIX, len(track_ids))
        return 0, 0
    from .search_service import ES_TRACKS_INDEX, _track_to_doc

    ok = err = 0
    for tid in track_ids:
        try:
            doc = await mongo.tracks.find_one({"_id": tid})
            if not doc:
                continue
            await es.index(index=ES_TRACKS_INDEX, id=str(tid), document=_track_to_doc(doc))
            ok += 1
        except Exception as e:  # 한 곡 실패가 나머지를 막지 않음
            err += 1
            logger.warning("%s es reindex failed track=%s: %s", LOG_PREFIX, _u8(str(tid)), e)
    logger.info("%s es reindex done ok=%d err=%d", LOG_PREFIX, ok, err)
    return ok, err


def _spawn(coro) -> None:
    task = asyncio.get_running_loop().create_task(coro)
    _BG_TASKS.add(task)
    task.add_done_callback(_BG_TASKS.discard)


async def _invalidate_caches(redis, track_ids: list, any_public: bool) -> int:
    if redis is None:
        return 0
    n = 0
    for tid in track_ids:
        await redis.delete(f"cache:track:{tid}")
        await redis.delete(f"cache:track:v4:{tid}")
        n += 1
    if any_public:
        for pattern in ("cache:chart:*", "cache:top100:*"):
            keys = [k async for k in redis.scan_iter(match=pattern)]
            if keys:
                await redis.delete(*keys)
    return n


async def sync_artist_name(
    mongo,
    user_id: str,
    character_id: str,
    new_name,
    *,
    redis=_UNSET,
    es=_UNSET,
    es_mode: str = "background",
    source: str = "patch",
) -> dict:
    """아티스트(user_id, character_id)의 곡·MV 스냅샷 표기를 new_name 으로 맞춘다. 멱등·best-effort.

    Returns {tracks, snap, meta, mv, cache, es_queued, es_ok, es_err, public, errors:[단계명]}
    """
    out = {
        "tracks": 0, "snap": 0, "meta": 0, "mv": 0, "cache": 0,
        "es_queued": 0, "es_ok": 0, "es_err": 0, "public": 0, "errors": [],
    }
    uid = str(user_id or "").strip()
    cid = str(character_id or "").strip().lower()
    if not uid or not cid:
        out["errors"].append("bad_args")
        logger.warning("%s skip bad args user=%s cid=%s", LOG_PREFIX, _u8(uid), _u8(cid))
        return out
    name, artist_value = normalize_name(new_name)
    flt = build_filters(uid, cid, name, artist_value)

    # 1) 영향 문서 id 수집(갱신 전) — 캐시·재색인 대상
    affected: dict = {}
    mv_track_ids: set = set()
    try:
        or_clauses = []
        for key in ("artist", "snap", "meta"):
            sub = {k: v for k, v in flt[key].items() if k not in ("uploader_id", "character_id")}
            or_clauses.append(sub)
        cursor = mongo.tracks.find(
            {"uploader_id": uid, "character_id": cid, "$or": or_clauses},
            {"_id": 1, "is_public": 1},
        )
        async for d in cursor:
            affected[d["_id"]] = d.get("is_public", True) is not False
        mv_cursor = mongo.mv_jobs.find(flt["mv"], {"_id": 1, "attached_track_id": 1})
        async for m in mv_cursor:
            att = m.get("attached_track_id")
            if att:
                mv_track_ids.add(str(att))
    except Exception as e:
        out["errors"].append("scan")
        logger.warning("%s scan failed user=%s cid=%s: %s", LOG_PREFIX, _u8(uid), _u8(cid), e)

    # 2) 갱신 — 단계별 독립(한 단계 실패가 다음 단계를 막지 않음)
    steps = (
        ("tracks", "tracks", flt["artist"], {"$set": {"artist_name": artist_value}}),
        ("snap", "tracks", flt["snap"], {"$set": {"user_character_snapshot.name": name}}),
        ("meta", "tracks", flt["meta"], {"$set": {"source_meta.artist_name": name}}),
        ("mv", "mv_jobs", flt["mv"], {"$set": {"user_character_snapshot.name": name}}),
    )
    for label, coll, f, upd in steps:
        try:
            res = await getattr(mongo, coll).update_many(f, upd)
            out[label] = _modified(res)
        except Exception as e:
            out["errors"].append(label)
            logger.warning("%s update %s failed user=%s cid=%s: %s", LOG_PREFIX, label, _u8(uid), _u8(cid), e)

    out["public"] = sum(1 for v in affected.values() if v)

    # 3) 캐시 무효화 (곡 상세 + 공개 곡이면 차트)
    _aff_str = [str(t) for t in affected]
    cache_ids = _aff_str + sorted(t for t in mv_track_ids if t not in set(_aff_str))
    if cache_ids:
        try:
            r = _default_redis() if redis is _UNSET else redis
            out["cache"] = await _invalidate_caches(r, cache_ids, out["public"] > 0)
        except Exception as e:
            out["errors"].append("cache")
            logger.warning("%s cache invalidate failed user=%s cid=%s: %s", LOG_PREFIX, _u8(uid), _u8(cid), e)

    # 4) ES 재색인 (artist 필드) — 곡 문서가 바뀐 것만
    es_ids = list(affected.keys())
    if es_ids and es_mode != "off":
        try:
            client = _default_es() if es is _UNSET else es
            if es_mode == "inline":
                out["es_ok"], out["es_err"] = await _reindex_tracks(mongo, client, es_ids)
            else:
                _spawn(_reindex_tracks(mongo, client, es_ids))
            out["es_queued"] = len(es_ids)
        except Exception as e:
            out["errors"].append("es")
            logger.warning("%s es schedule failed user=%s cid=%s: %s", LOG_PREFIX, _u8(uid), _u8(cid), e)

    logger.info(
        "%s source=%s user=%s cid=%s name_len=%d tracks=%d snap=%d meta=%d mv=%d public=%d cache=%d "
        "es_queued=%d es_mode=%s errors=%s",
        LOG_PREFIX, source, _u8(uid), _u8(cid), len(name), out["tracks"], out["snap"], out["meta"],
        out["mv"], out["public"], out["cache"], out["es_queued"], es_mode, out["errors"] or "-",
    )
    return out

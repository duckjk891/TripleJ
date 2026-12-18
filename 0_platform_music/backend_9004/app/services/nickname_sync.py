"""v3.230 S1 — 닉네임(기획사명 표기) 변경 → 비정규화 사본 일괄 갱신 (write-through).

사용자 결정 D3(2026-09-25): 닉네임을 바꾸면 내 곡·피드·댓글 표기가 새 닉네임을 따라간다(소급).
지난 알림 문구(notifications.actor_nickname)는 이력으로 **유지**한다(갱신 안 함).

갱신 대상 (전부 소유자 id 로 한정, 필터가 "이미 새 닉네임이 아닌 것" → 멱등):
  tracks.uploader_nickname        (uploader_id)  — 곡 표기 agency_name / artist_name 폴백 / ES artist
  feeds.author_nickname           (author_id)
  feed_comments.author_nickname   (author_id)
  track_comments.author_nickname  (author_id)
  albums.owner_nickname           (owner_id)     — 앨범 artist_name 표기

부수 처리 (best-effort):
  - 영향 곡 상세 캐시 `cache:track:{id}`·`cache:track:v4:{id}` 삭제
  - 영향 곡 중 공개 곡이 있으면 `cache:chart:*`·`cache:top100:*` 삭제(5분 TTL 대기 없이 반영)
  - 영향 곡 ES 재색인(`artist` 필드에 uploader_nickname 포함) — es_mode="background"(기본) | "inline" | "off"

v3.229 artist_name_sync 와 같은 구조. 실패해도 raise 하지 않는다 — 결과 dict 의 `errors` 에 단계명만.
로그에는 닉네임 원문을 쓰지 않는다(길이만). user_id 는 앞 8자.
"""
import asyncio
import logging

logger = logging.getLogger(__name__)

LOG_PREFIX = "[NicknameSync]"

_UNSET = object()
_BG_TASKS: set = set()

# (결과 키, 컬렉션, 소유자 필드, 닉네임 필드)
COPY_TARGETS = (
    ("tracks", "tracks", "uploader_id", "uploader_nickname"),
    ("feeds", "feeds", "author_id", "author_nickname"),
    ("feed_comments", "feed_comments", "author_id", "author_nickname"),
    ("track_comments", "track_comments", "author_id", "author_nickname"),
    ("albums", "albums", "owner_id", "owner_nickname"),
)


def _u8(v) -> str:
    return str(v or "")[:8]


def build_filter(owner_field: str, nick_field: str, user_id: str, nickname: str) -> dict:
    """멱등 필터 — 소유자 문서 중 아직 새 닉네임이 아닌 것만."""
    return {owner_field: user_id, nick_field: {"$ne": nickname}}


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
    """영향 곡을 ES `tracks` 인덱스에 재색인 — 게시 경로와 같은 `_track_to_doc`. (ok, err)"""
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


async def sync_user_nickname(
    mongo,
    user_id: str,
    new_nickname,
    *,
    redis=_UNSET,
    es=_UNSET,
    es_mode: str = "background",
    source: str = "patch",
) -> dict:
    """user_id 소유 사본의 닉네임 표기를 new_nickname 으로 맞춘다. 멱등·best-effort·never raise.

    Returns {tracks, feeds, feed_comments, track_comments, comments, albums, public, cache,
             es_queued, es_ok, es_err, errors:[단계명]}
    """
    out = {
        "tracks": 0, "feeds": 0, "feed_comments": 0, "track_comments": 0, "comments": 0,
        "albums": 0, "public": 0, "cache": 0, "es_queued": 0, "es_ok": 0, "es_err": 0, "errors": [],
    }
    uid = str(user_id or "").strip()
    nick = str(new_nickname or "").strip()
    logger.info("%s enter source=%s user=%s nick_len=%d es_mode=%s", LOG_PREFIX, source, _u8(uid), len(nick), es_mode)
    if not uid or not nick:
        out["errors"].append("bad_args")
        logger.warning("%s skip bad args user=%s nick_len=%d", LOG_PREFIX, _u8(uid), len(nick))
        return out

    # 1) 영향 곡 id 수집(갱신 전) — 캐시·재색인 대상
    affected: dict = {}
    try:
        cursor = mongo.tracks.find(
            build_filter("uploader_id", "uploader_nickname", uid, nick), {"_id": 1, "is_public": 1}
        )
        async for d in cursor:
            affected[d["_id"]] = d.get("is_public", True) is not False
    except Exception as e:
        out["errors"].append("scan")
        logger.warning("%s scan failed user=%s: %s", LOG_PREFIX, _u8(uid), e)

    # 2) 사본 갱신 — 단계별 독립(한 단계 실패가 다음 단계를 막지 않음)
    for label, coll, owner_f, nick_f in COPY_TARGETS:
        try:
            res = await getattr(mongo, coll).update_many(
                build_filter(owner_f, nick_f, uid, nick), {"$set": {nick_f: nick}}
            )
            out[label] = _modified(res)
        except Exception as e:
            out["errors"].append(label)
            logger.warning("%s update %s failed user=%s: %s", LOG_PREFIX, label, _u8(uid), e)
    out["comments"] = out["feed_comments"] + out["track_comments"]
    out["public"] = sum(1 for v in affected.values() if v)

    # 3) 캐시 무효화 (곡 상세 + 공개 곡이면 차트)
    if affected:
        try:
            r = _default_redis() if redis is _UNSET else redis
            out["cache"] = await _invalidate_caches(r, [str(t) for t in affected], out["public"] > 0)
        except Exception as e:
            out["errors"].append("cache")
            logger.warning("%s cache invalidate failed user=%s: %s", LOG_PREFIX, _u8(uid), e)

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
            logger.warning("%s es schedule failed user=%s: %s", LOG_PREFIX, _u8(uid), e)

    logger.info(
        "%s done source=%s user=%s nick_len=%d tracks=%d feeds=%d feed_comments=%d track_comments=%d "
        "albums=%d public=%d cache=%d es_queued=%d es_mode=%s errors=%s",
        LOG_PREFIX, source, _u8(uid), len(nick), out["tracks"], out["feeds"], out["feed_comments"],
        out["track_comments"], out["albums"], out["public"], out["cache"], out["es_queued"], es_mode,
        out["errors"] or "-",
    )
    return out

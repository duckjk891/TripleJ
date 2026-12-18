"""
Rebuild Redis chart data from MongoDB play_logs and download_logs.
Called on server startup to recover data lost during Redis restart.

v3.230 S2 (대표 결정 D5):
  - 본인 곡 재생·다운로드 제외 — 로그의 `is_owner: true` 또는 (구 로그) 곡 업로더 id == 로그 user_id.
    charts.record_play / tracks.download_track 의 쓰기 시 제외와 같은 기준.
  - 시간 셋은 현재 시각 1개가 아니라 **최근 24개 시간 버킷**을 재구성(롤링 24시간 원천, TTL 26h).
  - 소유자 기록만 있던 곡의 셋도 삭제 후 재구성(본인 기록 잔존 방지).
"""

import logging
from datetime import datetime, timedelta, timezone

from bson import ObjectId

logger = logging.getLogger(__name__)

KST = timezone(timedelta(hours=9))

HOURLY_SET_TTL = 26 * 3600  # routes/charts.py HOURLY_SET_TTL 과 동일
ROLLING_HOURS = 24
PERIOD_TTL = {"daily": 2 * 86400, "weekly": 8 * 86400, "monthly": 32 * 86400}


def _time_keys(now: datetime) -> dict:
    year, week, _ = now.isocalendar()
    return {
        "hourly": now.strftime("%Y%m%d%H"),
        "daily": now.strftime("%Y%m%d"),
        "weekly": f"{year}-W{week:02d}",
        "monthly": now.strftime("%Y%m"),
    }


def _period_start(now: datetime, period: str) -> datetime:
    """Get the start datetime for a given period."""
    if period == "hourly":
        return now.replace(minute=0, second=0, microsecond=0)
    elif period == "daily":
        return now.replace(hour=0, minute=0, second=0, microsecond=0)
    elif period == "weekly":
        # Monday 00:00
        days_since_monday = now.weekday()
        monday = now - timedelta(days=days_since_monday)
        return monday.replace(hour=0, minute=0, second=0, microsecond=0)
    elif period == "monthly":
        return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    return now


def _to_kst(ts) -> datetime | None:
    """Mongo 에서 읽은 시각 → KST aware. motor 기본(tz_aware=False)은 naive UTC 로 돌려준다."""
    if not isinstance(ts, datetime):
        return None
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return ts.astimezone(KST)


async def _owner_map(mongo, track_ids) -> dict:
    """{tid: uploader_id} — 조회 실패 시 {}(로그의 is_owner 만으로 제외, 차트 읽기 시점 제외가 보완)."""
    oids = [ObjectId(t) for t in track_ids if isinstance(t, str) and ObjectId.is_valid(t)]
    if not oids:
        return {}
    try:
        docs = await mongo.tracks.find({"_id": {"$in": oids}}, {"_id": 1, "uploader_id": 1}).to_list(length=None)
        return {str(d["_id"]): str(d.get("uploader_id") or "") for d in docs}
    except Exception as e:
        logger.warning("[ChartRecovery] owner lookup failed n=%d: %s — is_owner flag only", len(oids), e)
        return {}


def _bucket_logs(logs: list, ts_field: str, owners: dict, now: datetime, keys: dict, starts: dict, rolling_start: datetime):
    """로그 → {(period, period_key): {tid: set(user_ids)}} (+ 소유자만 있던 tid 도 빈 셋으로 포함).
    Returns (groups, owner_excluded)."""
    groups: dict = {}
    owner_excluded = 0
    for log in logs:
        tid = log.get("track_id")
        uid = log.get("user_id")
        ts = _to_kst(log.get(ts_field))
        if not tid or not uid or ts is None:
            continue
        tid, uid = str(tid), str(uid)
        owner = owners.get(tid) or ""
        is_owner = log.get("is_owner") is True or (bool(owner) and owner == uid)
        if is_owner:
            owner_excluded += 1
        targets = []
        if ts >= rolling_start:
            targets.append(("hourly", ts.strftime("%Y%m%d%H")))
        for period in ("daily", "weekly", "monthly"):
            if ts >= starts[period]:
                targets.append((period, keys[period]))
        for tk in targets:
            users = groups.setdefault(tk, {}).setdefault(tid, set())
            if not is_owner:
                users.add(uid)
    return groups, owner_excluded


async def _write_groups(redis, groups: dict, member_prefix: str, index_prefix: str) -> int:
    """(period, key) 별로 셋 삭제 → 비소유자만 sadd. 인덱스 셋에는 비소유자 1명 이상인 곡만."""
    written = 0
    for (period, pkey), by_tid in groups.items():
        ttl = HOURLY_SET_TTL if period == "hourly" else PERIOD_TTL[period]
        index_key = f"{index_prefix}:{period}:{pkey}"
        pipe = redis.pipeline()
        any_index = False
        for tid, user_ids in by_tid.items():
            member_key = f"{member_prefix}:{period}:{pkey}:{tid}"
            pipe.delete(member_key)  # Clear existing to avoid stale data (본인 기록 포함)
            if user_ids:
                pipe.sadd(member_key, *user_ids)
                pipe.expire(member_key, ttl)
                pipe.sadd(index_key, tid)
                any_index = True
                written += 1
        if any_index:
            pipe.expire(index_key, ttl)
        await pipe.execute()
    return written


async def rebuild_redis_from_mongo(mongo, redis, now: datetime | None = None):
    """Rebuild all Redis chart sets from MongoDB logs (본인 곡 기록 제외, 시간 셋 최근 24개).
    now: 테스트용 기준 시각(KST aware). main.py 기동 호출은 인자 2개 그대로(현재 시각)."""
    now = now.astimezone(KST) if now is not None else datetime.now(KST)
    keys = _time_keys(now)
    starts = {p: _period_start(now, p) for p in ("daily", "weekly", "monthly")}
    rolling_start = _period_start(now, "hourly") - timedelta(hours=ROLLING_HOURS - 1)
    earliest = min([rolling_start] + list(starts.values()))

    logger.info(
        "[ChartRecovery] start now=%s rolling_from=%s earliest=%s",
        keys["hourly"], rolling_start.strftime("%Y%m%d%H"), earliest.isoformat(),
    )

    play_logs = await mongo.play_logs.find({"played_at": {"$gte": earliest}}).to_list(length=None)
    dl_logs = await mongo.download_logs.find({"downloaded_at": {"$gte": earliest}}).to_list(length=None)

    owners = await _owner_map(mongo, {str(l.get("track_id")) for l in play_logs + dl_logs if l.get("track_id")})

    play_groups, play_owner = _bucket_logs(play_logs, "played_at", owners, now, keys, starts, rolling_start)
    dl_groups, dl_owner = _bucket_logs(dl_logs, "downloaded_at", owners, now, keys, starts, rolling_start)

    play_sets = await _write_groups(redis, play_groups, "chart:listeners", "chart:tracks")
    dl_sets = await _write_groups(redis, dl_groups, "chart:downloads", "chart:dl_tracks")

    hourly_buckets = sum(1 for (p, _k) in set(play_groups) | set(dl_groups) if p == "hourly")

    # Clear chart cache so fresh data is served
    # v201: 키에 limit 가 포함되므로(charts.py get_chart) 정확 키 삭제 대신
    # 패턴 삭제로 전환 — 안 바꾸면 이 삭제가 no-op 이 되어 낡은 캐시가 남는다.
    chart_cache_keys = [k async for k in redis.scan_iter(match="cache:chart:*")]
    if chart_cache_keys:
        await redis.delete(*chart_cache_keys)

    # Create indexes on MongoDB collections (idempotent)
    await mongo.play_logs.create_index([("played_at", -1)])
    await mongo.play_logs.create_index([("user_id", 1), ("track_id", 1), ("played_at", -1)])
    await mongo.download_logs.create_index([("downloaded_at", -1)])
    await mongo.download_logs.create_index([("user_id", 1), ("track_id", 1), ("downloaded_at", -1)])

    logger.info(
        "[ChartRecovery] done plays=%d downloads=%d owner_excluded_plays=%d owner_excluded_downloads=%d "
        "play_sets=%d dl_sets=%d hourly_buckets=%d owners_resolved=%d",
        len(play_logs), len(dl_logs), play_owner, dl_owner, play_sets, dl_sets, hourly_buckets, len(owners),
    )
    # 기존 로그 문구 유지(운영 grep 호환)
    logger.info(f"Redis recovery complete: {len(play_logs)} play logs, {len(dl_logs)} download logs processed")

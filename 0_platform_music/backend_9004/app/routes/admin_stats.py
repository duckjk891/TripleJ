"""어드민 대시보드 접속·가입 지표 (KST 일자 기준).

접속자 = 그날 인증된 API 요청을 한 번이라도 보낸 로그인 사용자 수.
auth.get_current_user(_optional) 가 Redis SET `stats:dau:YYYYMMDD` 에 user_id 를 기록한다.
비회원(토큰 없음) 접속은 식별자가 없어 포함되지 않는다.
"""
import logging
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from ..auth import DAU_KEY_PREFIX, get_admin_user
from ..database.mongodb import get_mongo
from ..database.postgres import get_pg
from ..database.redis import get_redis

router = APIRouter(prefix="/api/admin/stats", tags=["admin-stats"])

logger = logging.getLogger(__name__)

KST = timezone(timedelta(hours=9))
MAX_DAYS = 90


@router.get("/active-users")
async def active_users(
    days: int = 14,
    current_admin=Depends(get_admin_user),
    conn=Depends(get_pg),
):
    if days < 1 or days > MAX_DAYS:
        return JSONResponse(status_code=400, content={"error": f"기간은 1~{MAX_DAYS}일이어야 합니다."})

    redis = get_redis()
    today = datetime.now(KST).date()
    dates = [today - timedelta(days=i) for i in range(days - 1, -1, -1)]
    keys = [f"{DAU_KEY_PREFIX}{d.strftime('%Y%m%d')}" for d in dates]

    pipe = redis.pipeline()
    for k in keys:
        pipe.scard(k)
    counts = await pipe.execute()

    week_keys = keys[-7:]
    week_active = len(await redis.sunion(*week_keys)) if week_keys else 0

    since_utc = datetime.combine(dates[0], datetime.min.time(), tzinfo=KST).astimezone(timezone.utc)
    rows = await conn.fetch(
        """SELECT (created_at AT TIME ZONE 'Asia/Seoul')::date AS d, COUNT(*) AS n
           FROM users WHERE created_at >= $1 GROUP BY d""",
        since_utc,
    )
    signups = {r["d"]: int(r["n"]) for r in rows}
    total_users = await conn.fetchval("SELECT COUNT(*) FROM users")

    daily = [
        {"date": d.isoformat(), "active": int(c or 0), "signups": signups.get(d, 0)}
        for d, c in zip(dates, counts)
    ]
    return {
        "today": daily[-1],
        "yesterday": daily[-2] if len(daily) > 1 else None,
        "week_active": week_active,
        "total_users": total_users,
        "daily": daily,
        "note": "로그인 사용자 기준 (비회원 미포함), KST 일자",
    }


def _since_utc_naive(days: int) -> datetime:
    """KST 기준 days 일 전 자정 → Mongo 비교용 naive UTC."""
    start = datetime.combine(datetime.now(KST).date() - timedelta(days=days - 1), datetime.min.time(), tzinfo=KST)
    return start.astimezone(timezone.utc).replace(tzinfo=None)


# ---------------------------------------------------------------------------
# 기능별 사용량 — 서버에 이미 남는 기능 로그 기준 (앱 수정 없이 집계)
# (key, 라벨, 컬렉션, 시각 필드, 사용자 필드, 추가 조건)
# ---------------------------------------------------------------------------
FEATURES = [
    ("play", "음악 재생", "play_logs", "played_at", "user_id", None),
    ("generate", "곡 생성", "generations", "created_at", "user_id", None),
    ("upload", "곡 등록", "tracks", "created_at", "uploader_id", None),
    ("lyrics", "가사 작성", "lyrics_assets", "created_at", "user_id", None),
    ("inst", "반주 생성", "inst_jobs", "created_at", "user_id", None),
    ("voice_clone", "내 목소리", "voice_clones", "created_at", "user_id", None),
    ("character", "캐릭터 생성", "character_jobs", "created_at", "user_id", None),
    ("cover", "커버 촬영", "cover_sessions", "created_at", "user_id", None),
    ("mv", "뮤직비디오", "mv_jobs", "created_at", "user_id", None),
    ("outfit_view", "착장 선택", "ad_impressions", "timestamp", "user_id", None),
    ("outfit_click", "착장 상품 클릭", "ad_clicks", "timestamp", "user_id", None),
    ("wish", "위시 담기", "ad_wish_events", "timestamp", "actor_user_id", None),
    ("search", "검색", "search_logs", "created_at", None, None),
    ("download", "다운로드", "download_logs", "downloaded_at", "user_id", None),
    ("feed", "피드 작성", "feeds", "created_at", "author_id", None),
    ("dm", "DM 전송", "dm_messages", "created_at", "sender_id", None),
    ("attendance", "출석체크", "point_events", "created_at", "user_id", {"action": "attendance"}),
    ("star_station", "스타 제작소", "point_events", "created_at", "user_id", {"action": "star_station"}),
]


@router.get("/features")
async def feature_usage(days: int = 7, current_admin=Depends(get_admin_user)):
    if days < 1 or days > MAX_DAYS:
        return JSONResponse(status_code=400, content={"error": f"기간은 1~{MAX_DAYS}일이어야 합니다."})
    mongo = get_mongo()
    since = _since_utc_naive(days)
    result = []
    for key, label, coll, tfield, ufield, extra in FEATURES:
        match = {tfield: {"$gte": since}}
        if extra:
            match.update(extra)
        group = {"_id": None, "count": {"$sum": 1}}
        if ufield:
            group["users"] = {"$addToSet": f"${ufield}"}
        try:
            agg = await mongo[coll].aggregate([{"$match": match}, {"$group": group}]).to_list(length=1)
        except Exception:
            logger.warning("[admin-stats] feature agg failed coll=%s", coll, exc_info=True)
            agg = []
        row = agg[0] if agg else {}
        users = [u for u in row.get("users", []) if u] if ufield else None
        result.append({
            "key": key,
            "label": label,
            "count": int(row.get("count", 0)),
            "users": len(users) if users is not None else None,
        })
    result.sort(key=lambda r: -r["count"])
    return {"days": days, "features": result}


# ---------------------------------------------------------------------------
# 가입 코호트 리텐션 — 가입일 기준 D1/D7 재방문 (접속자 SET 기준)
# ---------------------------------------------------------------------------
def _is_test_email(email: str) -> bool:
    e = (email or "").lower()
    local, _, domain = e.rpartition("@")
    if domain == "maidol.co.kr" and ("test" in local):  # 사내 QA 계정(test1~4, webtest*) — 계정은 유지, 통계만 제외
        return True
    return "test" in domain or domain.endswith((".invalid", ".local")) or domain == "example.com"


@router.get("/retention")
async def retention(days: int = 30, current_admin=Depends(get_admin_user), conn=Depends(get_pg)):
    if days < 2 or days > MAX_DAYS:
        return JSONResponse(status_code=400, content={"error": f"기간은 2~{MAX_DAYS}일이어야 합니다."})
    today = datetime.now(KST).date()
    since = datetime.combine(today - timedelta(days=days - 1), datetime.min.time(), tzinfo=KST)
    rows = await conn.fetch(
        """SELECT id::text AS id, email, (created_at AT TIME ZONE 'Asia/Seoul')::date AS d
           FROM users WHERE created_at >= $1""",
        since.astimezone(timezone.utc),
    )
    cohorts: dict = {}
    excluded = 0
    for r in rows:
        if _is_test_email(r["email"]):
            excluded += 1
            continue
        cohorts.setdefault(r["d"], []).append(r["id"])

    redis = get_redis()
    offsets = (1, 7)
    out = []
    tot = {o: [0, 0] for o in offsets}  # offset -> [eligible, returned]
    for d in sorted(cohorts):
        ids = cohorts[d]
        row = {"date": d.isoformat(), "signups": len(ids)}
        for o in offsets:
            target = d + timedelta(days=o)
            if target > today:
                row[f"d{o}"] = None
                continue
            flags = await redis.smismember(f"{DAU_KEY_PREFIX}{target.strftime('%Y%m%d')}", ids)
            back = sum(1 for f in flags if f)
            row[f"d{o}"] = back
            tot[o][0] += len(ids)
            tot[o][1] += back
        out.append(row)

    summary = {
        f"d{o}_rate": round(tot[o][1] / tot[o][0] * 100, 1) if tot[o][0] else None for o in offsets
    }
    summary.update({f"d{o}_base": tot[o][0] for o in offsets})
    return {"days": days, "summary": summary, "cohorts": out, "excluded_test_accounts": excluded}


# ---------------------------------------------------------------------------
# 화면 분석 — 앱 수집(analytics_events) 기준: 화면별 조회·체류, 세션, 이탈률
# ---------------------------------------------------------------------------
BOUNCE_MAX_MS = 10_000


@router.get("/screens")
async def screen_analytics(days: int = 7, current_admin=Depends(get_admin_user)):
    if days < 1 or days > MAX_DAYS:
        return JSONResponse(status_code=400, content={"error": f"기간은 1~{MAX_DAYS}일이어야 합니다."})
    coll = get_mongo().analytics_events
    since = _since_utc_naive(days)
    base = {"type": "screen", "started_at": {"$gte": since}}

    screens = await coll.aggregate([
        {"$match": base},
        {"$group": {
            "_id": "$screen",
            "views": {"$sum": 1},
            "total_ms": {"$sum": "$duration_ms"},
            "devices": {"$addToSet": "$device_id"},
        }},
    ]).to_list(length=500)

    sessions = await coll.aggregate([
        {"$match": base},
        {"$sort": {"started_at": 1}},
        {"$group": {
            "_id": "$session_id",
            "screens": {"$sum": 1},
            "total_ms": {"$sum": "$duration_ms"},
            "last_screen": {"$last": "$screen"},
            "device": {"$first": "$device_id"},
            "user": {"$max": "$user_id"},
        }},
    ]).to_list(length=None)

    exits: dict = {}
    for s in sessions:
        exits[s["last_screen"]] = exits.get(s["last_screen"], 0) + 1

    screen_rows = []
    for s in screens:
        views = int(s["views"])
        screen_rows.append({
            "screen": s["_id"],
            "views": views,
            "visitors": len(s["devices"]),
            "total_min": round(s["total_ms"] / 60000, 1),
            "avg_sec": round(s["total_ms"] / views / 1000, 1) if views else 0,
            "exits": exits.get(s["_id"], 0),
            "exit_rate": round(exits.get(s["_id"], 0) / views * 100, 1) if views else 0,
        })
    screen_rows.sort(key=lambda r: -r["total_min"])

    n = len(sessions)
    bounces = sum(1 for s in sessions if s["screens"] <= 1 or s["total_ms"] < BOUNCE_MAX_MS)
    return {
        "days": days,
        "summary": {
            "sessions": n,
            "devices": len({s["device"] for s in sessions}),
            "logged_in_sessions": sum(1 for s in sessions if s.get("user")),
            "avg_session_sec": round(sum(s["total_ms"] for s in sessions) / n / 1000, 1) if n else 0,
            "avg_screens": round(sum(s["screens"] for s in sessions) / n, 1) if n else 0,
            "bounce_rate": round(bounces / n * 100, 1) if n else None,
        },
        "screens": screen_rows,
        "definitions": {
            "bounce": "화면 1개만 보거나 10초 안에 끝난 세션의 비율",
            "exit_rate": "그 화면을 본 횟수 중 세션이 거기서 끝난 비율",
            "session": "앱을 열어 백그라운드로 30분 이상 나가기 전까지",
        },
    }


# ---------------------------------------------------------------------------
# 가입·유입 — 가입 방식(이메일/구글/카카오), 추천 가입, 가입 플랫폼(웹/iOS/안드로이드)
# 일반 사용자(role=user)만, 테스트 도메인 제외.
# ---------------------------------------------------------------------------
PROVIDER_LABELS = {"local": "이메일", "google": "구글", "kakao": "카카오", "apple": "애플", "naver": "네이버"}


@router.get("/acquisition")
async def acquisition(days: int = 30, current_admin=Depends(get_admin_user), conn=Depends(get_pg)):
    if days < 1 or days > 365:
        return JSONResponse(status_code=400, content={"error": "기간은 1~365일이어야 합니다."})
    since = datetime.combine(
        datetime.now(KST).date() - timedelta(days=days - 1), datetime.min.time(), tzinfo=KST
    ).astimezone(timezone.utc)

    rows = await conn.fetch(
        """SELECT u.id::text AS id, u.email, COALESCE(u.provider, 'local') AS provider,
                  u.created_at, (u.created_at AT TIME ZONE 'Asia/Seoul')::date AS d,
                  u.referred_by::text AS referred_by, i.nickname AS inviter
           FROM users u LEFT JOIN users i ON i.id = u.referred_by
           WHERE u.role = 'user' AND COALESCE(u.account_status, 'active') <> 'withdrawn'"""
    )
    users = [r for r in rows if not _is_test_email(r["email"])]
    recent = [r for r in users if r["created_at"] >= since]

    def by_provider(rs):
        out: dict = {}
        for r in rs:
            out[r["provider"]] = out.get(r["provider"], 0) + 1
        return [
            {"provider": p, "label": PROVIDER_LABELS.get(p, p), "count": n}
            for p, n in sorted(out.items(), key=lambda x: -x[1])
        ]

    # 최근 7일 접속자의 로그인 방식 (계정 = 로그인 방식 1:1)
    redis = get_redis()
    today = datetime.now(KST).date()
    week_keys = [f"{DAU_KEY_PREFIX}{(today - timedelta(days=i)).strftime('%Y%m%d')}" for i in range(7)]
    week_active = set(await redis.sunion(*week_keys))
    active_users = [r for r in users if r["id"] in week_active]

    # 추천인별
    inviters: dict = {}
    for r in recent:
        if r["referred_by"]:
            k = r["inviter"] or "(삭제된 계정)"
            inviters[k] = inviters.get(k, 0) + 1

    # 가입 플랫폼 — 앱 사용 분석(analytics_events)에 처음 잡힌 플랫폼 기준
    platforms: dict = {}
    recent_ids = [r["id"] for r in recent]
    known = {}
    if recent_ids:
        async for doc in get_mongo().analytics_events.aggregate([
            {"$match": {"user_id": {"$in": recent_ids}}},
            {"$sort": {"received_at": 1}},
            {"$group": {"_id": "$user_id", "platform": {"$first": "$platform"}}},
        ]):
            known[doc["_id"]] = doc["platform"] or "unknown"
    for uid in recent_ids:
        p = known.get(uid, "unknown")
        platforms[p] = platforms.get(p, 0) + 1

    daily: dict = {}
    for r in recent:
        key = r["d"].isoformat()
        row = daily.setdefault(key, {"date": key, "total": 0, "referred": 0})
        row["total"] += 1
        row[r["provider"]] = row.get(r["provider"], 0) + 1
        if r["referred_by"]:
            row["referred"] += 1

    return {
        "days": days,
        "totals": {
            "users": len(users),
            "signups": len(recent),
            "referred": sum(1 for r in recent if r["referred_by"]),
            "active_7d": len(active_users),
        },
        "signup_methods": by_provider(recent),
        "all_methods": by_provider(users),
        "active_methods": by_provider(active_users),
        "inviters": [{"inviter": k, "count": v} for k, v in sorted(inviters.items(), key=lambda x: -x[1])],
        "platforms": [{"platform": k, "count": v} for k, v in sorted(platforms.items(), key=lambda x: -x[1])],
        "daily": sorted(daily.values(), key=lambda x: x["date"], reverse=True),
    }


# ---------------------------------------------------------------------------
# 단계별 이탈(퍼널) · 이동 경로 — analytics_events 세션별 화면 순서 기준
# ---------------------------------------------------------------------------
# 각 단계는 화면 목록(그중 하나를 보면 도달). 세션 안에서 순서대로 도달해야 다음 단계로 인정.
FUNNELS = [
    {"key": "song", "label": "곡 만들기", "steps": [
        ("가사 입력", ["LyricsInput"]),
        ("가사 결과", ["LyricsResult"]),
        ("곡 생성 설정", ["MusicGeneration"]),
        ("곡 생성 중", ["MusicLoading"]),
        ("곡 결과", ["MusicResult"]),
    ]},
    {"key": "artist", "label": "아티스트 만들기", "steps": [
        ("아티스트 입력", ["ArtistInput"]),
        ("코디(착장)", ["ArtistCody"]),
        ("생성 중", ["ArtistLoading"]),
        ("결과", ["ArtistResult"]),
    ]},
    {"key": "create_entry", "label": "창작 시작", "steps": [
        ("차트(첫 화면)", ["Chart"]),
        ("작업실", ["Map", "Studio"]),
        ("대화", ["Dialogue"]),
        ("창작 화면 진입", ["LyricsInput", "ArtistInput", "CoverGeneration", "VideoDirector", "VoiceCloneWizard"]),
    ]},
    {"key": "listen", "label": "음악 듣기", "steps": [
        ("차트(첫 화면)", ["Chart"]),
        ("플레이어(재생)", ["Player"]),
    ]},
]
APP_CLOSED = "__closed__"


async def _session_paths(days: int) -> list:
    coll = get_mongo().analytics_events
    since = _since_utc_naive(days)
    return await coll.aggregate([
        {"$match": {"type": "screen", "started_at": {"$gte": since}}},
        {"$sort": {"started_at": 1, "seq": 1}},
        {"$group": {
            "_id": "$session_id",
            "screens": {"$push": "$screen"},
            "durations": {"$push": "$duration_ms"},
            "started_at": {"$first": "$started_at"},
            "device": {"$first": "$device_id"},
            "platform": {"$first": "$platform"},
            "user": {"$max": "$user_id"},
        }},
        {"$sort": {"started_at": -1}},
    ]).to_list(length=None)


def _dedupe(screens: list) -> list:
    out = []
    for s in screens:
        if not out or out[-1] != s:
            out.append(s)
    return out


@router.get("/funnels")
async def funnels(days: int = 7, current_admin=Depends(get_admin_user)):
    if days < 1 or days > MAX_DAYS:
        return JSONResponse(status_code=400, content={"error": f"기간은 1~{MAX_DAYS}일이어야 합니다."})
    sessions = await _session_paths(days)
    result = []
    for f in FUNNELS:
        steps = f["steps"]
        reached = [0] * len(steps)
        devices = [set() for _ in steps]
        leak: list = [dict() for _ in steps]  # 단계 k 에서 멈춘 세션이 다음에 간 곳
        for s in sessions:
            path = _dedupe(s["screens"])
            k, last_pos = 0, -1
            for i, scr in enumerate(path):
                if k < len(steps) and scr in steps[k][1]:
                    reached[k] += 1
                    devices[k].add(s["device"])
                    k += 1
                    last_pos = i
            if 0 < k < len(steps):
                nxt = path[last_pos + 1] if last_pos + 1 < len(path) else APP_CLOSED
                leak[k - 1][nxt] = leak[k - 1].get(nxt, 0) + 1
        rows = []
        for i, (name, screens) in enumerate(steps):
            prev = reached[i - 1] if i else reached[0]
            dropped = reached[i] - (reached[i + 1] if i + 1 < len(steps) else reached[i])
            rows.append({
                "step": name,
                "screens": screens,
                "sessions": reached[i],
                "devices": len(devices[i]),
                "from_prev_rate": round(reached[i] / prev * 100, 1) if (i and prev) else (100.0 if reached[i] else None),
                "from_start_rate": round(reached[i] / reached[0] * 100, 1) if reached[0] else None,
                "dropped": dropped if i + 1 < len(steps) else 0,
                "dropped_to": [
                    {"screen": scr, "count": c}
                    for scr, c in sorted(leak[i].items(), key=lambda x: -x[1])[:4]
                ],
            })
        result.append({"key": f["key"], "label": f["label"], "steps": rows})
    return {"days": days, "sessions": len(sessions), "funnels": result, "closed_key": APP_CLOSED}


@router.get("/paths")
async def paths(days: int = 7, limit: int = 30, current_admin=Depends(get_admin_user), conn=Depends(get_pg)):
    if days < 1 or days > MAX_DAYS:
        return JSONResponse(status_code=400, content={"error": f"기간은 1~{MAX_DAYS}일이어야 합니다."})
    limit = max(1, min(limit, 100))
    sessions = await _session_paths(days)

    # 자주 일어나는 이동 (A → B), 세션 종료는 '앱 종료'로
    edges: dict = {}
    for s in sessions:
        path = _dedupe(s["screens"]) + [APP_CLOSED]
        for a, b in zip(path, path[1:]):
            edges[(a, b)] = edges.get((a, b), 0) + 1
    top_edges = [
        {"from": a, "to": b, "count": c}
        for (a, b), c in sorted(edges.items(), key=lambda x: -x[1])[:20]
    ]

    recent = sessions[:limit]
    uids = {s["user"] for s in recent if s.get("user")}
    names = {}
    if uids:
        rows = await conn.fetch("SELECT id::text AS id, nickname FROM users WHERE id::text = ANY($1::text[])", list(uids))
        names = {r["id"]: r["nickname"] for r in rows}
    items = []
    for s in recent:
        started = s["started_at"]
        items.append({
            "session_id": s["_id"],
            "started_at": started.replace(tzinfo=timezone.utc).isoformat() if isinstance(started, datetime) else started,
            "platform": s.get("platform"),
            "device": (s.get("device") or "")[-6:],
            "user": names.get(s.get("user")) if s.get("user") else None,
            "duration_sec": round(sum(d or 0 for d in s["durations"]) / 1000),
            "screen_count": len(s["screens"]),
            "path": _dedupe(s["screens"]),
        })
    return {"days": days, "sessions": len(sessions), "top_transitions": top_edges, "recent": items, "closed_key": APP_CLOSED}


# ---------------------------------------------------------------------------
# 앱 버전 분포 — 기기마다 기간 안 마지막 분석 이벤트의 (플랫폼, 앱 버전). 업데이트 반영률 확인용.
# 버전은 앱이 이벤트 batch 에 싣는 값(app.json version, Constants.expoConfig).
# ---------------------------------------------------------------------------
def _version_key(v: str):
    return tuple(int(p) if p.isdigit() else 0 for p in (v or "").split("."))


@router.get("/youtube")
async def youtube_visits(days: int = 30, current_admin=Depends(get_admin_user), conn=Depends(get_pg)):
    """v3.466 유튜브 설명 링크(maidol.ai.kr/y/{id} → 웹앱 ?src=yt) 유입 — 곡별·날짜별(KST).

    방문 = share_link_open(youtube) · 팝업 = install_popup(youtube, auto=5초 들은 뒤 / cta=버튼)
    · 스토어 클릭 = share_cta_tap(youtube, dest=store_android|store_ios). 사람 수 = 기기(device_id) 기준.
    """
    if days < 1 or days > MAX_DAYS:
        return JSONResponse(status_code=400, content={"error": f"기간은 1~{MAX_DAYS}일이어야 합니다."})
    since = _since_utc_naive(days)
    events = await get_mongo().analytics_events.find(
        {
            "received_at": {"$gte": since},
            "type": {"$in": ["share_link_open", "install_popup", "share_cta_tap"]},
            "props.youtube": True,
        },
        {"type": 1, "device_id": 1, "started_at": 1, "received_at": 1, "props": 1, "_id": 0},
    ).to_list(length=None)
    # v3.471 유튜브 링크 검사 기계·내부 시험 기기는 모든 숫자·목록에서 뺀다(대표 12-14 "다 빼줘")
    devs_all = {e.get("device_id") for e in events if e.get("device_id")}
    excluded: dict = {}
    if devs_all:
        async for b in get_mongo().analytics_bot_devices.find({"_id": {"$in": list(devs_all)}}, {"reason": 1}):
            excluded[b["_id"]] = "internal" if b.get("reason") == "internal" else "bot"
    suffix_n: dict = {}
    for d in devs_all:  # 옛 기록(판별 전): 무작위 부분이 같은 기기 ID 가 둘 이상 = 검사 기계
        sx = str(d).split("-", 1)[-1]
        suffix_n[sx] = suffix_n.get(sx, 0) + 1
    for d in devs_all:
        if d not in excluded and suffix_n.get(str(d).split("-", 1)[-1], 0) > 1:
            excluded[d] = "bot"
    events = [e for e in events if e.get("device_id") not in excluded]

    def _blank():
        return {"visits": 0, "visitors": set(), "popups": 0, "popups_auto": 0,
                "store_android": 0, "store_ios": 0, "clickers": set()}

    by_day_track: dict = {}
    by_track: dict = {}
    total = _blank()
    for ev in events:
        props = ev.get("props") or {}
        tid = props.get("track_id") or ""
        at = ev.get("started_at") or ev.get("received_at")
        day = at.replace(tzinfo=timezone.utc).astimezone(KST).strftime("%Y-%m-%d") if at else "-"
        dev = ev.get("device_id")
        for r in (by_day_track.setdefault((day, tid), _blank()), by_track.setdefault(tid, _blank()), total):
            t = ev.get("type")
            if t == "share_link_open":
                r["visits"] += 1
                if dev:
                    r["visitors"].add(dev)
            elif t == "install_popup":
                r["popups"] += 1
                if props.get("reason") == "auto":
                    r["popups_auto"] += 1
            elif t == "share_cta_tap" and props.get("dest") in ("store_android", "store_ios"):
                r[props["dest"]] += 1
                if dev:
                    r["clickers"].add(dev)

    titles: dict = {}
    ids = [t for t in by_track if t]
    if ids:
        try:
            from bson import ObjectId
            docs = await get_mongo().tracks.find(
                {"_id": {"$in": [ObjectId(t) for t in ids]}},
                {"title": 1, "artist_name": 1},
            ).to_list(length=None)
            titles = {str(d["_id"]): {"title": d.get("title"), "artist": d.get("artist_name")} for d in docs}
        except Exception:
            logger.warning("[admin_stats] youtube 곡 제목 조회 실패", exc_info=True)

    def _out(r, **extra):
        clicks = r["store_android"] + r["store_ios"]
        return {
            **extra,
            "visits": r["visits"], "visitors": len(r["visitors"]),
            "popups": r["popups"], "popups_auto": r["popups_auto"],
            "store_android": r["store_android"], "store_ios": r["store_ios"],
            "store_clicks": clicks, "clickers": len(r["clickers"]),
        }

    def _meta(tid):
        m = titles.get(tid) or {}
        return {"track_id": tid or None, "title": m.get("title"), "artist": m.get("artist")}

    tracks = [_out(r, **_meta(tid)) for tid, r in by_track.items()]
    tracks.sort(key=lambda x: (-x["visits"], -x["store_clicks"]))
    daily = [_out(r, date=day, **_meta(tid)) for (day, tid), r in by_day_track.items()]
    daily.sort(key=lambda x: (x["date"], -x["visits"]), reverse=False)
    daily.reverse()
    try:
        journey = await _youtube_journey(events, since, conn, _meta)
    except Exception:
        logger.warning("[admin_stats] youtube 이후 행동 집계 실패", exc_info=True)
        journey = None
    return {
        "days": days,
        "totals": _out(total),
        "tracks": tracks,
        "daily": daily,
        "journey": journey,
        "excluded": {"bot": sum(1 for v in excluded.values() if v == "bot"),
                     "internal": sum(1 for v in excluded.values() if v == "internal")},
        "note": "유튜브 설명 링크(maidol.ai.kr/y/곡ID)로 들어온 웹 방문만. 팝업·스토어 클릭은 휴대폰 웹에서만 생김. 사람 수 = 기기 기준",
    }


_JOURNEY_KEYS = ("visitors", "app", "web_continue", "store_only", "once",
                 "signed_in", "new_signup", "existing_user", "returned", "made_song",
                 "dev_android", "dev_ios", "dev_desktop", "dev_unknown")


async def _youtube_journey(events, since, conn, meta) -> dict:
    """v3.468 유튜브로 처음 들어온 기기(device_id)가 그 뒤 어떻게 됐는지 — 대표 12-10 "웹에서만 쓰는 사람·앱 설치해서 쓰는 사람".

    한 기기 = 한 사람으로 보고 아래 넷 중 하나로 나눈다(위에서부터 먼저 맞는 것).
      app          : 이 기기에서 로그인한 계정이 첫 방문 뒤 휴대폰 앱(ios/android)에서도 쓰임
      web_continue : 앱 기록은 없지만 웹에서 다른 날 다시 왔거나 웹에서 로그인함
      store_only   : 스토어 버튼은 눌렀지만 그 뒤 확인되는 사용 없음(앱 설치 후 로그인 안 했으면 여기)
      once         : 들어와서 듣고 끝
    따로 센 것: signed_in(이 기기에서 로그인) · new_signup(첫 방문 뒤 가입) · existing_user(원래 회원)
      · returned(다른 날 다시 옴) · made_song(그 계정이 첫 방문 뒤 곡을 만듦).
    """
    first: dict = {}
    store_dev: set = set()
    for ev in events:
        dev = ev.get("device_id")
        if not dev:
            continue
        at = ev.get("started_at") or ev.get("received_at")
        if ev.get("type") == "share_link_open" and at:
            if dev not in first or at < first[dev][0]:
                first[dev] = (at, (ev.get("props") or {}).get("track_id") or "")
        elif ev.get("type") == "share_cta_tap":
            store_dev.add(dev)

    def _blank():
        return {k: 0 for k in _JOURNEY_KEYS}

    if not first:
        return {"totals": _blank(), "tracks": [], "visitors": []}

    def _kst_day(at):
        return at.replace(tzinfo=timezone.utc).astimezone(KST).date()

    mongo = get_mongo()
    devs = list(first)
    dev_days = {d: set() for d in devs}
    dev_users = {d: set() for d in devs}
    dev_kind: dict = {}
    cur = mongo.analytics_events.find(
        {"device_id": {"$in": devs}, "received_at": {"$gte": since}},
        {"device_id": 1, "user_id": 1, "started_at": 1, "received_at": 1, "ua_platform": 1, "_id": 0},
    )
    async for e in cur:
        d = e.get("device_id")
        if e.get("ua_platform") and d in first:
            dev_kind[d] = e["ua_platform"]  # v3.468 부터 저장(그 전 방문은 unknown)
        at = e.get("started_at") or e.get("received_at")
        if d not in first or not at or at < first[d][0] - timedelta(minutes=5):
            continue
        dev_days[d].add(_kst_day(at))
        if e.get("user_id"):
            dev_users[d].add(str(e["user_id"]))

    users = set().union(*dev_users.values())
    app_last: dict = {}
    song_times: dict = {}
    created: dict = {}
    nick: dict = {}  # v3.470 방문자 목록 — 계정 닉네임
    if users:
        async for e in mongo.analytics_events.aggregate([
            {"$match": {"user_id": {"$in": list(users)}, "platform": {"$in": ["ios", "android"]},
                        "received_at": {"$gte": since}}},
            {"$group": {"_id": "$user_id", "last": {"$max": "$received_at"}}},
        ]):
            app_last[str(e["_id"])] = e["last"]
        ids = list(users) + [int(u) for u in users if u.isdigit()]
        async for t in mongo.tracks.aggregate([
            {"$match": {"uploader_id": {"$in": ids}, "created_at": {"$gte": since}}},
            {"$group": {"_id": "$uploader_id", "last": {"$max": "$created_at"}}},
        ]):
            song_times[str(t["_id"])] = t["last"]
        try:
            rows = await conn.fetch(
                "SELECT id::text AS id, created_at, nickname FROM users WHERE id::text = ANY($1::text[])", list(users))
            for r in rows:
                nick[r["id"]] = r["nickname"]
                c = r["created_at"]
                if c is not None and c.tzinfo is not None:
                    c = c.astimezone(timezone.utc).replace(tzinfo=None)
                created[r["id"]] = c
        except Exception:
            logger.warning("[admin_stats] youtube 가입 시각 조회 실패", exc_info=True)

    totals = _blank()
    by_track: dict = {}
    visitors: list = []  # v3.470 대표 12-14 "사용자에 대한 정보" — 기기(사람) 한 줄씩
    # v3.470 자동 방문(봇) 추정: 기기 ID = "만든시각-무작위-무작위". 진짜 브라우저는 ID 를 저장해 두고 다시 쓰는데,
    #  유튜브가 영상 올린 순간 링크를 검사하는 기계는 매번 새 ID 를 만들면서 무작위 부분이 똑같이 나온다(12-12·13 확인).
    #  → 무작위 부분이 같은 기기 ID 가 둘 이상이면 자동 방문으로 보고 위 숫자에서 뺀다(목록에는 표시).
    suffix_n: dict = {}
    for d in first:
        sx = str(d).split("-", 1)[-1]
        suffix_n[sx] = suffix_n.get(sx, 0) + 1
    bots = 0
    for d, (t0, tid) in first.items():
        us = dev_users[d]
        flags = {
            "signed_in": bool(us),
            "new_signup": any(created.get(u) and created[u] >= t0 - timedelta(minutes=5) for u in us),
            "existing_user": any(created.get(u) and created[u] < t0 - timedelta(minutes=5) for u in us),
            "returned": len(dev_days[d] - {_kst_day(t0)}) > 0,
            "made_song": any(song_times.get(u) and song_times[u] >= t0 for u in us),
        }
        if any(app_last.get(u) and app_last[u] >= t0 for u in us):
            kind = "app"
        elif flags["returned"] or flags["signed_in"]:
            kind = "web_continue"
        elif d in store_dev:
            kind = "store_only"
        else:
            kind = "once"
        visitors.append({
            "first_at": t0.isoformat() + "Z",
            "track_id": tid or None,
            "title": meta(tid).get("title"),
            "device": dev_kind.get(d) if dev_kind.get(d) in ("android", "ios", "desktop") else "unknown",
            "device_tail": str(d)[-4:],
            "kind": kind,
            "store": d in store_dev,
            "days": len(dev_days[d] | {_kst_day(t0)}),
            "made_song": flags["made_song"],
            "users": [{
                "id": u,
                "nickname": nick.get(u),
                "new_signup": bool(created.get(u) and created[u] >= t0 - timedelta(minutes=5)),
                "app": bool(app_last.get(u) and app_last[u] >= t0),
            } for u in sorted(us)],
            "bot": suffix_n.get(str(d).split("-", 1)[-1], 0) > 1 and not us,
        })
        if visitors[-1]["bot"]:
            bots += 1
            continue
        for r in (totals, by_track.setdefault(tid, _blank())):
            r["visitors"] += 1
            r[kind] += 1
            r["dev_" + (dev_kind.get(d) if dev_kind.get(d) in ("android", "ios", "desktop") else "unknown")] += 1
            for k, v in flags.items():
                if v:
                    r[k] += 1

    tracks = [{**meta(tid), **r} for tid, r in by_track.items()]
    tracks.sort(key=lambda x: -x["visitors"])
    visitors.sort(key=lambda v: v["first_at"], reverse=True)
    return {
        "totals": totals,
        "tracks": tracks,
        "visitors": visitors[:500],
        "bots": bots,
        "note": "기기 기준(처음 들어온 곡으로 묶음). 앱 사용은 웹·앱에서 같은 계정으로 로그인했을 때만 확인됨 — "
                "앱을 깔고 로그인 전이면 '스토어로 이동'에 남음. 안드로이드 설치 수는 Play Console 획득 보고서(utm_source=youtube)에서 따로 확인",
    }


@router.get("/app-versions")
async def app_versions(days: int = 7, current_admin=Depends(get_admin_user)):
    if days < 1 or days > MAX_DAYS:
        return JSONResponse(status_code=400, content={"error": f"기간은 1~{MAX_DAYS}일이어야 합니다."})
    since = _since_utc_naive(days)
    devices = await get_mongo().analytics_events.aggregate([
        {"$match": {"received_at": {"$gte": since}, "app_version": {"$nin": [None, ""]}}},
        {"$sort": {"received_at": 1}},
        {"$group": {
            "_id": "$device_id",
            "platform": {"$last": "$platform"},
            "version": {"$last": "$app_version"},
            "user": {"$max": "$user_id"},
            "last_at": {"$last": "$received_at"},
        }},
    ]).to_list(length=None)

    rows: dict = {}
    for d in devices:
        key = (d.get("platform") or "other", d.get("version"))
        r = rows.setdefault(key, {"platform": key[0], "version": key[1], "devices": 0, "users": set(), "last_at": None})
        r["devices"] += 1
        if d.get("user"):
            r["users"].add(d["user"])
        if d.get("last_at") and (r["last_at"] is None or d["last_at"] > r["last_at"]):
            r["last_at"] = d["last_at"]

    out = []
    for r in rows.values():
        out.append({
            "platform": r["platform"],
            "version": r["version"],
            "devices": r["devices"],
            "users": len(r["users"]),
            "last_at": r["last_at"].isoformat() + "Z" if r["last_at"] else None,
        })
    order = {"ios": 0, "android": 1, "web": 2}
    out.sort(key=lambda r: (order.get(r["platform"], 9), tuple(-x for x in _version_key(r["version"]))))
    return {
        "days": days,
        "versions": out,
        "note": "기기(앱 설치) 단위, 기간 안 마지막으로 쓴 버전 기준. 사용자 = 로그인해서 쓴 계정 수",
    }

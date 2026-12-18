"""v3.200 — Phase 0 창작 기록 계층 (Creation Record Layer) 핵심 서비스.

요구사항 원문: Phase0_창작기록계층_개발요구사항.md (v1.0)
- 해시 체인 규칙 §5.3 · 부록 B 참고 구현 **그대로** (canonical = RFC 8785 근사:
  sort_keys + separators(",",":") + ensure_ascii=False + UTF-8. 완전한 RFC 8785
  구현(숫자 표기 정규화 등)은 아니지만, 서버가 생성·검증을 모두 수행하므로
  json.dumps 규칙 고정만으로 결정적(deterministic)이다 — 명시 주석).
- seq·server_ts·해시는 전부 서버 부여 (§5.3). 앱은 이벤트 내용만 보낸다.
- append-only: 이 모듈은 events 에 INSERT 만 수행한다. UPDATE/DELETE 권한 회수
  (전용 INSERT/SELECT 계정 분리, §5.4)는 prod 운영 변경이라 **후속 사이클**
  (사용자 승인 필요 — maidol-admin-web 메모 규칙). 코드 관행으로 먼저 지킨다.

커넥션 전략 — 이 모듈은 항상 **직접 asyncpg.connect()** 를 쓴다 (풀 미사용).
이유: 작곡 배경 작업(routes/generate.py `_run_music_generation`)은 자체 이벤트
루프에서 돌아 메인 루프에 묶인 app.database.postgres._pool 을 쓸 수 없다
(루프-로컬 motor 주입과 같은 문제). 이벤트 볼륨(월 생성 ~5건, 곡당 수십 건)
에서 per-call connect 비용은 무시 가능 — 단순함·루프 안전을 택한다.
민감정보 로그 금지: [creation-log] 로그에는 id·seq·해시 앞부분만 남긴다.
"""
import asyncio
import hashlib
import json
import logging
import uuid
from datetime import datetime, timezone

import asyncpg

logger = logging.getLogger(__name__)

GENESIS_HASH = "0" * 64  # 세션 첫 이벤트의 prev_hash (§5.3)

EVENT_TYPES = {
    "SESSION_START", "GEN_REQUEST", "GEN_RESPONSE",
    "LISTEN", "CANDIDATE_SELECT", "LYRIC_EDIT", "FINALIZE",
    # v3.302 [CopyrightLog] 사람의 창작 지시(작사 디렉터 답변·작곡 선택 등) — 실질적·의미 있는 인간 개입 증거
    "DIRECTION",
}
LYRICS_SOURCES = {"ai_draft", "user_edit", "engine_returned"}


# ─── 부록 B 참고 구현 (그대로) ───────────────────────────────────────────────

def canonical(obj) -> bytes:
    """canonical JSON — RFC 8785(JCS) 근사: 키 오름차순·공백 없음·UTF-8.

    부록 B 원문 그대로. 숫자 표기까지 정규화하는 완전한 JCS 는 아니므로
    payload 에는 int/str/bool/null/list/dict 만 넣는다 (float 지양 — duration 은
    ms 정수). 서버가 기록·검증을 모두 수행하므로 이 규칙 고정으로 결정적.
    """
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def sha256_hex(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def event_hash(session_id, seq, etype, actor, server_ts, payload, prev_hash) -> str:
    """event_hash = SHA256(session_id \\n seq \\n type \\n actor \\n server_ts
    \\n payload_hash \\n prev_hash) — §5.3, 구분자 '\\n', 순서 고정."""
    payload_hash = sha256_hex(canonical(payload))
    material = "\n".join([session_id, str(seq), etype, actor, server_ts, payload_hash, prev_hash]).encode("utf-8")
    return sha256_hex(material)


def verify_chain(events):
    """events: seq 오름차순 dict 목록(저장된 event_hash 포함) → (ok, broken_seq)."""
    prev = GENESIS_HASH
    for e in events:
        h = event_hash(e["session_id"], e["seq"], e["type"], e["actor"], e["server_ts"], e["payload"], prev)
        if h != e["event_hash"]:
            return False, e["seq"]
        prev = h
    return True, None


# ─── 서버 유틸 ───────────────────────────────────────────────────────────────

def ts_str(dt: datetime) -> str:
    """server_ts 의 해시용 문자열 표기 — UTC 마이크로초 6자리 고정.

    events.server_ts 는 TIMESTAMPTZ 로 저장되고 PG 는 마이크로초 정밀도를
    보존하므로, 검증 시 저장된 datetime 을 이 함수로 다시 문자열화하면
    기록 시점과 바이트 단위로 동일하다 (밀리초 절삭 금지 — 왕복 손실 방지).
    """
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def user_id_hash(user_id: str) -> str:
    """user_id_hash = SHA256(user_id + 서버 salt) — 원 user_id 는 로그에 넣지 않는다(§4.2).

    salt 는 .env CREATION_LOG_SALT (신설). 미설정이면 jwt_secret 폴백 + 경고 —
    폴백 배포 후 salt 를 나중에 넣으면 기존 세션과 해시가 어긋나므로
    배포 전 .env 설정이 원칙 (오케스트레이터 체크리스트 항목).
    """
    from ..config import settings
    salt = settings.creation_log_salt
    if not salt:
        logger.warning("[creation-log] CREATION_LOG_SALT unset — falling back to jwt_secret (set it before prod)")
        salt = settings.jwt_secret
    return sha256_hex((str(user_id) + salt).encode("utf-8"))


async def _connect() -> asyncpg.Connection:
    """루프-로컬 직접 커넥션 (모듈 docstring 의 커넥션 전략 참조)."""
    from ..config import settings
    return await asyncpg.connect(settings.postgres_dsn)


def _jsonb(obj) -> str:
    """asyncpg 는 codec 미설정 시 JSONB 파라미터로 str 를 기대한다."""
    return json.dumps(obj, ensure_ascii=False)


def _from_jsonb(v):
    if isinstance(v, str):
        return json.loads(v)
    return v


# ─── 스키마 (main.py lifespan 멱등 마이그레이션에서 호출) ────────────────────

async def ensure_schema(conn) -> None:
    """PG `creation_log` 스키마 — sessions·events(§5.4 컬럼 전부, UNIQUE(session_id,seq))
    ·lyrics_versions. CREATE IF NOT EXISTS 멱등 (main.py lifespan 관례).

    ⚠️ 권한 분리(§5.4 — 앱 DB 계정에서 events UPDATE/DELETE 회수, 전용
    INSERT/SELECT 계정)는 prod 운영 변경이라 후속 사이클(사용자 승인 필요).
    Phase 0 코드에서는 이 모듈이 INSERT 외 어떤 변경도 하지 않는 것으로 지킨다.
    """
    await conn.execute("CREATE SCHEMA IF NOT EXISTS creation_log")
    await conn.execute(
        "CREATE TABLE IF NOT EXISTS creation_log.sessions ("
        "session_id UUID PRIMARY KEY, "
        "user_id_hash VARCHAR(64) NOT NULL, "
        "status VARCHAR(12) NOT NULL DEFAULT 'ACTIVE', "  # ACTIVE|FINALIZED|ABANDONED(후속 배치)
        "parent_session_id UUID, "
        "started_at TIMESTAMPTZ NOT NULL DEFAULT now(), "
        "finalized_at TIMESTAMPTZ, "
        "root_hash VARCHAR(64), "
        "final_candidate_id TEXT, "
        "final_lyrics_version_id UUID, "
        "app_version TEXT, "
        "import_blocked BOOLEAN NOT NULL DEFAULT FALSE, "
        "criteria_version TEXT)"  # Phase 1 에서 채움 — 필드만 예약(§4.2)
    )
    await conn.execute(
        "CREATE TABLE IF NOT EXISTS creation_log.events ("
        "event_id UUID PRIMARY KEY, "
        "session_id UUID NOT NULL, "
        "seq INT NOT NULL, "
        "type VARCHAR(20) NOT NULL, "
        "actor VARCHAR(20) NOT NULL, "
        "client_ts TIMESTAMPTZ, "
        "server_ts TIMESTAMPTZ NOT NULL, "
        "target JSONB, "
        "payload JSONB NOT NULL, "
        "payload_hash VARCHAR(64) NOT NULL, "
        "prev_hash VARCHAR(64) NOT NULL, "
        "event_hash VARCHAR(64) NOT NULL, "
        "created_at TIMESTAMPTZ NOT NULL DEFAULT now(), "
        "UNIQUE(session_id, seq))"
    )
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS creation_log_events_session "
        "ON creation_log.events(session_id, seq)"
    )
    await conn.execute(
        "CREATE TABLE IF NOT EXISTS creation_log.lyrics_versions ("
        "lyrics_version_id UUID PRIMARY KEY, "
        "session_id UUID NOT NULL, "
        "prev_version_id UUID, "
        "source VARCHAR(20) NOT NULL, "  # ai_draft|user_edit|engine_returned (§7.3)
        "text TEXT NOT NULL, "
        "origin_summary JSONB, "  # 토큰 origin 태깅은 후속 소급 계산 — 지금은 NULL
        "created_at TIMESTAMPTZ NOT NULL DEFAULT now())"
    )


# ─── 이벤트 append (해시 체인 — seq 서버 부여) ──────────────────────────────

async def _append_on_conn(conn, session_id: str, etype: str, actor: str,
                          payload: dict, target: dict = None,
                          client_ts: datetime = None, event_id: str = None) -> dict:
    """한 커넥션 위에서 이벤트 1건 append. 호출측이 트랜잭션/락을 관리한다.

    전제: 호출 전에 같은 트랜잭션에서 세션 advisory lock 획득(_lock_session).
    반환: {event_id, seq, event_hash, duplicate(bool)}.
    """
    event_id = event_id or str(uuid.uuid4())
    # idempotent — event_id 중복 수신 무시 (§5.5)
    dup = await conn.fetchrow(
        "SELECT seq, event_hash FROM creation_log.events WHERE event_id=$1", event_id
    )
    if dup:
        return {"event_id": event_id, "seq": dup["seq"], "event_hash": dup["event_hash"], "duplicate": True}

    last = await conn.fetchrow(
        "SELECT seq, event_hash FROM creation_log.events "
        "WHERE session_id=$1 ORDER BY seq DESC LIMIT 1",
        session_id,
    )
    seq = (last["seq"] + 1) if last else 1
    prev_hash = last["event_hash"] if last else GENESIS_HASH

    server_dt = datetime.now(timezone.utc)
    server_ts = ts_str(server_dt)
    payload_hash = sha256_hex(canonical(payload))
    ev_hash = event_hash(session_id, seq, etype, actor, server_ts, payload, prev_hash)

    await conn.execute(
        "INSERT INTO creation_log.events "
        "(event_id, session_id, seq, type, actor, client_ts, server_ts, "
        " target, payload, payload_hash, prev_hash, event_hash) "
        "VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12)",
        event_id, session_id, seq, etype, actor, client_ts, server_dt,
        _jsonb(target) if target is not None else None, _jsonb(payload),
        payload_hash, prev_hash, ev_hash,
    )
    logger.info(
        "[creation-log] append session=%s seq=%d type=%s hash=%s..",
        session_id[:8], seq, etype, ev_hash[:12],
    )
    return {"event_id": event_id, "seq": seq, "event_hash": ev_hash, "duplicate": False}


async def _lock_session(conn, session_id: str) -> None:
    """세션당 seq 직렬화 — 트랜잭션 스코프 advisory lock (커밋 시 자동 해제)."""
    await conn.execute(
        "SELECT pg_advisory_xact_lock(hashtext($1), hashtext('creation_log'))",
        session_id,
    )


async def append_event(session_id: str, etype: str, actor: str, payload: dict,
                       target: dict = None, client_ts: datetime = None,
                       event_id: str = None) -> dict:
    """단건 append (자체 커넥션+트랜잭션). 서버 발생 이벤트(GEN_REQUEST 등)용."""
    conn = await _connect()
    try:
        async with conn.transaction():
            await _lock_session(conn, session_id)
            return await _append_on_conn(
                conn, session_id, etype, actor, payload,
                target=target, client_ts=client_ts, event_id=event_id,
            )
    finally:
        await conn.close()


# ─── 세션 생명주기 ───────────────────────────────────────────────────────────

async def create_session(user_id: str, app_version: str = None, platform: str = None,
                         engine_list: list = None, parent_session_id: str = None) -> str:
    """세션 생성 + SESSION_START 기록(§4.2). 반환: session_id.

    import_blocked=false — 실측(§1): 참고 음악 업로드(/generate/upload-reference/,
    v3.91)가 존재하므로 문서 §4.3 의 '반입 경로 없음' 전제가 현재 앱에 성립하지
    않는다. 허위 플래그 금지 — 참고음악 사용 사실은 GEN_REQUEST 의
    request_body(uploadUrl)와 generations doc 의 reference_audio_url 로 남는다.
    """
    session_id = str(uuid.uuid4())
    uid_hash = user_id_hash(user_id)
    engine_list = engine_list or [{"engine": "suno", "model": None}]
    conn = await _connect()
    try:
        async with conn.transaction():
            await conn.execute(
                "INSERT INTO creation_log.sessions "
                "(session_id, user_id_hash, status, parent_session_id, app_version, import_blocked) "
                "VALUES ($1,$2,'ACTIVE',$3,$4,FALSE)",
                session_id, uid_hash, parent_session_id, app_version,
            )
            await _lock_session(conn, session_id)
            await _append_on_conn(
                conn, session_id, "SESSION_START", "server",
                payload={
                    "app_version": app_version,
                    "platform": platform,
                    "engine_list": engine_list,
                    "user_id_hash": uid_hash,
                    "import_blocked": False,
                    "criteria_version": None,
                },
            )
    finally:
        await conn.close()
    logger.info("[creation-log] session created id=%s parent=%s", session_id[:8],
                (parent_session_id or "-")[:8])
    return session_id


async def get_session(session_id: str) -> dict:
    conn = await _connect()
    try:
        row = await conn.fetchrow(
            "SELECT * FROM creation_log.sessions WHERE session_id=$1", session_id
        )
        return dict(row) if row else None
    finally:
        await conn.close()


async def ensure_session(session_id, user_id: str, app_version: str = None,
                         platform: str = None) -> str:
    """생성 요청용 세션 확보 (하위호환 §6 — 문서 §4.4 '세션 없이 생성 거부'의 취지 유지).

    - session_id 가 유효(존재·본인 소유·ACTIVE)하면 그대로 사용.
    - 없거나(구버전 앱) 무효/타인 소유면 서버가 세션 자동 생성.
    - FINALIZED 면 parent_session_id 로 잇는 새 세션 생성(§4.1 재편집 규칙).
    실패 시 예외 — 호출측(generate.py)이 best-effort 로 삼킨다.
    """
    if session_id:
        try:
            sess = await get_session(str(session_id))
        except Exception:
            sess = None
        if sess and sess["user_id_hash"] == user_id_hash(user_id):
            if sess["status"] == "ACTIVE":
                return str(sess["session_id"])
            if sess["status"] == "FINALIZED":
                return await create_session(
                    user_id, app_version=app_version, platform=platform,
                    parent_session_id=str(sess["session_id"]),
                )
        logger.warning("[creation-log] ensure_session: given id invalid/foreign — creating new")
    return await create_session(user_id, app_version=app_version, platform=platform)


async def candidate_exists(session_id: str, candidate_id: str, conn=None) -> bool:
    """§4.4 — candidate_id 가 같은 세션의 GEN_RESPONSE 후보에 존재하는지."""
    own = conn is None
    if own:
        conn = await _connect()
    try:
        rows = await conn.fetch(
            "SELECT payload FROM creation_log.events "
            "WHERE session_id=$1 AND type='GEN_RESPONSE'",
            session_id,
        )
        for r in rows:
            payload = _from_jsonb(r["payload"])
            for c in payload.get("candidates") or []:
                if c.get("candidate_id") == candidate_id:
                    return True
        return False
    finally:
        if own:
            await conn.close()


async def finalize_session(session_id: str, candidate_id: str, audio_sha256: str,
                           lyrics_version_id: str = None, trigger: str = "publish",
                           track_type: str = None, actor: str = "user",
                           client_ts: datetime = None, event_id: str = None,
                           strict_candidate: bool = False, extra_summary: dict = None) -> dict:
    """FINALIZE 이벤트 + 세션 FINALIZED 전이 + root_hash 확정(§4.2·§5.3).

    strict_candidate=True(POST /sessions/{id}/events 경로)면 후보 미존재 시
    ValueError. False(tracks upload-from-generation 훅)면 경고 로그만 남기고
    기록은 진행 — 구버전 앱 호환(완전 검증은 후속, PLAN §4-5).
    반환: {event, root_hash}. 이미 FINALIZED 면 {"already_finalized": True}.
    """
    conn = await _connect()
    try:
        async with conn.transaction():
            await _lock_session(conn, session_id)
            sess = await conn.fetchrow(
                "SELECT status FROM creation_log.sessions WHERE session_id=$1 FOR UPDATE",
                session_id,
            )
            if not sess:
                raise ValueError("session not found")
            if sess["status"] == "FINALIZED":
                logger.warning("[creation-log] finalize skipped — already FINALIZED session=%s", session_id[:8])
                return {"already_finalized": True}

            found = await candidate_exists(session_id, candidate_id, conn=conn)
            if not found:
                msg = f"candidate {candidate_id} not found in session GEN_RESPONSE"
                if strict_candidate:
                    raise ValueError(msg)
                logger.warning("[creation-log] finalize: %s (recording anyway — BC)", msg)

            payload = {
                "candidate_id": candidate_id,
                "audio_sha256": audio_sha256,
                "lyrics_version_id": lyrics_version_id,
                "trigger": trigger,
            }
            if track_type:
                payload["track_type"] = track_type  # v3.200 ②: 발매 트랙 유형 (standard)
            # v3.302 [CopyrightLog] 인간 개입 요약을 확정 이벤트에 봉인(해시 체인 포함 — 사후 변경 불가)
            try:
                payload["human_summary"] = await compute_human_summary(session_id, conn=conn, final_lyrics_version_id=lyrics_version_id)
            except Exception:
                logger.exception("[creation-log] human_summary failed session=%s — finalize continues", session_id[:8])
            # v3.337 [CopyrightLog] 세션 밖 시도(비슷한 가사로 다른 세션에서 작곡을 다시 시도한 이력 등)도 확정 이벤트에 봉인
            if extra_summary:
                payload.setdefault("human_summary", {})
                if isinstance(payload["human_summary"], dict):
                    payload["human_summary"].update(extra_summary)
            ev = await _append_on_conn(
                conn, session_id, "FINALIZE", actor, payload,
                target={"candidate_id": candidate_id, "segment": None, "item": None},
                client_ts=client_ts, event_id=event_id,
            )
            await conn.execute(
                "UPDATE creation_log.sessions SET status='FINALIZED', finalized_at=now(), "
                "root_hash=$2, final_candidate_id=$3, final_lyrics_version_id=$4 "
                "WHERE session_id=$1",
                session_id, ev["event_hash"], candidate_id, lyrics_version_id,
            )
            logger.info(
                "[creation-log] FINALIZED session=%s root=%s.. candidate=%s",
                session_id[:8], ev["event_hash"][:12], candidate_id,
            )
            return {"event": ev, "root_hash": ev["event_hash"]}
    finally:
        await conn.close()


# ─── 가사 버전 (F5 — 이번 슬라이스는 전문 버전 체인만, origin 태깅 후속) ─────

async def commit_lyrics_version(session_id: str, text: str, source: str,
                                prev_version_id: str = None,
                                client_ts: datetime = None) -> dict:
    """가사 버전 전문 저장 + LYRIC_EDIT 이벤트(§7.4).

    diff_hash — 토큰 diff 계산은 후속(소급 가능: 버전 전문 체인 보존됨).
    지금은 (이전 전문, 새 전문) 쌍의 canonical 해시로 결정적 정의:
    sha256(canonical({"prev": prev_text or "", "new": text})).
    origin_summary — 후속 소급 계산: NULL.
    반환: {lyrics_version_id, event}.
    """
    if source not in LYRICS_SOURCES:
        raise ValueError(f"invalid source: {source}")
    lyrics_version_id = str(uuid.uuid4())
    conn = await _connect()
    try:
        async with conn.transaction():
            await _lock_session(conn, session_id)
            prev_text = ""
            if prev_version_id:
                prev = await conn.fetchrow(
                    "SELECT text FROM creation_log.lyrics_versions "
                    "WHERE lyrics_version_id=$1 AND session_id=$2",
                    prev_version_id, session_id,
                )
                if not prev:
                    raise ValueError("prev_version_id not found in session")
                prev_text = prev["text"]
            await conn.execute(
                "INSERT INTO creation_log.lyrics_versions "
                "(lyrics_version_id, session_id, prev_version_id, source, text, origin_summary) "
                "VALUES ($1,$2,$3,$4,$5,NULL)",
                lyrics_version_id, session_id, prev_version_id, source, text,
            )
            diff_hash = sha256_hex(canonical({"prev": prev_text, "new": text}))
            ev = await _append_on_conn(
                conn, session_id, "LYRIC_EDIT",
                "user" if source == "user_edit" else "server",
                payload={
                    "lyrics_version_id": lyrics_version_id,
                    "prev_lyrics_version_id": prev_version_id,
                    "diff_hash": diff_hash,
                    "origin_summary": None,  # 후속 소급 계산 (F5 토큰 태깅)
                    "source": source,
                },
                client_ts=client_ts,
            )
    finally:
        await conn.close()
    logger.info(
        "[creation-log] lyrics version session=%s id=%s source=%s len=%d",
        session_id[:8], lyrics_version_id[:8], source, len(text),
    )
    return {"lyrics_version_id": lyrics_version_id, "event": ev}


async def lyrics_version_exists(session_id: str, lyrics_version_id: str) -> bool:
    conn = await _connect()
    try:
        row = await conn.fetchrow(
            "SELECT 1 FROM creation_log.lyrics_versions "
            "WHERE lyrics_version_id=$1 AND session_id=$2",
            lyrics_version_id, session_id,
        )
        return bool(row)
    finally:
        await conn.close()


# ─── 앱 이벤트 배치 수신 (routes/sessions.py 가 검증 후 호출) ────────────────

async def append_batch(session_id: str, items: list) -> dict:
    """검증 완료된 앱 이벤트 배치를 client_seq 순으로 append (§5.5).

    items: [{event_id, client_seq, type, actor, client_ts, target, payload}]
    (client_seq 오름차순 정렬은 호출측 완료). FINALIZE 는 이 함수가 아니라
    호출측(routes/sessions.py)이 finalize_session 으로 처리한다.
    반환: {accepted, duplicates, last_seq}.
    """
    accepted = duplicates = 0
    last_seq = None
    conn = await _connect()
    try:
        async with conn.transaction():
            await _lock_session(conn, session_id)
            for it in items:
                res = await _append_on_conn(
                    conn, session_id, it["type"], it.get("actor", "user"),
                    it["payload"], target=it.get("target"),
                    client_ts=it.get("client_ts"), event_id=it["event_id"],
                )
                if res["duplicate"]:
                    duplicates += 1
                else:
                    accepted += 1
                    last_seq = res["seq"]
    finally:
        await conn.close()
    return {"accepted": accepted, "duplicates": duplicates, "last_seq": last_seq}


# ─── v3.302 [CopyrightLog] 인간 개입 요약·창작 리포트 ─────────────────────────
# 저작권 판단 기준(의거성·실질적 유사성 / 정당한 권한자의 실질적·의미 있는 개입)에 쓰는 근거를
# 세션 기록에서 결정적으로 산출한다. 정수만 사용(canonical float 지양 — 비율은 0~1000 정수).

def _similarity_permille(a: str, b: str) -> int:
    import difflib
    if not a and not b:
        return 1000
    return int(round(difflib.SequenceMatcher(None, a or "", b or "").ratio() * 1000))


async def compute_human_summary(session_id: str, conn=None, final_lyrics_version_id: str = None) -> dict:
    own = conn is None
    if own:
        conn = await _connect()
    try:
        rows = await conn.fetch(
            "SELECT type, actor, payload FROM creation_log.events WHERE session_id=$1 ORDER BY seq", session_id,
        )
        counts: dict = {}
        stages: dict = {}
        typed = 0
        ref = {"text": False, "audio": False, "link": False, "named_work": False}
        for r in rows:
            counts[r["type"]] = counts.get(r["type"], 0) + 1
            if r["type"] == "DIRECTION":
                pl = _from_jsonb(r["payload"]) or {}
                st = str(pl.get("stage") or "unknown")
                stages[st] = stages.get(st, 0) + 1
                typed += len(pl.get("typed_fields") or [])
                for k, v in (pl.get("reference") or {}).items():
                    if k in ref and v is True:
                        ref[k] = True
        vers = await conn.fetch(
            "SELECT lyrics_version_id, source, text FROM creation_log.lyrics_versions "
            "WHERE session_id=$1 ORDER BY created_at", session_id,
        )
        first_ai = next((v["text"] for v in vers if v["source"] == "ai_draft"), None)
        final = None
        if final_lyrics_version_id:
            final = next((v["text"] for v in vers if v["lyrics_version_id"] == final_lyrics_version_id), None)
        if final is None and vers:
            final = vers[-1]["text"]
        user_edits = sum(1 for v in vers if v["source"] == "user_edit")
        # v3.339 — 엔진별 요청 수(작사·작곡 구분). 구 이벤트(engine 없음)는 작곡(suno)으로 본다
        lyric_reqs = music_reqs = 0
        for r in rows:
            if r["type"] != "GEN_REQUEST":
                continue
            eng = (_from_jsonb(r["payload"]) or {}).get("engine")
            if eng == "lyrics":
                lyric_reqs += 1
            else:
                music_reqs += 1
        sim = _similarity_permille(first_ai, final) if (first_ai is not None and final is not None) else None
        return {
            "directions": counts.get("DIRECTION", 0),
            "direction_stages": stages,
            "typed_answers": typed,
            "lyric_versions": len(vers),
            "lyric_user_edits": user_edits,
            # AI 초안 대비 최종 가사 유사도(‰) — 낮을수록 사람이 많이 고침. 초안 없음(직접 작사)이면 null
            "lyrics_ai_similarity_permille": sim,
            "lyrics_fully_human": first_ai is None and bool(vers),
            "gen_requests": counts.get("GEN_REQUEST", 0),
            "lyric_gen_requests": lyric_reqs,   # v3.339 가사 생성(다시 만들기 포함) 횟수
            "music_gen_requests": music_reqs,   # v3.339 작곡 생성(재생성 포함) 횟수
            "listens": counts.get("LISTEN", 0),
            "candidate_selects": counts.get("CANDIDATE_SELECT", 0),
            "reference": ref,
        }
    finally:
        if own:
            await conn.close()


async def build_report(session_id: str) -> dict:
    """세션 창작 리포트(본인 열람용) — 타임라인·가사 버전·인간 개입 요약·해시 체인 검증."""
    conn = await _connect()
    try:
        sess = await conn.fetchrow("SELECT * FROM creation_log.sessions WHERE session_id=$1", session_id)
        rows = await conn.fetch(
            "SELECT session_id, seq, type, actor, server_ts, payload, event_hash FROM creation_log.events "
            "WHERE session_id=$1 ORDER BY seq", session_id,
        )
        evs = [{
            "session_id": str(r["session_id"]), "seq": r["seq"], "type": r["type"], "actor": r["actor"],
            "server_ts": ts_str(r["server_ts"]), "payload": _from_jsonb(r["payload"]), "event_hash": r["event_hash"],
        } for r in rows]
        ok, broken = verify_chain(evs)
        vers = await conn.fetch(
            "SELECT lyrics_version_id, source, text, created_at FROM creation_log.lyrics_versions "
            "WHERE session_id=$1 ORDER BY created_at", session_id,
        )
        summary = await compute_human_summary(session_id, conn=conn,
                                              final_lyrics_version_id=(sess or {}).get("final_lyrics_version_id") if sess else None)
        def brief(e):
            pl = e["payload"] or {}
            if e["type"] == "DIRECTION":
                return {"stage": pl.get("stage"), "answers": pl.get("answers"), "typed_fields": pl.get("typed_fields"), "reference": pl.get("reference")}
            if e["type"] in ("LISTEN", "CANDIDATE_SELECT"):
                return {"action": pl.get("action")}
            if e["type"] == "LYRIC_EDIT":
                return {"source": pl.get("source"), "lyrics_version_id": pl.get("lyrics_version_id")}
            if e["type"] == "FINALIZE":
                return {k: pl.get(k) for k in ("trigger", "candidate_id", "audio_sha256", "human_summary")}
            if e["type"] == "GEN_REQUEST":
                return {k: pl.get(k) for k in ("engine", "model", "request_hash", "generation_id") if k in pl}
            return {}
        return {
            "session_id": session_id,
            "status": sess["status"] if sess else None,
            "created_at": sess["created_at"].isoformat() if sess and sess.get("created_at") else None,
            "finalized_at": sess["finalized_at"].isoformat() if sess and sess.get("finalized_at") else None,
            "root_hash": sess["root_hash"] if sess else None,
            "chain_ok": ok,
            "chain_broken_seq": broken,
            "human_summary": summary,
            "timeline": [{"seq": e["seq"], "type": e["type"], "actor": e["actor"], "at": e["server_ts"], "detail": brief(e)} for e in evs],
            "lyrics_versions": [{"source": v["source"], "at": v["created_at"].isoformat(), "text": v["text"]} for v in vers],
        }
    finally:
        await conn.close()


# ─── F1 헬퍼 — 엔진 요청 canonical 해시 (is_regeneration_of 판정용) ──────────

# §3.3 — 매 호출마다 달라지거나 재현성과 무관한 필드를 제외하고 해시.
# 현 Suno body 실측: seed 없음, 시각 필드 없음 → callBackUrl 만 제외 대상.
REQUEST_HASH_EXCLUDE = {"callBackUrl"}


def request_body_hash(body: dict) -> str:
    filtered = {k: v for k, v in body.items() if k not in REQUEST_HASH_EXCLUDE}
    return sha256_hex(canonical(filtered))


# ─── v3.337 [CopyrightLog] 비슷한 가사 재시도 집계 — 곡 하나에 '사람이 다시 시도한 횟수'를 묶는다 ─────────
# 같은 사용자의 최근 작곡 요청 중 최종 가사와 비슷한(기본 60% 이상) 가사로 만든 시도를 세션과 무관하게 찾는다.
# (세션 안 재생성은 GEN_REQUEST 로 이미 기록 — 이건 세션을 버리고 다시 시작한 시도까지 포함)
SIMILAR_ATTEMPT_MIN_PERMILLE = 600
SIMILAR_ATTEMPT_LOOKBACK_DAYS = 60
SIMILAR_ATTEMPT_SCAN_LIMIT = 300


async def similar_lyrics_attempts(mongo_db, user_id: str, final_lyrics: str, final_generation_id: str) -> dict:
    """반환 {similar_lyrics_attempts: n, similar_attempt_sessions: m, similar_attempts: [{generation_id, session_id, similarity_permille, at, status}]}.
    final_generation_id 자신은 제외. 가사가 비었으면 빈 결과."""
    from datetime import timedelta as _td
    text = (final_lyrics or "").strip()
    if not text or not user_id:
        return {"similar_lyrics_attempts": 0, "similar_attempt_sessions": 0, "similar_attempts": []}
    since = datetime.now(timezone.utc).replace(tzinfo=None) - _td(days=SIMILAR_ATTEMPT_LOOKBACK_DAYS)
    cur = mongo_db.generations.find(
        {"user_id": user_id, "created_at": {"$gte": since}},
        {"lyrics": 1, "session_id": 1, "created_at": 1, "status": 1},
    ).sort("created_at", -1).limit(SIMILAR_ATTEMPT_SCAN_LIMIT)
    items = []
    async for g in cur:
        gid = str(g.get("_id"))
        if gid == str(final_generation_id):
            continue
        lyr = (g.get("lyrics") or "").strip()
        if not lyr:
            continue
        sim = _similarity_permille(lyr, text)
        if sim >= SIMILAR_ATTEMPT_MIN_PERMILLE:
            at = g.get("created_at")
            items.append({
                "generation_id": gid,
                "session_id": str(g.get("session_id")) if g.get("session_id") else None,
                "similarity_permille": sim,
                "at": at.isoformat() if hasattr(at, "isoformat") else None,
                "status": g.get("status"),
            })
    items.sort(key=lambda x: x["at"] or "")
    sessions = {i["session_id"] for i in items if i["session_id"]}
    return {
        "similar_lyrics_attempts": len(items),
        "similar_attempt_sessions": len(sessions),
        "similar_attempts": items[:50],
    }


async def count_engine_requests(session_id: str, engine: str) -> int:
    """v3.339 — 세션 안의 엔진별 GEN_REQUEST 수(작사 '몇 번째 시도' 표기용)."""
    conn = await _connect()
    try:
        return int(await conn.fetchval(
            "SELECT count(*) FROM creation_log.events WHERE session_id=$1 AND type='GEN_REQUEST' AND payload->>'engine'=$2",
            session_id, engine,
        ) or 0)
    finally:
        await conn.close()

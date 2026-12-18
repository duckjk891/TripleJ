"""v3.360 [Governance] 창작 기록(creation_log) 추가 전용 보호 — DB 트리거(대표 10-14 승인).

저작권 등록 근거인 창작 기록은 쓰기만 허용한다. 관리자(슈퍼유저) 계정으로도 고치거나 지울 수 없게 트리거로 막는다.
- events·lyrics_versions: UPDATE·DELETE·TRUNCATE 금지
- sessions: DELETE·TRUNCATE 금지, 발매 확정(FINALIZED)된 세션은 UPDATE 금지(진행 중 세션의 확정 기록만 허용)
기동 시 멱등 적용(CREATE OR REPLACE + DROP/CREATE TRIGGER). 해제는 DROP TRIGGER 로만 가능(운영 승인 필요 작업).
"""
GUARD_SQL = [
    """
    CREATE OR REPLACE FUNCTION creation_log.append_only_guard() RETURNS trigger LANGUAGE plpgsql AS $fn$
    BEGIN
      IF TG_TABLE_NAME = 'sessions' AND TG_OP = 'UPDATE' THEN
        IF OLD.status = 'FINALIZED' THEN
          RAISE EXCEPTION 'creation_log.sessions % is FINALIZED (append-only)', OLD.session_id;
        END IF;
        RETURN NEW;
      END IF;
      RAISE EXCEPTION 'creation_log.% is append-only (% blocked)', TG_TABLE_NAME, TG_OP;
    END
    $fn$
    """,
]
for _t in ("events", "lyrics_versions", "sessions"):
    GUARD_SQL += [
        f"DROP TRIGGER IF EXISTS {_t}_append_only_row ON creation_log.{_t}",
        f"CREATE TRIGGER {_t}_append_only_row BEFORE UPDATE OR DELETE ON creation_log.{_t} "
        f"FOR EACH ROW EXECUTE FUNCTION creation_log.append_only_guard()",
        f"DROP TRIGGER IF EXISTS {_t}_append_only_truncate ON creation_log.{_t}",
        f"CREATE TRIGGER {_t}_append_only_truncate BEFORE TRUNCATE ON creation_log.{_t} "
        f"FOR EACH STATEMENT EXECUTE FUNCTION creation_log.append_only_guard()",
    ]


async def ensure_guard(conn) -> None:
    async with conn.transaction():
        for sql in GUARD_SQL:
            await conn.execute(sql)

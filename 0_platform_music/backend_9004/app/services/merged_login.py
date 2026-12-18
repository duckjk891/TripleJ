"""v3.352 1인 1계정 통합 — 통합되어 사라진 계정(S)으로 로그인하면 남긴 계정(T)으로 연결.

통합 자체(services/account_merge.py·/api/identity/merge/*)는 외부 연동 세션 담당. 여기는 로그인 연결만:
  - users.account_status='merged', merged_into=T, merged_email_hash=sha256(lower(trim(원래 이메일)))
  - 소셜: (provider, provider_user_id) 로 찾은 행이 merged 면 merged_into 를 따라간다(최대 3단계).
  - 이메일: 원래 이메일로 활성 계정이 없으면 merged_email_hash 로 S 를 찾아 S 비밀번호 확인 후 T 로.
로그 규칙: id 앞 8자만, 이메일 원문·해시 미기록.
"""
import hashlib
import logging

logger = logging.getLogger(__name__)

MAX_HOPS = 3
MERGED_NOTICE = "이전에 쓰시던 계정은 본인확인으로 이 계정과 하나로 합쳐졌어요. 이제 이 계정으로 이용해 주세요."


def merged_email_hash(email: str) -> str:
    return hashlib.sha256((email or "").strip().lower().encode()).hexdigest()


async def follow_merged(conn, start_id):
    """merged 사슬을 따라 활성 계정 id 를 돌려준다. 끊겼거나 비활성이면 None."""
    cur = start_id
    for hop in range(MAX_HOPS + 1):
        row = await conn.fetchrow("SELECT id, account_status, merged_into FROM users WHERE id = $1", cur)
        if not row:
            logger.warning("[merge-login] chain broken at hop=%d id=%s", hop, str(cur)[:8])
            return None
        status = row["account_status"] or "active"
        if status == "merged":
            if not row["merged_into"]:
                logger.warning("[merge-login] merged without target id=%s", str(cur)[:8])
                return None
            cur = row["merged_into"]
            continue
        if status == "active":
            if hop:
                logger.info("[merge-login] followed start=%s target=%s hops=%d", str(start_id)[:8], str(row["id"])[:8], hop)
            return row["id"]
        logger.info("[merge-login] target not active id=%s status=%s", str(row["id"])[:8], status)
        return None
    logger.warning("[merge-login] too many hops start=%s", str(start_id)[:8])
    return None


async def find_merged_email_account(conn, email: str):
    """원래 이메일로 통합된 S 행(id, password_hash, merged_into) — 컬럼 미존재 등 실패는 None."""
    try:
        return await conn.fetchrow(
            """SELECT id, password_hash, merged_into FROM users
               WHERE account_status = 'merged' AND merged_email_hash = $1
               ORDER BY merged_at DESC NULLS LAST LIMIT 1""",
            merged_email_hash(email),
        )
    except Exception as e:  # noqa: BLE001
        logger.warning("[merge-login] email lookup failed err=%s", type(e).__name__)
        return None


async def resolve_merged_row(conn, row, select_cols: str):
    """소셜 로그인으로 찾은 행이 merged 면 남긴 계정(T) 행으로 바꿔 돌려준다. 못 따라가면 None(호출부가 오류 처리).
    merged 가 아니면 row 그대로."""
    if not row or (row["account_status"] or "") != "merged":
        return row
    try:
        s_into = await conn.fetchval("SELECT merged_into FROM users WHERE id = $1", row["id"])
        t_id = await follow_merged(conn, s_into) if s_into else None
    except Exception as e:  # noqa: BLE001
        logger.warning("[merge-login] resolve failed id=%s err=%s", str(row["id"])[:8], type(e).__name__)
        return None
    if not t_id:
        return None
    logger.info("[merge-login] social followed s=%s t=%s", str(row["id"])[:8], str(t_id)[:8])
    return await conn.fetchrow(f"SELECT {select_cols} FROM users WHERE id = $1", t_id)

"""v3.408 [SignupRewards] 가입 별을 본인확인 완료 때 지급 + 같은 사람(CI) 1회 — 대표 확정 2026-10-23.

배경: 가입 ⭐50(signup_bonus)·가입 이벤트 ⭐50(beta_signup_bonus)·추천 ⭐50×2(referral_inviter/joiner)가
휴대폰 본인확인 전에 지급돼, 한 사람이 계정을 여러 개 만들어 별을 모을 수 있었다.

규칙:
  · 가입 순간(이메일·구글·카카오·네이버·애플·구글 네이티브)에는 지급하지 않고 보류 문서만 남긴다
    (Mongo signup_reward_pending, user_id 유일). 가입 이벤트 대상 여부는 '가입 시각' 기준으로 계산해 둔다.
  · 본인확인 성공 순간(routes/identity._apply_result · 계정 통합 완료) claim_on_verify() 가
    Mongo signup_reward_claims(ci_hash 유일)에 먼저 넣는다 → 성공한 계정만 보류 보상 + 인증 보너스 ⭐30 지급.
    같은 CI 가 이미 있으면(같은 사람의 다른 계정·탈퇴 후 재가입) 아무것도 주지 않는다.
  · 지급 액션 이름·멱등 키(credit_points 의 action/ref/day)는 종전과 똑같다 → 별 내역·통계·앱 안내 그대로.
  · 가입 시점에 보류 문서가 없는 기존 회원은 종전대로(이미 받음). 단 인증 보너스는 CI 1회 규칙을 따른다.

스위치: SIGNUP_REWARDS_ON_IDENTITY(코드 기본 True, .env 로 덮어쓰기 — 재기동 반영).
  꺼짐 → 종전 동작(가입 즉시 지급 · 인증 보너스 계정마다 1회). 꺼진 뒤 본인확인하는 보류 계정은 보류분도 지급.
  본인확인 공급자가 꺼져 있으면(IDENTITY_VERIFY_PROVIDER 미설정) 받을 길이 없으므로 자동으로 종전 동작.

로그: [SignupRewards] 접두어, 사용자 앞 8자, CI·해시 값 금지.
"""
from __future__ import annotations

import logging
import os
import uuid
from datetime import datetime, timezone
from typing import Optional

from pymongo.errors import DuplicateKeyError

from ..database.mongodb import get_mongo
from .points_service import credit_points

logger = logging.getLogger(__name__)

SIGNUP_REWARDS_ON_IDENTITY = True  # 코드 기본값 — False 면 종전(가입 즉시) 동작
PENDING = "signup_reward_pending"
CLAIMS = "signup_reward_claims"

SIGNUP_BONUS = 50
REFERRAL_BONUS = 50
VERIFY_BONUS = 30

_GONE_STATUSES = ("withdrawn", "merged", "deleted")
_indexes_ready = False


def _u8(v) -> str:
    return str(v)[:8] if v else "-"


def enabled() -> bool:
    raw = os.getenv("SIGNUP_REWARDS_ON_IDENTITY")
    on = SIGNUP_REWARDS_ON_IDENTITY if raw is None or not raw.strip() else raw.strip().lower() in ("1", "true", "yes", "on")
    if not on:
        return False
    try:
        from . import identity_verify as iv
        if not iv.enabled():
            return False
    except Exception:  # noqa: BLE001 — 판단 불가 = 스위치 값 그대로
        pass
    return True


async def ensure_indexes() -> None:
    global _indexes_ready
    if _indexes_ready:
        return
    mongo = get_mongo()
    await mongo[PENDING].create_index("user_id", unique=True)
    await mongo[CLAIMS].create_index("ci_hash", unique=True)
    await mongo[CLAIMS].create_index("user_id")
    _indexes_ready = True


async def _credit(user_id: str, action: str, amount: int, ref: str) -> bool:
    try:
        return bool(await credit_points(user_id, action, amount, ref=ref, day="-"))
    except Exception:  # noqa: BLE001 — best-effort(종전과 같음)
        logger.exception("[SignupRewards] credit failed user=%s action=%s", _u8(user_id), action)
        return False


def _beta_amount() -> int:
    from ..routes.auth import BETA_SIGNUP_BONUS_AMOUNT
    return int(BETA_SIGNUP_BONUS_AMOUNT)


# ── 가입 순간 ────────────────────────────────────────────────────────────────

async def _grant_immediate(user_id: str, source: str, referrer_id: Optional[str]) -> None:
    """종전 동작(스위치 꺼짐) — 가입 즉시 가입 ⭐50 + 이벤트 ⭐50 + 추천 ⭐50×2."""
    from ..routes.auth import grant_beta_signup_bonus
    if await _credit(user_id, "signup_bonus", SIGNUP_BONUS, "-"):
        logger.info("[star-econ] signup_bonus +50 user=%s provider=%s", _u8(user_id), source)
    await grant_beta_signup_bonus(user_id, source=source)
    if referrer_id and referrer_id != user_id:
        await _credit(referrer_id, "referral_inviter", REFERRAL_BONUS, user_id)
        await _credit(user_id, "referral_joiner", REFERRAL_BONUS, referrer_id)
        logger.info("[referral] reward inviter=%s joiner=%s src=%s", _u8(referrer_id), _u8(user_id), source)


async def record_signup(user_id: str, source: str, referrer_id: Optional[str] = None) -> dict:
    """가입 경로 공통 — 스위치 켜짐: 보류 문서만(지급 없음), 꺼짐: 종전처럼 즉시 지급. 절대 raise 안 함."""
    user_id = str(user_id)
    referrer_id = str(referrer_id) if referrer_id else None
    if referrer_id == user_id:
        referrer_id = None
    if not enabled():
        try:
            await _grant_immediate(user_id, source, referrer_id)
        except Exception:  # noqa: BLE001
            logger.exception("[SignupRewards] immediate failed user=%s src=%s", _u8(user_id), source)
        return {"mode": "immediate"}
    try:
        from ..routes.auth import _beta_signup_bonus_active
        beta = bool(_beta_signup_bonus_active())
        await ensure_indexes()
        now = datetime.now(timezone.utc)
        try:
            await get_mongo()[PENDING].update_one(
                {"user_id": user_id},
                {"$setOnInsert": {"user_id": user_id, "source": source, "referrer_id": referrer_id,
                                  "signed_up_at": now, "beta_eligible": beta, "status": "pending"}},
                upsert=True,
            )
        except DuplicateKeyError:
            pass  # 동시 요청 — 이미 기록됨
        logger.info("[SignupRewards] pending user=%s src=%s beta=%s referral=%s",
                    _u8(user_id), source, beta, bool(referrer_id))
        return {"mode": "pending", "beta_eligible": beta}
    except Exception:  # noqa: BLE001 — 가입 흐름은 계속
        logger.exception("[SignupRewards] pending write failed user=%s src=%s", _u8(user_id), source)
        return {"mode": "error"}


# ── 본인확인 순간 ────────────────────────────────────────────────────────────

async def _inviter_ok(conn, referrer_id: str, ci_hash: Optional[str]) -> Optional[str]:
    """추천인 보상 가능 여부 — None 이면 가능, 아니면 건너뛴 이유."""
    try:
        r = await conn.fetchrow("SELECT account_status, ci_hash FROM users WHERE id = $1", uuid.UUID(str(referrer_id)))
    except Exception:  # noqa: BLE001
        logger.exception("[SignupRewards] inviter lookup failed inviter=%s", _u8(referrer_id))
        return "lookup_error"
    if not r:
        return "inviter_missing"
    if (r["account_status"] or "active") in _GONE_STATUSES:
        return "inviter_gone"
    if ci_hash and r["ci_hash"] and r["ci_hash"] == ci_hash:
        return "same_ci"
    return None


async def _grant_pending(conn, user_id: str, pending: dict, ci_hash: Optional[str]) -> dict:
    granted: dict = {}
    if await _credit(user_id, "signup_bonus", SIGNUP_BONUS, "-"):
        granted["signup_bonus"] = SIGNUP_BONUS
    if pending.get("beta_eligible"):
        amt = _beta_amount()
        if await _credit(user_id, "beta_signup_bonus", amt, "-"):
            granted["beta_signup_bonus"] = amt
    ref = pending.get("referrer_id")
    if ref and ref != user_id:
        why = await _inviter_ok(conn, ref, ci_hash)
        if why is None:
            if await _credit(ref, "referral_inviter", REFERRAL_BONUS, user_id):
                granted["referral_inviter"] = REFERRAL_BONUS  # 추천인에게 지급(합계에는 넣지 않음)
        else:
            logger.info("[SignupRewards] inviter skip user=%s inviter=%s why=%s", _u8(user_id), _u8(ref), why)
        if await _credit(user_id, "referral_joiner", REFERRAL_BONUS, ref):
            granted["referral_joiner"] = REFERRAL_BONUS
    return granted


def _summary(granted: dict, skipped: Optional[str] = None) -> dict:
    mine = {k: v for k, v in granted.items() if k != "referral_inviter"}
    return {"granted": mine, "total": sum(mine.values()), "skipped": skipped}


async def _mark_pending(user_id: str, status: str) -> None:
    try:
        await get_mongo()[PENDING].update_one(
            {"user_id": user_id, "status": "pending"},
            {"$set": {"status": status, "updated_at": datetime.now(timezone.utc)}},
        )
    except Exception:  # noqa: BLE001
        logger.exception("[SignupRewards] pending mark failed user=%s status=%s", _u8(user_id), status)


async def claim_on_verify(conn, user_id, ci_hash: Optional[str], rid: Optional[str] = None,
                          context: str = "identity") -> dict:
    """본인확인 성공 직후 — 같은 CI 1회만 보류 보상 + 인증 보너스 지급. 절대 raise 안 함.

    반환: {"granted": {action: amount(본인 몫)}, "total": int, "skipped": None|"dup_ci"|"no_ci"|"error"}
    """
    uid = str(user_id)
    try:
        mongo = get_mongo()
        if not enabled():
            # 종전 동작 — 인증 보너스 계정마다 1회 + 스위치 켜졌던 동안 남은 보류분
            granted: dict = {}
            if await _credit(uid, "verify_bonus", VERIFY_BONUS, "-"):
                granted["verify_bonus"] = VERIFY_BONUS
            pending = await mongo[PENDING].find_one({"user_id": uid, "status": "pending"})
            if pending:
                granted.update(await _grant_pending(conn, uid, pending, ci_hash))
                await _mark_pending(uid, "granted")
            logger.info("[SignupRewards] switch_off verify user=%s ctx=%s items=%s", _u8(uid), context, sorted(granted))
            return _summary(granted)
        if not ci_hash:
            logger.warning("[SignupRewards] no_ci user=%s ctx=%s — 보류 유지", _u8(uid), context)
            return _summary({}, "no_ci")
        await ensure_indexes()
        now = datetime.now(timezone.utc)
        try:
            await mongo[CLAIMS].insert_one({"ci_hash": ci_hash, "user_id": uid, "claimed_at": now,
                                            "source": context, "rid": rid, "granted": {}})
        except DuplicateKeyError:
            owner = await mongo[CLAIMS].find_one({"ci_hash": ci_hash}, {"user_id": 1})
            if not owner or owner.get("user_id") != uid:
                logger.info("[SignupRewards] skip dup_ci user=%s owner=%s ctx=%s",
                            _u8(uid), _u8((owner or {}).get("user_id")), context)
                await _mark_pending(uid, "skipped_dup_ci")
                return _summary({}, "dup_ci")
            # 같은 계정이 이미 가진 CI — 중단됐던 지급 이어서(credit_points 멱등이라 중복 없음)
        granted = {}
        if await _credit(uid, "verify_bonus", VERIFY_BONUS, "-"):
            granted["verify_bonus"] = VERIFY_BONUS
        pending = await mongo[PENDING].find_one({"user_id": uid, "status": "pending"})
        if pending:
            granted.update(await _grant_pending(conn, uid, pending, ci_hash))
            await _mark_pending(uid, "granted")
        if granted:
            await mongo[CLAIMS].update_one(
                {"ci_hash": ci_hash},
                {"$set": {**{f"granted.{k}": v for k, v in granted.items()}, "rid": rid, "updated_at": now}},
            )
        out = _summary(granted)
        logger.info("[SignupRewards] granted user=%s ctx=%s items=%s total=%d pending=%s",
                    _u8(uid), context, sorted(granted), out["total"], bool(pending))
        return out
    except Exception:  # noqa: BLE001 — 본인확인 반영은 막지 않는다
        logger.exception("[SignupRewards] claim failed user=%s ctx=%s", _u8(uid), context)
        return _summary({}, "error")


async def ensure_claim_owner(user_id, ci_hash: Optional[str]) -> None:
    """이미 본인확인을 마친 계정의 CI 를 claims 에 등록(없을 때만) — 통합 후보 감지 시 호출.
    (배포 전 인증자·백필 누락분 방어: 통합 후 남는 계정이 같은 사람 보상을 다시 받지 않게)"""
    if not ci_hash or not enabled():
        return
    try:
        await ensure_indexes()
        await get_mongo()[CLAIMS].update_one(
            {"ci_hash": ci_hash},
            {"$setOnInsert": {"ci_hash": ci_hash, "user_id": str(user_id), "claimed_at": datetime.now(timezone.utc),
                              "source": "existing_verified", "rid": None, "granted": {}}},
            upsert=True,
        )
    except DuplicateKeyError:
        pass
    except Exception:  # noqa: BLE001
        logger.exception("[SignupRewards] ensure owner failed user=%s", _u8(user_id))


async def on_merge_done(conn, target, source, ci_hash: Optional[str], rid: Optional[str] = None) -> dict:
    """계정 통합(run_merge) 보너스 단계 — 남기지 않는 계정(S)의 보류분은 닫고, 남는 계정(T)은 CI 1회 규칙으로."""
    t, s = str(target), str(source)
    if enabled():
        try:
            await _mark_pending(s, "merged")
        except Exception:  # noqa: BLE001
            pass
    return await claim_on_verify(conn, t, ci_hash, rid=rid, context="merge")


async def rewards_for_rid(user_id, rid: str) -> Optional[dict]:
    """/api/identity/result 용 — 이번 본인확인으로 받은 별(본인 몫). 없으면 None."""
    if not rid:
        return None
    try:
        doc = await get_mongo()[CLAIMS].find_one({"user_id": str(user_id), "rid": rid}, {"granted": 1})
    except Exception:  # noqa: BLE001
        return None
    if not doc:
        return None
    mine = {k: int(v) for k, v in (doc.get("granted") or {}).items() if k != "referral_inviter"}
    return {"granted": mine, "total": sum(mine.values())}

"""[GoogleNative] v3.385 안드로이드 앱 구글 로그인 — 시스템 계정 선택창(Credential Manager) 방식.

배경(10-21 대표 갤럭시 실측): 브라우저(Custom Tab) 계정 선택 화면에서 이메일 글씨를 누르면 갤럭시가
메일 주소로 해석해 Gmail 새 메일 창이 열리고 로그인이 진행되지 않았다. 안드로이드만 시스템 계정창으로 바꾼다
(아이폰·웹은 기존 /api/auth/oauth/google/login 그대로, 앱은 실패 시 그 브라우저 방식으로 자동 폴백).

흐름(안드로이드 앱):
  Credential Manager(GetSignInWithGoogleOption, serverClientId=웹 OAuth 클라이언트 ID) → id_token
  → POST /api/auth/google/native {id_token, nonce?, ref?}
  ① id_token 검증: 구글 공개키 RS256 서명 · aud=웹 클라이언트 ID(settings.google_client_id) · iss · exp · nonce(보낸 경우)
  ② 계정: oauth.py _resolve_account('google', sub, …) — sub 는 웹 OAuth 의 v2 userinfo `id` 와 같은 값이라
     기존 구글 회원은 같은 계정으로 이어진다. 이메일은 email_verified 일 때만 기존 계정 연동에 쓴다.
  ③ 통합 계정(merged)·이용 중지(suspended)·신규 가입 보상은 웹 OAuth 콜백과 같은 경로(apply_social_signup)
  ④ JWT 발급 → {"token": ..., "action": ...} (앱은 loginWithToken)

로그 규칙: 토큰·이메일 원문 금지(uid 마스킹·id 앞 8자만).
"""
from __future__ import annotations

import logging
from typing import Optional

import jwt
from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from ..config import settings
from ..database.postgres import get_pg
from ..services import oauth_service
from ..services.merged_login import resolve_merged_row
from ..services.referral_service import normalize_code
from .auth import _create_token, _save_session
from .oauth import SELECT_COLS, _mask_uid, _resolve_account, apply_social_signup

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/auth/google")

GOOGLE_ISSUERS = ("https://accounts.google.com", "accounts.google.com")
GOOGLE_KEYS_URL = "https://www.googleapis.com/oauth2/v3/certs"
PROVIDER = "google"
INVALID_MSG = "구글 로그인 확인에 실패했어요. 다시 시도해 주세요."

_jwks_client: Optional[jwt.PyJWKClient] = None


def _jwks() -> jwt.PyJWKClient:
    global _jwks_client
    if _jwks_client is None:
        _jwks_client = jwt.PyJWKClient(GOOGLE_KEYS_URL, cache_keys=True, lifespan=3600, timeout=10)
    return _jwks_client


def web_client_id() -> str:
    return (settings.google_client_id or "").strip()


def verify_google_id_token(token: str, *, jwks: Optional[jwt.PyJWKClient] = None, nonce: Optional[str] = None) -> dict:
    """구글 id_token(JWT) 검증 → claims. 실패 시 jwt.PyJWTError 계열 예외(nonce 불일치는 InvalidTokenError)."""
    key = (jwks or _jwks()).get_signing_key_from_jwt(token).key
    claims = jwt.decode(token, key, algorithms=["RS256"], audience=web_client_id(), issuer=GOOGLE_ISSUERS,
                        leeway=60, options={"require": ["sub", "iss", "aud", "exp", "iat"]})
    if nonce and claims.get("nonce") != nonce:
        raise jwt.InvalidTokenError("nonce mismatch")
    return claims


class GoogleNativeBody(BaseModel):
    id_token: str
    nonce: Optional[str] = None
    ref: Optional[str] = None


@router.post("/native")
async def google_native_login(body: GoogleNativeBody, conn=Depends(get_pg)):
    if not web_client_id():
        logger.warning("[GoogleNative] not_configured")
        return JSONResponse(status_code=503, content={"error": "구글 로그인을 지금 사용할 수 없어요.", "code": "not_configured"})
    try:
        claims = verify_google_id_token(body.id_token, nonce=(body.nonce or "").strip() or None)
    except Exception as e:
        logger.warning("[GoogleNative] id_token 검증 실패 type=%s", type(e).__name__)
        return JSONResponse(status_code=401, content={"error": INVALID_MSG, "code": "invalid_token"})

    # 구글은 email_verified 를 True(또는 "true")로 준다 — 확인된 이메일만 기존 계정 연동에 쓴다.
    ev = claims.get("email_verified")
    verified = ev is True or str(ev).lower() == "true"
    # 웹 OAuth 와 같은 정규화(v2 userinfo id == OIDC sub)
    profile = oauth_service.normalize_profile(PROVIDER, {
        "id": claims.get("sub"),
        "email": claims.get("email") if verified else None,
        "name": claims.get("name"),
        "picture": claims.get("picture"),
    })
    uid = profile["provider_user_id"]
    ref_code = "".join(ch for ch in normalize_code(body.ref) if ch.isalnum())[:12] if body.ref else ""

    try:
        action, row = await _resolve_account(conn, PROVIDER, uid, profile.get("email"), profile.get("nickname"), profile.get("profile_image"))
    except Exception:
        logger.exception("[GoogleNative] 계정 처리 오류 uid=%s", _mask_uid(uid))
        return JSONResponse(status_code=500, content={"error": "로그인 처리 중 오류가 발생했어요."})

    # v3.352 1인 1계정 — 통합된 계정(S)의 구글로 로그인하면 남긴 계정(T)으로
    if row["account_status"] == "merged":
        s_id = str(row["id"])[:8]
        row = await resolve_merged_row(conn, row, SELECT_COLS)
        if not row:
            logger.warning("[GoogleNative] merged_unresolved user=%s", s_id)
            return JSONResponse(status_code=409, content={"error": "합쳐진 계정을 찾지 못했어요. 고객센터로 문의해 주세요.", "code": "account_merge_error"})
        logger.info("[GoogleNative] merged_follow s=%s t=%s", s_id, str(row["id"])[:8])
        action = "login"

    # v3.233 — 보호자 동의 철회 계정은 소셜 로그인도 차단
    if row["account_status"] == "suspended":
        logger.info("[GoogleNative] blocked_suspended user=%s", str(row["id"])[:8])
        return JSONResponse(status_code=403, content={"error": "account_suspended"})

    if action == "signup":
        await apply_social_signup(conn, row, PROVIDER, ref_code)

    user_id = str(row["id"])
    role = row["role"] or "user"
    try:
        token = _create_token(user_id, row["email"], row["nickname"], role)
        await _save_session(user_id, row["email"], row["nickname"], row["profile_image"], role=role)
    except Exception:
        logger.exception("[GoogleNative] token 발급 오류 user=%s", user_id[:8])
        return JSONResponse(status_code=500, content={"error": "로그인 처리 중 오류가 발생했어요."})

    logger.info("[GoogleNative] action=%s uid=%s user_id=%s email_verified=%s ref=%s",
                action, _mask_uid(uid), user_id[:8], verified, ref_code or "-")
    return {"token": token, "action": action}

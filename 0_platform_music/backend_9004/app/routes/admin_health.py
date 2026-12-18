"""
v3.217 [HealthCheck] — 외부 API 헬스체크 관리자 라우트.

엔드포인트 (prefix /api/admin/health, 관리자 인증):
  GET /external?force=  — 외부 API·내부 인프라 상태 일람.

정책 (PLAN v3.217 ⑥ 확정 스펙):
  - active  = 무과금이 확실한 엔드포인트만 실호출 프로브 (suno 크레딧 GET 실증,
              openai/anthropic/gemini/xai models list, replicate account,
              S3 head_bucket, SES get_account) + 내부(PG/Mongo/Redis/ES —
              main.py /api/ready 체크 로직과 동일 원리).
  - passive = 무과금 헬스 엔드포인트 불확실 5종(kling·kits·fal/seedance·
              sync labs·rekognition) — 키 설정 여부 + 최근 24h 실사용
              성공/실패 카운트(집계 원천 있는 것만) + voice validate 실패
              카운트(⑤ 연동, voice_clones).
  - 결과는 Redis 10분 캐시 (force=true 강제 갱신) — admin_web 60s 폴링이
    와도 실제 프로브는 10분에 1회.
  - **API 키·시크릿 원문은 코드·로그·응답 어디에도 싣지 않는다** — 키 이름만.
    프로브 실패 detail 도 상태코드·예외 클래스명 수준으로 제한.

응답 shape: {"checked_at", "cached", "results": [
  {service, tier(active|passive), status(ok|fail|unknown), latency_ms, detail, checked_at}
]}
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Optional

import httpx
from fastapi import APIRouter, Depends, Query

from ..auth import get_admin_user
from ..config import settings
from ..database.mongodb import get_mongo
from ..database.redis import get_redis

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/admin/health", tags=["admin-health"])

PROBE_TIMEOUT_S = 8.0
CACHE_KEY = "admin:health:external:v1"
CACHE_TTL_S = 600  # 10분
PASSIVE_WINDOW_H = 24


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _result(
    service: str,
    tier: str,
    status: str,
    latency_ms: Optional[int] = None,
    detail: str = "",
) -> dict:
    return {
        "service": service,
        "tier": tier,
        "status": status,
        "latency_ms": latency_ms,
        "detail": detail,
        "checked_at": _now_iso(),
    }


def _err_detail(e: BaseException) -> str:
    """예외 → 안전한 요약 (키·URL 원문 미포함)."""
    if isinstance(e, asyncio.TimeoutError):
        return f"timeout {PROBE_TIMEOUT_S:.0f}s"
    if isinstance(e, httpx.HTTPStatusError):
        return f"http {e.response.status_code}"
    return type(e).__name__


# ── active probes (무과금 확실 엔드포인트만) ────────────────────────────────


async def _http_get(url: str, headers: dict) -> httpx.Response:
    async with httpx.AsyncClient(timeout=PROBE_TIMEOUT_S) as client:
        resp = await client.get(url, headers=headers)
    resp.raise_for_status()
    return resp


async def _probe_suno() -> dict:
    """GET /api/v1/generate/credit — 무과금 실증(잔여 크레딧 표시 겸용)."""
    if not settings.suno_api_key:
        return _result("suno", "active", "unknown", detail="키 미설정(SUNO_API_KEY)")
    t0 = time.monotonic()
    resp = await _http_get(
        f"{settings.suno_api_url.rstrip('/')}/api/v1/generate/credit",
        {"Authorization": f"Bearer {settings.suno_api_key}"},
    )
    ms = int((time.monotonic() - t0) * 1000)
    body = resp.json()
    if body.get("code") != 200:
        return _result("suno", "active", "fail", ms, f"code={body.get('code')}")
    return _result("suno", "active", "ok", ms, f"크레딧 {body.get('data')}")


async def _probe_openai() -> dict:
    # v3.428: OPENAI_PROVIDER=azure 면 Azure 리소스(v1 /models)를 점검한다. 키는 헤더로만.
    from ..services.ai_providers import openai_provider
    if openai_provider() == "azure":
        if not (settings.azure_openai_endpoint and settings.azure_openai_api_key):
            return _result("openai", "active", "unknown", detail="키 미설정(AZURE_OPENAI_ENDPOINT/API_KEY)")
        t0 = time.monotonic()
        resp = await _http_get(
            settings.azure_openai_endpoint.rstrip("/") + "/openai/v1/models",
            {"api-key": settings.azure_openai_api_key},
        )
        ms = int((time.monotonic() - t0) * 1000)
        n = len((resp.json() or {}).get("data") or [])
        return _result("openai", "active", "ok", ms, f"azure models {n}")
    if not settings.openai_api_key:
        return _result("openai", "active", "unknown", detail="키 미설정(OPENAI_API_KEY)")
    t0 = time.monotonic()
    resp = await _http_get(
        "https://api.openai.com/v1/models",
        {"Authorization": f"Bearer {settings.openai_api_key}"},
    )
    ms = int((time.monotonic() - t0) * 1000)
    n = len((resp.json() or {}).get("data") or [])
    return _result("openai", "active", "ok", ms, f"models {n}")


async def _probe_anthropic() -> dict:
    # v3.428: CLAUDE_PROVIDER=vertex 면 Vertex 로 토큰 수 세기(count_tokens, 생성 아님)만 호출해 인증·모델 접근을 본다.
    from ..services.ai_providers import claude_configured, claude_provider, make_anthropic_client
    if claude_provider() == "vertex":
        if not claude_configured():
            return _result("anthropic", "active", "unknown", detail="설정 없음(GCP_PROJECT_ID)")
        t0 = time.monotonic()
        client = make_anthropic_client(timeout=PROBE_TIMEOUT_S, max_retries=0)
        try:
            r = await client.messages.count_tokens(
                model="claude-haiku-5-5", messages=[{"role": "user", "content": "ping"}])
        finally:
            await client.close()
        ms = int((time.monotonic() - t0) * 1000)
        return _result("anthropic", "active", "ok", ms, f"vertex tokens {r.input_tokens}")
    if not settings.anthropic_api_key:
        return _result("anthropic", "active", "unknown", detail="키 미설정(ANTHROPIC_API_KEY)")
    t0 = time.monotonic()
    resp = await _http_get(
        "https://api.anthropic.com/v1/models",
        {"x-api-key": settings.anthropic_api_key, "anthropic-version": "2023-06-01"},
    )
    ms = int((time.monotonic() - t0) * 1000)
    n = len((resp.json() or {}).get("data") or [])
    return _result("anthropic", "active", "ok", ms, f"models {n}")


async def _probe_gemini() -> dict:
    # v3.428: 전부 Vertex(비율 100)면 Vertex countTokens(생성 아님)를 점검한다. 키는 헤더로만.
    from ..services.ai_providers import gemini_vertex_ratio
    if gemini_vertex_ratio() >= 100:
        if not settings.vertex_api_key:
            return _result("gemini", "active", "unknown", detail="키 미설정(VERTEX_API_KEY)")
        t0 = time.monotonic()
        async with httpx.AsyncClient(timeout=PROBE_TIMEOUT_S) as client:
            resp = await client.post(
                "https://aiplatform.googleapis.com/v1/publishers/google/models/gemini-3-pro-image:countTokens",
                headers={"x-goog-api-key": settings.vertex_api_key},
                json={"contents": [{"role": "user", "parts": [{"text": "ping"}]}]},
            )
        resp.raise_for_status()
        ms = int((time.monotonic() - t0) * 1000)
        return _result("gemini", "active", "ok", ms, "vertex countTokens")
    # 키는 헤더(x-goog-api-key)로만 전달 — URL 쿼리스트링 금지(로그 노출 방지).
    if not settings.google_api_key:
        return _result("gemini", "active", "unknown", detail="키 미설정(GOOGLE_API_KEY)")
    t0 = time.monotonic()
    resp = await _http_get(
        "https://generativelanguage.googleapis.com/v1beta/models",
        {"x-goog-api-key": settings.google_api_key},
    )
    ms = int((time.monotonic() - t0) * 1000)
    n = len((resp.json() or {}).get("models") or [])
    return _result("gemini", "active", "ok", ms, f"models {n}")


async def _probe_xai() -> dict:
    if not settings.xai_api_key:
        return _result("xai", "active", "unknown", detail="키 미설정(XAI_API_KEY)")
    t0 = time.monotonic()
    resp = await _http_get(
        "https://api.x.ai/v1/models",
        {"Authorization": f"Bearer {settings.xai_api_key}"},
    )
    ms = int((time.monotonic() - t0) * 1000)
    n = len((resp.json() or {}).get("data") or [])
    return _result("xai", "active", "ok", ms, f"models {n}")


async def _probe_replicate() -> dict:
    if not settings.replicate_api_token:
        return _result("replicate", "active", "unknown", detail="키 미설정(REPLICATE_API_TOKEN)")
    t0 = time.monotonic()
    resp = await _http_get(
        "https://api.replicate.com/v1/account",
        {"Authorization": f"Bearer {settings.replicate_api_token}"},
    )
    ms = int((time.monotonic() - t0) * 1000)
    username = (resp.json() or {}).get("username") or "ok"
    return _result("replicate", "active", "ok", ms, f"account {username}")


async def _probe_s3() -> dict:
    from ..database.minio import get_minio

    t0 = time.monotonic()
    music_ok = await asyncio.to_thread(
        get_minio().bucket_exists, settings.minio_bucket_music
    )
    images_ok = await asyncio.to_thread(
        get_minio().bucket_exists, settings.minio_bucket_images
    )
    ms = int((time.monotonic() - t0) * 1000)
    if music_ok and images_ok:
        return _result("s3", "active", "ok", ms, "music·images 버킷 OK")
    return _result(
        "s3", "active", "fail", ms,
        f"music={'ok' if music_ok else 'missing'} images={'ok' if images_ok else 'missing'}",
    )


async def _probe_ses() -> dict:
    """sesv2 GetAccount — 무과금, 발신 쿼터 표시 겸용. 자격은 인스턴스 롤(mailer 관행)."""
    from ..services.mailer import _get_ses_client

    t0 = time.monotonic()
    acct = await asyncio.to_thread(lambda: _get_ses_client().get_account())
    ms = int((time.monotonic() - t0) * 1000)
    quota = acct.get("SendQuota") or {}
    sent = quota.get("SentLast24Hours")
    mx = quota.get("Max24HourSend")
    prod = acct.get("ProductionAccessEnabled")
    return _result(
        "ses", "active", "ok", ms,
        f"24h {sent}/{mx} 발신, prod={'yes' if prod else 'no'}",
    )


# ── active probes (내부 인프라 — /api/ready 체크와 동일 원리) ───────────────


async def _probe_postgres() -> dict:
    from ..database.postgres import ping_pg

    t0 = time.monotonic()
    await ping_pg()
    return _result("postgres", "active", "ok", int((time.monotonic() - t0) * 1000))


async def _probe_mongodb() -> dict:
    t0 = time.monotonic()
    await get_mongo().command("ping")
    return _result("mongodb", "active", "ok", int((time.monotonic() - t0) * 1000))


async def _probe_redis() -> dict:
    t0 = time.monotonic()
    await get_redis().ping()
    return _result("redis", "active", "ok", int((time.monotonic() - t0) * 1000))


async def _probe_elasticsearch() -> dict:
    from ..database.elasticsearch import get_es

    t0 = time.monotonic()
    if not await get_es().ping():
        raise RuntimeError("es ping returned False")
    return _result("elasticsearch", "active", "ok", int((time.monotonic() - t0) * 1000))


# ── passive (키 설정 여부 + 최근 24h 실사용 성공/실패 카운트) ────────────────


async def _mv_jobs_counts(video_model: str) -> Optional[tuple[int, int]]:
    """mv_jobs 최근 24h — (총 건수, failed 건수). 집계 실패 시 None."""
    try:
        cutoff = datetime.now(timezone.utc) - timedelta(hours=PASSIVE_WINDOW_H)
        mongo = get_mongo()
        base = {"video_model": video_model, "created_at": {"$gte": cutoff}}
        total = await mongo.mv_jobs.count_documents(base)
        failed = await mongo.mv_jobs.count_documents({**base, "status": "failed"})
        return total, failed
    except Exception:
        logger.exception("[admin_health] mv_jobs counts failed model=%s", video_model)
        return None


def _passive_status(configured: bool, counts: Optional[tuple[int, int]]) -> tuple[str, str]:
    """(status, count_detail) — 트래픽 없으면 unknown, 실패만 있으면 fail."""
    if not configured:
        return "unknown", ""
    if counts is None:
        return "unknown", "24h 집계 원천 없음"
    total, failed = counts
    if total == 0:
        return "unknown", "24h 호출 0건"
    status = "fail" if failed >= total else "ok"
    return status, f"24h 총 {total}·실패 {failed}"


async def _passive_kling() -> dict:
    configured = bool(settings.kling_access_key and settings.kling_secret_key)
    counts = await _mv_jobs_counts("kling") if configured else None
    status, cdet = _passive_status(configured, counts)
    detail = cdet if configured else "키 미설정(KLING_ACCESS_KEY/SECRET_KEY)"
    return _result("kling", "passive", status, detail=detail)


async def _passive_fal() -> dict:
    configured = bool(settings.fal_api_key)
    counts = await _mv_jobs_counts("seedance") if configured else None
    status, cdet = _passive_status(configured, counts)
    detail = cdet if configured else "키 미설정(FAL_API_KEY)"
    return _result("fal_seedance", "passive", status, detail=detail)


async def _passive_kits() -> dict:
    configured = bool(os.environ.get("KITS_API_KEY"))
    status, cdet = _passive_status(configured, None)
    detail = cdet if configured else "키 미설정(KITS_API_KEY)"
    return _result("kits", "passive", status, detail=detail)


async def _passive_sync_labs() -> dict:
    configured = bool(settings.sync_api_key)
    status, cdet = _passive_status(configured, None)
    detail = cdet if configured else "키 미설정(SYNC_API_KEY)"
    return _result("sync_labs", "passive", status, detail=detail)


async def _passive_rekognition() -> dict:
    configured = bool(
        (settings.aws_face_access_key_id and settings.aws_face_secret_access_key)
        or settings.aws_face_use_iam_role
    )
    mode = (
        "keys" if (settings.aws_face_access_key_id and settings.aws_face_secret_access_key)
        else ("iam-role" if settings.aws_face_use_iam_role else "-")
    )
    status, _ = _passive_status(configured, None)
    detail = (
        f"자격 {mode}, face_verify_enabled={getattr(settings, 'face_verify_enabled', False)}"
        if configured else "자격 미설정(AWS_FACE_* / IAM 롤)"
    )
    return _result("rekognition", "passive", status, detail=detail)


async def _passive_voice_validate() -> dict:
    """⑤ 연동 — voice_clones 최근 24h validate 성공/실패 카운트 상시 감시."""
    try:
        cutoff = datetime.now(timezone.utc) - timedelta(hours=PASSIVE_WINDOW_H)
        mongo = get_mongo()
        base = {"created_at": {"$gte": cutoff}}
        total = await mongo.voice_clones.count_documents(base)
        validate_fail = await mongo.voice_clones.count_documents({
            **base,
            "status": "failed",
            "error_message": {"$regex": "validate", "$options": "i"},
        })
        validate_ok = await mongo.voice_clones.count_documents({
            **base,
            "$or": [
                {"validate_info": {"$nin": [None, ""]}},
                {"status": {"$in": ["awaiting_verify", "generating", "ready", "expired"]}},
            ],
        })
        if total == 0:
            status = "unknown"
        elif validate_fail > 0 and validate_ok == 0:
            status = "fail"
        else:
            status = "ok"
        return _result(
            "suno_voice_validate", "passive", status,
            detail=f"24h 생성 {total}·validate 성공 {validate_ok}·실패 {validate_fail}",
        )
    except Exception:
        logger.exception("[admin_health] voice_validate counts failed")
        return _result("suno_voice_validate", "passive", "unknown", detail="집계 실패")


# ── 집계 ────────────────────────────────────────────────────────────────────

_PROBES: list[tuple[str, str, Callable[[], Any]]] = [
    # (service, tier, coroutine factory) — service 는 _result 와 일치해야 함.
    ("suno", "active", _probe_suno),
    ("openai", "active", _probe_openai),
    ("anthropic", "active", _probe_anthropic),
    ("gemini", "active", _probe_gemini),
    ("xai", "active", _probe_xai),
    ("replicate", "active", _probe_replicate),
    ("s3", "active", _probe_s3),
    ("ses", "active", _probe_ses),
    ("postgres", "active", _probe_postgres),
    ("mongodb", "active", _probe_mongodb),
    ("redis", "active", _probe_redis),
    ("elasticsearch", "active", _probe_elasticsearch),
    ("kling", "passive", _passive_kling),
    ("kits", "passive", _passive_kits),
    ("fal_seedance", "passive", _passive_fal),
    ("sync_labs", "passive", _passive_sync_labs),
    ("rekognition", "passive", _passive_rekognition),
    ("suno_voice_validate", "passive", _passive_voice_validate),
]


async def _run_all_probes() -> list[dict]:
    async def _guarded(service: str, tier: str, fn: Callable[[], Any]) -> dict:
        try:
            return await asyncio.wait_for(fn(), timeout=PROBE_TIMEOUT_S + 2)
        except Exception as e:  # noqa: BLE001 — 프로브 실패는 fail 행으로 수렴
            logger.warning("[admin_health] probe %s failed: %s", service, _err_detail(e))
            return _result(service, tier, "fail", detail=_err_detail(e))

    return list(await asyncio.gather(
        *(_guarded(s, t, fn) for s, t, fn in _PROBES)
    ))


@router.get("/external")
async def external_health(
    force: bool = Query(False),
    current_admin=Depends(get_admin_user),
):
    """외부 API·내부 인프라 상태 일람 — Redis 10분 캐시, force=true 강제 갱신."""
    redis = None
    try:
        redis = get_redis()
    except Exception:
        logger.warning("[admin_health] redis unavailable — cache skipped")

    if not force and redis is not None:
        try:
            cached = await redis.get(CACHE_KEY)
            if cached:
                payload = json.loads(cached)
                payload["cached"] = True
                return payload
        except Exception:
            logger.warning("[admin_health] cache read failed — probing fresh")

    t0 = time.monotonic()
    results = await _run_all_probes()
    elapsed_ms = int((time.monotonic() - t0) * 1000)
    logger.info(
        "[admin_health] probes done admin=%s force=%s elapsed=%dms ok=%d fail=%d unknown=%d",
        str(current_admin.get("id", ""))[:8], force, elapsed_ms,
        sum(1 for r in results if r["status"] == "ok"),
        sum(1 for r in results if r["status"] == "fail"),
        sum(1 for r in results if r["status"] == "unknown"),
    )

    payload = {
        "checked_at": _now_iso(),
        "elapsed_ms": elapsed_ms,
        "cache_ttl_s": CACHE_TTL_S,
        "cached": False,
        "results": results,
    }
    if redis is not None:
        try:
            await redis.set(CACHE_KEY, json.dumps(payload, ensure_ascii=False), ex=CACHE_TTL_S)
        except Exception:
            logger.warning("[admin_health] cache write failed")
    return payload

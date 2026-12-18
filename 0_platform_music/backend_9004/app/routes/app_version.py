"""v3.324 [AppUpdate] 앱 업데이트 안내 — 필수·선택 2단계(대표 확정 2026-10-10).

GET /api/app/version (무인증) → 플랫폼별 최소·최신 버전 + 웹 필수 빌드.
- 필수(강제): 네이티브 앱 버전 < min, 또는 웹 빌드 번호 < web.min_build → 닫을 수 없는 팝업(앱이 판단).
- 선택: 네이티브 앱 버전 < latest → [업데이트 / 나중에]. 웹 새 배포 감지는 앱이 /app HTML 의 번들 해시로 한다.
값은 Mongo app_config{_id:'app_version'} — 앱 재빌드 없이 운영 변경. 문서 없으면 DEFAULTS(강제 없음).
"""
import logging
from datetime import datetime, timezone

from fastapi import APIRouter

from ..database.mongodb import get_mongo

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/app", tags=["App"])

DOC_ID = "app_version"
DEFAULTS = {
    "web": {"min_build": "0"},
    "android": {"min": "0.0.0", "latest": "1.3.1",
                "store_url": "https://play.google.com/store/apps/details?id=com.maidol.app"},
    "ios": {"min": "0.0.0", "latest": "0.0.0", "store_url": ""},
    "message": "",
}


def _merge(base: dict, over: dict) -> dict:
    out = {k: (dict(v) if isinstance(v, dict) else v) for k, v in base.items()}
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k].update({kk: vv for kk, vv in v.items() if vv is not None})
        elif v is not None and k in out:
            out[k] = v
    return out


@router.get("/version")
async def app_version():
    doc = None
    try:
        doc = await get_mongo().app_config.find_one({"_id": DOC_ID}, {"_id": 0})
    except Exception as e:  # noqa: BLE001 — 조회 실패 = 기본값(강제 없음)으로 앱 사용 유지
        logger.warning("[AppUpdate] config read failed: %s", str(e)[:120])
    out = _merge(DEFAULTS, doc or {})
    out["server_time"] = datetime.now(timezone.utc).isoformat()
    return out

"""
v3.388 별 제작소 API — 2시간에 걸쳐 차오르는 ⭐ (주기·금액은 services/star_station_service 상수).

GET  /api/star-station/status → {cycle_seconds, reward, started_at, ready_at, server_now,
                                  elapsed_seconds, remaining_seconds, progress, ready}
POST /api/star-station/claim  → 위 필드 + {claimed, awarded, code, message, balance}
     code: claimed | not_ready | already_claimed  (message = 사용자에게 그대로 보여 줄 한국어 안내)
"""

import logging

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from ..auth import get_current_user
from ..services import star_station_service as svc

router = APIRouter(prefix="/api/star-station")

logger = logging.getLogger(__name__)


@router.get("/status")
async def star_station_status(user: dict = Depends(get_current_user)):
    """충전 진행 상태(서버 시각 기준)."""
    try:
        user_id = str(user.get("id") or user.get("user_id"))
        return await svc.get_status(user_id)
    except Exception:
        logger.exception("[star-station] /status failed")
        return JSONResponse(status_code=500, content={"error": "스타 제작소 상태를 불러오지 못했어요."})


@router.post("/claim")
async def star_station_claim(user: dict = Depends(get_current_user)):
    """다 찬 별 받기 — 한 주기에 1번만 지급(동시 요청·연타 원자적 차단)."""
    try:
        user_id = str(user.get("id") or user.get("user_id"))
        logger.info("[star-station] POST /claim user=%s", user_id[:8])
        return await svc.claim(user_id)
    except Exception:
        logger.exception("[star-station] /claim failed")
        return JSONResponse(status_code=500, content={"error": "스타를 받지 못했어요. 잠시 후 다시 시도해 주세요."})

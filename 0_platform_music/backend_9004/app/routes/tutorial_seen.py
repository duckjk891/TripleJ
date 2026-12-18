"""
MAIDOL Tutorial Seen API — 계정 기반 튜토리얼 열람 기록 (v3.216b F9).

배경: 앱의 first-run/seen 판정이 기기(AsyncStorage — 웹은 localStorage) 기준이라
웹앱은 브라우저·기기가 바뀔 때마다 "다시 최초"가 되어 튜토리얼이 재노출됐다.
사용자 요구 "최초 앱 실행했을때, 최초 가입했을때만" → 로그인 사용자는 계정 단위로
서버에 seen 을 저장하고, 앱이 로그인 시 동기화(GET)·열람 시 기록(POST)한다.
비로그인(차트 튜토리얼)은 현행 기기 기준 유지 — 서버 무관.

Endpoints (앱 utils/tutorialGate.ts 의 syncTutorialSeenFromServer/recordTutorialSeen 짝):
  - GET  /api/tutorial/seen            → {"seen": ["chart", "topbar", ...]}
  - POST /api/tutorial/seen {"screen"} → {"ok": true, "seen": [...]}  ($addToSet 멱등)

Collection:
  - tutorial_seen (user_id 유니크): {user_id, seen: [str], updated_at}

배포(오케스트레이터 — DEPLOY.md 참조):
  1) 이 파일을 app/routes/tutorial_seen.py 로 복사
  2) app/main.py: `from .routes import ...` 목록에 tutorial_seen 추가 +
     `app.include_router(tutorial_seen.router)` 1줄 (attendance.router 옆 권장)
  앱은 엔드포인트 부재(404) 시 기기 기준으로 자동 폴백하므로 앱 선배포와 순서 무관.
"""

import logging
from datetime import datetime, timezone

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from ..auth import get_current_user
from ..database.mongodb import get_mongo

router = APIRouter(prefix="/api/tutorial")

logger = logging.getLogger(__name__)

# 앱 TUTORIAL_SCREEN_KEYS(2_housing/utils/tutorialGate.ts)와 동일 집합 — 임의 키 저장 방지
ALLOWED_SCREENS = {"player", "chart", "feed", "search", "map", "topbar"}

_indexes_ready = False


async def _ensure_indexes():
    """Lazily create the tutorial_seen unique index once (attendance_service 관행)."""
    global _indexes_ready
    if _indexes_ready:
        return
    mongo = get_mongo()
    await mongo.tutorial_seen.create_index("user_id", unique=True)
    _indexes_ready = True


def _user_id(user: dict) -> str:
    return str(user.get("id") or user.get("user_id"))


class SeenBody(BaseModel):
    screen: str


@router.get("/seen")
async def get_tutorial_seen(user: dict = Depends(get_current_user)):
    """이 계정이 열람 완료한 튜토리얼 screenKey 목록."""
    try:
        await _ensure_indexes()
        uid = _user_id(user)
        doc = await get_mongo().tutorial_seen.find_one({"user_id": uid})
        seen = [s for s in (doc or {}).get("seen", []) if isinstance(s, str)]
        logger.info("[tutorial] GET /seen user=%s count=%d", uid, len(seen))
        return {"seen": seen}
    except Exception:
        logger.exception("[tutorial] GET /seen failed")
        return JSONResponse(
            status_code=500, content={"error": "튜토리얼 열람 기록 조회에 실패했습니다."}
        )


@router.post("/seen")
async def post_tutorial_seen(body: SeenBody, user: dict = Depends(get_current_user)):
    """화면 튜토리얼 열람 기록 ($addToSet 멱등 — 중복 호출 무해)."""
    try:
        screen = (body.screen or "").strip()
        if screen not in ALLOWED_SCREENS:
            return JSONResponse(status_code=400, content={"error": "unknown screen key"})
        await _ensure_indexes()
        uid = _user_id(user)
        mongo = get_mongo()
        await mongo.tutorial_seen.update_one(
            {"user_id": uid},
            {
                "$addToSet": {"seen": screen},
                "$set": {"updated_at": datetime.now(timezone.utc)},
            },
            upsert=True,
        )
        doc = await mongo.tutorial_seen.find_one({"user_id": uid})
        seen = [s for s in (doc or {}).get("seen", []) if isinstance(s, str)]
        logger.info("[tutorial] POST /seen user=%s screen=%s", uid, screen)
        return {"ok": True, "seen": seen}
    except Exception:
        logger.exception("[tutorial] POST /seen failed")
        return JSONResponse(
            status_code=500, content={"error": "튜토리얼 열람 기록 저장에 실패했습니다."}
        )

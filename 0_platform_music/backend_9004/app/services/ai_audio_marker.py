"""v3.359 [Governance] AI 생성 음원 표시 — 다운로드되는 음원 파일 자체에 'AI 생성' 메타데이터(ID3)를 넣는다.

- 대상: AI 로 만든 곡(ai_model·generation_id·inst_job_id 중 하나라도 있음)의 MP3. 직접 업로드 곡은 넣지 않는다.
- 시점: 그 곡이 처음 다운로드될 때 1회(저장 객체에 태그를 쓰고 tracks.ai_audio_marked=True). 오디오 프레임은 그대로.
- 태그: TXXX:AI_GENERATED=true, TXXX:AI_GENERATOR=MAIDOL, COMM(kor) 안내 문구. 기존 태그는 보존.
- 실패해도 다운로드는 진행(best-effort, 시간 제한). 로그: 곡 id 앞 8자만.
"""
import asyncio
import logging
import os
import tempfile

from ..config import settings
from ..database.minio import get_minio

logger = logging.getLogger(__name__)

AI_NOTICE = "이 음원은 인공지능(AI)으로 생성되었습니다 · MAIDOL"


def is_ai_track(doc: dict) -> bool:
    return bool(doc.get("ai_model") or doc.get("generation_id") or doc.get("inst_job_id"))


def tag_file(path: str) -> bool:
    """파일에 AI 표시를 넣는다. 이미 있으면 False(변경 없음)."""
    from mutagen.id3 import COMM, ID3, ID3NoHeaderError, TXXX

    try:
        tags = ID3(path)
    except ID3NoHeaderError:
        tags = ID3()
    if tags.getall("TXXX:AI_GENERATED"):
        return False
    tags.add(TXXX(encoding=3, desc="AI_GENERATED", text=["true"]))
    tags.add(TXXX(encoding=3, desc="AI_GENERATOR", text=["MAIDOL (AI music generation)"]))
    tags.add(COMM(encoding=3, lang="kor", desc="AI", text=[AI_NOTICE]))
    tags.save(path, v2_version=3)
    return True


async def ensure_ai_marker(mongo, doc: dict, timeout_s: float = 20.0) -> bool:
    """곡 음원에 AI 표시 보장. True = 표시됨(또는 이미 표시), False = 대상 아님·실패."""
    if doc.get("ai_audio_marked"):
        return True
    obj = doc.get("audio_url") or ""
    tid = str(doc.get("_id"))[:8]
    if not is_ai_track(doc) or not obj.lower().endswith(".mp3"):
        return False

    def _work() -> bool:
        minio = get_minio()
        fd, path = tempfile.mkstemp(suffix=".mp3")
        os.close(fd)
        try:
            minio.fget_object(settings.minio_bucket_music, obj, path)
            changed = tag_file(path)
            if changed:
                minio.fput_object(settings.minio_bucket_music, obj, path, content_type="audio/mpeg")
            return changed
        finally:
            try:
                os.remove(path)
            except OSError:
                pass

    try:
        changed = await asyncio.wait_for(asyncio.to_thread(_work), timeout=timeout_s)
        await mongo.tracks.update_one({"_id": doc["_id"]}, {"$set": {"ai_audio_marked": True}})
        logger.info("[AIMark] track=%s marked changed=%s", tid, changed)
        return True
    except Exception as e:  # noqa: BLE001
        logger.warning("[AIMark] track=%s mark failed err=%s", tid, type(e).__name__)
        return False

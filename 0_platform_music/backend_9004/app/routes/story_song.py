"""v3.410 [StorySong] 낙서·사진 → 노래 (대표 확정 SP-1, 2026-10-23).

흐름: 재료 담기(글·사진·날씨) → POST analyze('내 마음 들여다보기', 무료) → 앱이 추천 하나를 골라
      기존 POST /api/generate/lyrics/ (⭐5, story_analysis_id 동봉) → 작곡 ⭐15 → 낙서에 노래 붙이기.

  POST /api/story-song/photo            사진 1장 올리기(재인코딩으로 EXIF·GPS 제거, story_src/{uid}/ — 24시간 뒤 삭제)
  POST /api/story-song/keep-photos      '낙서장에도 남기기' — story_src 사진을 feeds/{uid}/ 로 복사해 계속 보관
  GET  /api/story-song/cities           날씨 도시 목록 · GET /api/story-song/weather?city=  기상청 지금 날씨
  POST /api/story-song/analyze          (로그인) 글 ≤2000자 + 사진 ≤2장 + 날씨 → 마음 읽기·추천 3·반전 1·가사 재료
  POST /api/story-song/analyze/guest    (게스트) 글만 · 기기당 1회 · 하루 전체 상한
  GET  /api/story-song/analyses/{id}    다시 열기(본인만)

정책: 분석 무료 하루 10회·분당 3회(Redis), 같은 X-Gen-Request-Id 10분 재생. 어린이 계정은 사진 불가(kids_guard 'photo').
안전 거절은 안내만(다른 모델 우회 없음) + 그 요청의 새 사진 즉시 삭제. 글 원문은 저장하지 않는다(해시·길이만).
story_analyses 문서는 expire_at TTL 30일. 사용자 음원은 이 기능과 무관.
"""

import asyncio
import hashlib
import io
import logging
import re
import uuid as uuid_lib
from datetime import datetime, timedelta, timezone
from typing import List, Optional

from bson import ObjectId
from fastapi import APIRouter, Depends, File, Header, Query, UploadFile
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from ..auth import get_current_user
from ..config import settings
from ..database.minio import get_minio
from ..database.mongodb import get_mongo
from ..database.redis import get_redis
from ..services import kids_policy
from ..services import story_reader as sr
from ..services import weather_kma
from ..services.word_filter import word_filter_response

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/story-song")

KST = timezone(timedelta(hours=9))
DAILY_CAP = 10
PER_MINUTE_CAP = 3
REPLAY_TTL_SEC = 600
ANALYSIS_TTL_DAYS = 30
PHOTO_TTL_HOURS = 24
PHOTO_MAX_BYTES = 15 * 1024 * 1024
PHOTO_MAX_EDGE = 1568
KEEP_MAX = 5
GUEST_DAILY_CAP = 200
SWEEP_LOCK_SEC = 3600
SOURCES = ("diary", "paste", "blank")

_REQ_RE = re.compile(r"^[0-9a-f]{32}$")
_DEVICE_RE = re.compile(r"^[A-Za-z0-9-]{8,64}$")
_index_ready = False


def _u8(uid) -> str:
    return str(uid or "-")[:8]


def _err(status: int, error: str, message: str, **extra) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": error, "message": message, **extra})


async def _ensure_indexes(mongo) -> None:
    global _index_ready
    if _index_ready:
        return
    try:
        await mongo.story_analyses.create_index("expire_at", expireAfterSeconds=0)
        await mongo.story_analyses.create_index([("user_id", 1), ("created_at", -1)])
        _index_ready = True
    except Exception as e:  # noqa: BLE001 — 인덱스 실패가 기능을 막지 않는다
        logger.warning("[StoryRead] index ensure failed %s", type(e).__name__)


# ── 사진 ─────────────────────────────────────────────────────────────────────

def _reencode(contents: bytes) -> tuple:
    """항상 재인코딩(EXIF·GPS 제거). (bytes, width, height)."""
    from PIL import Image, ImageOps

    img = Image.open(io.BytesIO(contents))
    img.load()
    img = ImageOps.exif_transpose(img)
    if max(img.size) > PHOTO_MAX_EDGE:
        img.thumbnail((PHOTO_MAX_EDGE, PHOTO_MAX_EDGE))
    if img.mode not in ("RGB", "L"):
        rgba = img.convert("RGBA")
        base = Image.new("RGB", rgba.size, (255, 255, 255))
        base.paste(rgba, mask=rgba.getchannel("A"))
        img = base
    else:
        img = img.convert("RGB")
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=85)
    return buf.getvalue(), img.size[0], img.size[1]


def _owned_object(object_name: str, user_id: str) -> bool:
    o = object_name or ""
    if len(o) > 200 or ".." in o or "//" in o:
        return False
    return o.startswith(f"story_src/{user_id}/") or o.startswith(f"feeds/{user_id}/")


def _delete_objects(names: list) -> None:
    mc = get_minio()
    for n in names:
        try:
            mc.remove_object(settings.minio_bucket_images, n)
        except Exception as e:  # noqa: BLE001
            logger.warning("[StoryPhoto] delete failed obj=%s err=%s", n[-24:], type(e).__name__)


def _sweep_old_photos() -> int:
    """story_src/ 에서 24시간 지난 사진 삭제. 보관 요청분은 이미 feeds/ 로 복사돼 있다."""
    mc = get_minio()
    cutoff = datetime.now(timezone.utc) - timedelta(hours=PHOTO_TTL_HOURS)
    n = 0
    for obj in mc.list_objects(settings.minio_bucket_images, prefix="story_src/", recursive=True):
        lm = getattr(obj, "last_modified", None)
        if lm is not None and lm < cutoff:
            try:
                mc.remove_object(settings.minio_bucket_images, obj.object_name)
                n += 1
            except Exception as e:  # noqa: BLE001
                logger.warning("[StoryPhoto] sweep delete failed %s", type(e).__name__)
    return n


async def _maybe_sweep() -> None:
    redis = get_redis()
    if redis is None:
        return
    try:
        if not await redis.set("story:sweep:lock", "1", nx=True, ex=SWEEP_LOCK_SEC):
            return
        n = await asyncio.to_thread(_sweep_old_photos)
        logger.info("[StoryPhoto] sweep deleted=%d", n)
    except Exception as e:  # noqa: BLE001
        logger.warning("[StoryPhoto] sweep failed %s", type(e).__name__)


@router.post("/photo", status_code=201)
async def upload_story_photo(file: UploadFile = File(...), current_user=Depends(get_current_user)):
    user_id = str(current_user["id"])
    blocked = await kids_policy.kids_guard(user_id, "photo")
    if blocked is not None:
        logger.info("[StoryPhoto] kids_blocked user=%s", _u8(user_id))
        return blocked
    contents = await file.read()
    if not contents:
        return _err(400, "empty_file", "빈 파일이에요.")
    if len(contents) > PHOTO_MAX_BYTES:
        return _err(400, "too_large", "사진은 15MB 이하로 올려 주세요.")
    try:
        data, w, h = await asyncio.to_thread(_reencode, contents)
    except Exception as e:  # noqa: BLE001
        logger.info("[StoryPhoto] decode failed user=%s err=%s", _u8(user_id), type(e).__name__)
        return _err(400, "bad_image", "이 사진은 열 수 없어요. jpg·png 사진으로 다시 골라 주세요.")
    object_name = f"story_src/{user_id}/{uuid_lib.uuid4().hex}.jpg"
    try:
        await asyncio.to_thread(
            get_minio().put_object, settings.minio_bucket_images, object_name, io.BytesIO(data), len(data),
            content_type="image/jpeg",
        )
    except Exception as e:  # noqa: BLE001
        logger.error("[StoryPhoto] put failed user=%s err=%s", _u8(user_id), type(e).__name__)
        return _err(500, "upload_failed", "사진을 올리지 못했어요. 잠시 후 다시 해 주세요.")
    logger.info("[StoryPhoto] up user=%s bytes_in=%d bytes_out=%d dim=%dx%d", _u8(user_id), len(contents), len(data), w, h)
    asyncio.create_task(_maybe_sweep())
    expires = datetime.now(timezone.utc) + timedelta(hours=PHOTO_TTL_HOURS)
    return {"object_name": object_name, "width": w, "height": h, "expires_at": expires.isoformat()}


class KeepPhotosRequest(BaseModel):
    object_names: List[str]


@router.post("/keep-photos")
async def keep_story_photos(body: KeepPhotosRequest, current_user=Depends(get_current_user)):
    """'낙서장에도 남기기' — story_src 사진을 낙서 사진(feeds/{uid}/)으로 복사. 반환 object_name 을 POST /feeds/ 에 쓴다."""
    user_id = str(current_user["id"])
    blocked = await kids_policy.kids_guard(user_id, "feed_image")
    if blocked is not None:
        return blocked
    names = [n for n in (body.object_names or []) if isinstance(n, str)][:KEEP_MAX]
    if not names:
        return _err(400, "empty", "남길 사진이 없어요.")
    from minio.commonconfig import CopySource

    mc = get_minio()
    out = []
    for n in names:
        # 낙서 사진(feeds/)도 새 이름으로 복사 — 낙서를 지우면 그 낙서의 사진 객체도 지워지므로 두 낙서가 한 객체를 나눠 쓰지 않게
        if not _owned_object(n, user_id):
            return _err(403, "photo_not_owned", "내가 올린 사진만 남길 수 있어요.")
        dst = f"feeds/{user_id}/{uuid_lib.uuid4().hex}.jpg"
        try:
            await asyncio.to_thread(mc.copy_object, settings.minio_bucket_images, dst,
                                    CopySource(settings.minio_bucket_images, n))
        except Exception as e:  # noqa: BLE001
            logger.info("[StoryPhoto] keep missing user=%s err=%s", _u8(user_id), type(e).__name__)
            return _err(410, "photo_expired", "사진 보관 시간(24시간)이 지났어요. 사진을 다시 올려 주세요.")
        out.append({"from": n, "object_name": dst})
    logger.info("[StoryPhoto] keep user=%s n=%d", _u8(user_id), len(out))
    return {"photos": out}


# ── 날씨 ─────────────────────────────────────────────────────────────────────

@router.get("/cities")
async def story_cities():
    return {"cities": weather_kma.city_list(), "manual": [{"id": k, "name": v} for k, v in weather_kma.MANUAL_WEATHER.items()],
            "source": "기상청"}


@router.get("/weather")
async def story_weather(city: str = Query(...), current_user=Depends(get_current_user)):
    if not weather_kma.city_info(city):
        return _err(400, "unknown_city", "도시를 다시 골라 주세요.")
    try:
        return await weather_kma.current_weather(city, get_redis())
    except weather_kma.WeatherUnavailable:
        return _err(503, "weather_unavailable", "지금은 날씨를 가져올 수 없어요. 직접 골라 주세요.")


# ── 분석 ─────────────────────────────────────────────────────────────────────

class PhotoRef(BaseModel):
    object_name: str
    kind: Optional[str] = "daily"  # daily | book | capture


class WeatherRef(BaseModel):
    city: Optional[str] = None
    manual: Optional[str] = None


class AnalyzeRequest(BaseModel):
    source: Optional[str] = "paste"   # diary | paste | blank
    feed_id: Optional[str] = None
    text: Optional[str] = ""
    photos: Optional[List[PhotoRef]] = None
    weather: Optional[WeatherRef] = None
    mood: Optional[str] = None
    diary_date: Optional[str] = None


def _public(doc: dict) -> dict:
    r = dict(doc.get("result") or {})
    r["analysis_id"] = str(doc["_id"])
    r["weather"] = doc.get("weather")
    r["model"] = doc.get("model")
    return r


async def _weather_label(w: Optional[WeatherRef]) -> Optional[dict]:
    if not w:
        return None
    if w.manual:
        lab = weather_kma.manual_label(w.manual)
        return {"label": lab, "source": "manual"} if lab else None
    if w.city and weather_kma.city_info(w.city):
        try:
            cur = await weather_kma.current_weather(w.city, get_redis())
            return {"label": f"{cur['name']} · {cur['label']}", "source": "기상청"}
        except weather_kma.WeatherUnavailable:
            return None
    return None


async def _rate_gate(redis, key_base: str) -> Optional[JSONResponse]:
    now = datetime.now(KST)
    day_key = f"story:read:day:{key_base}:{now.strftime('%Y%m%d')}"
    min_key = f"story:read:min:{key_base}:{now.strftime('%Y%m%d%H%M')}"
    m = await redis.incr(min_key)
    if m == 1:
        await redis.expire(min_key, 120)
    if m > PER_MINUTE_CAP:
        return _err(429, "too_fast", "조금 천천히 해 주세요. 1분 뒤 다시 할 수 있어요.")
    d = await redis.incr(day_key)
    if d == 1:
        await redis.expire(day_key, 2 * 24 * 3600)
    if d > DAILY_CAP:
        await redis.decr(day_key)
        return _err(429, "analyze_daily_cap", f"오늘은 {DAILY_CAP}번 모두 들여다봤어요. 내일 다시 만나요.")
    return None


async def _rate_release(redis, key_base: str) -> None:
    try:
        await redis.decr(f"story:read:day:{key_base}:{datetime.now(KST).strftime('%Y%m%d')}")
    except Exception:  # noqa: BLE001
        pass


def _read_photo_bytes(object_name: str) -> bytes:
    resp = get_minio().get_object(settings.minio_bucket_images, object_name)
    try:
        return resp.read(sr.IMAGE_MAX_SOURCE_BYTES + 1)
    finally:
        try:
            resp.close()
            resp.release_conn()
        except Exception:  # noqa: BLE001
            pass


async def _run_analysis(*, owner: dict, key_base: str, body: AnalyzeRequest, photos: list, child: bool,
                        request_id: Optional[str], tag: str):
    """공통 분석. owner = {"user_id": ...} 또는 {"guest_device": ...}."""
    mongo = get_mongo()
    redis = get_redis()
    if redis is None:
        return _err(503, "analyze_unavailable", "지금은 들여다볼 수 없어요. 잠시 후 다시 해 주세요.")
    await _ensure_indexes(mongo)

    replay_key = f"story:read:req:{key_base}:{request_id}" if request_id else None
    if replay_key:
        prev = await redis.get(replay_key)
        if prev and prev not in (b"pending", "pending"):
            pid = prev.decode() if isinstance(prev, bytes) else prev
            doc = await mongo.story_analyses.find_one({"_id": ObjectId(pid)}) if ObjectId.is_valid(pid) else None
            if doc:
                logger.info("[StoryRead] replay %s req=%s", tag, request_id[:8])
                return {**_public(doc), "replayed": True}
        if prev:
            return _err(409, "analyze_in_progress", "들여다보는 중이에요. 잠시만 기다려 주세요.")

    gate = await _rate_gate(redis, key_base)
    if gate is not None:
        logger.info("[StoryRead] denied %s reason=%s", tag, gate.status_code)
        return gate
    if replay_key:
        await redis.set(replay_key, "pending", ex=REPLAY_TTL_SEC)

    text = (body.text or "").strip()
    new_photos = [p["object_name"] for p in photos if p["object_name"].startswith("story_src/")]
    try:
        images = []
        for p in photos:
            raw = await asyncio.to_thread(_read_photo_bytes, p["object_name"])
            b64, mt = await asyncio.to_thread(sr.shrink_image, raw)
            images.append((p["kind"], b64, mt))
    except Exception as e:  # noqa: BLE001
        await _rate_release(redis, key_base)
        if replay_key:
            await redis.delete(replay_key)
        logger.info("[StoryRead] photo read failed %s err=%s", tag, type(e).__name__)
        return _err(410, "photo_expired", "사진을 찾을 수 없어요. 사진을 다시 올려 주세요.")

    weather = await _weather_label(body.weather)
    mood = body.mood if body.mood in sr.DIARY_MOOD_LABELS else None
    diary_date = (body.diary_date or "").strip()[:10] or None
    kinds_log = ",".join(k for k, _, _ in images) or "-"
    try:
        meta = await sr.read_story(text, images, weather and weather["label"], mood, diary_date, child)
    except sr.StoryRefused as e:
        await _rate_release(redis, key_base)
        if replay_key:
            await redis.delete(replay_key)
        if images:
            await asyncio.to_thread(_delete_objects, new_photos)
            logger.info("[StoryRead] refused %s photos=%s cat=%s deleted=%d", tag, kinds_log, e.category, len(new_photos))
            return _err(422, "image_unsafe", "이 사진은 안전 기준 때문에 읽을 수 없어요. 다른 사진이나 글로 해 볼까요?")
        logger.info("[StoryRead] refused %s photos=- cat=%s", tag, e.category)
        return _err(422, "text_unsafe", "이 글로는 노래를 만들 수 없어요. 다른 글로 해 볼까요?")
    except Exception as e:  # noqa: BLE001 — 형식 오류·API 오류·시간 초과
        await _rate_release(redis, key_base)
        if replay_key:
            await redis.delete(replay_key)
        logger.warning("[StoryRead] failed %s photos=%s err=%s:%s", tag, kinds_log, type(e).__name__, str(e)[:80])
        return _err(502, "analyze_failed", "잠깐 문제가 생겼어요. 다시 눌러 주세요(무료).")

    now = datetime.now(timezone.utc)
    doc = {
        **owner,
        "source": body.source if body.source in SOURCES else "paste",
        "feed_id": (body.feed_id or None) if body.source == "diary" else None,
        "text_len": len(text),
        "text_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest() if text else None,
        "photos": [{"object_name": p["object_name"], "kind": p["kind"]} for p in photos],
        "weather": weather,
        "mood": mood,
        "diary_date": diary_date,
        "child": child,
        "result": meta["result"],
        "model": meta["model"],
        "usage": meta["usage"],
        "ms": meta["ms"],
        "status": "ok",
        "created_at": now,
        "expire_at": now + timedelta(days=ANALYSIS_TTL_DAYS),
    }
    ins = await mongo.story_analyses.insert_one(doc)
    doc["_id"] = ins.inserted_id
    if replay_key:
        await redis.set(replay_key, str(ins.inserted_id), ex=REPLAY_TTL_SEC)
    r = meta["result"]
    logger.info(
        "[StoryRead] ok %s id=%s src=%s text_len=%d photos=%s weather=%s model=%s ms=%d in=%d out=%d cache=%d "
        "picks=%s twist=%s care=%s age=%s attempt=%d",
        tag, str(ins.inserted_id)[-8:], doc["source"], len(text), kinds_log, weather["source"] if weather else "-",
        meta["model"], meta["ms"], meta["usage"]["in"], meta["usage"]["out"], meta["usage"]["cache_read"],
        "/".join(p["genre"] for p in r["picks"]), r["twist"]["genre"], r["care"], r["age_hint"], meta["attempt"],
    )
    if r["care"]:
        logger.info("[StoryCare] flagged %s id=%s", tag, str(ins.inserted_id)[-8:])
    return _public(doc)


def _check_body(body: AnalyzeRequest) -> Optional[JSONResponse]:
    text = (body.text or "").strip()
    if len(text) > sr.TEXT_MAX:
        return _err(400, "text_too_long", f"글은 {sr.TEXT_MAX:,}자까지 넣을 수 있어요.")
    if not text and not body.photos:
        return _err(400, "empty_input", "글이나 사진을 하나 이상 넣어 주세요.")
    if body.photos and len(body.photos) > sr.PHOTOS_MAX:
        return _err(400, "too_many_photos", f"사진은 {sr.PHOTOS_MAX}장까지 넣을 수 있어요.")
    return None


@router.post("/analyze")
async def analyze_story(body: AnalyzeRequest, current_user=Depends(get_current_user),
                        x_gen_request_id: Optional[str] = Header(None)):
    user_id = str(current_user["id"])
    bad = _check_body(body)
    if bad is not None:
        return bad
    child = await kids_policy.is_child_user(user_id) if kids_policy.kids_enabled() else False
    photos = []
    for p in body.photos or []:
        if not _owned_object(p.object_name, user_id):
            return _err(403, "photo_not_owned", "내가 올린 사진만 쓸 수 있어요.")
        photos.append({"object_name": p.object_name, "kind": p.kind if p.kind in sr.PHOTO_KINDS else "daily"})
    if photos and child:
        blocked = await kids_policy.kids_guard(user_id, "photo")
        if blocked is not None:
            return blocked
    wf = await word_filter_response(user_id, [body.text or ""], "lyrics", child=child)
    if wf is not None:
        logger.info("[StoryRead] word_filtered user=%s", _u8(user_id))
        return wf
    rid = (x_gen_request_id or "").strip().lower()
    rid = rid if _REQ_RE.match(rid) else None
    return await _run_analysis(owner={"user_id": user_id}, key_base=user_id, body=body, photos=photos, child=child,
                               request_id=rid, tag=f"user={_u8(user_id)}")


@router.post("/analyze/guest")
async def analyze_story_guest(body: AnalyzeRequest, x_guest_device_id: Optional[str] = Header(None),
                              x_gen_request_id: Optional[str] = Header(None)):
    """게스트: 글만 · 기기당 평생 1회(성공 시 소모, 실패면 반환) · 하루 전체 GUEST_DAILY_CAP."""
    device = (x_guest_device_id or "").strip()
    if not _DEVICE_RE.match(device):
        return _err(400, "guest_device_required", "기기 식별값이 필요해요. 앱을 다시 열어 주세요.")
    if body.photos:
        return _err(401, "login_required", "사진은 로그인하면 넣을 수 있어요.")
    body.weather = None
    bad = _check_body(body)
    if bad is not None:
        return bad
    wf = await word_filter_response("guest:" + device, [body.text or ""], "lyrics", child=False)
    if wf is not None:
        return wf
    redis = get_redis()
    if redis is None:
        return _err(503, "guest_unavailable", "지금은 체험을 이용할 수 없어요. 잠시 후 다시 해 주세요.")
    used_key = f"guest:story:{device}"
    daily_key = "guest:story:daily:" + datetime.now(KST).strftime("%Y%m%d")
    if not await redis.set(used_key, "1", nx=True):
        return _err(429, "guest_trial_used", "체험은 1번이에요. 가입하면 계속 만들 수 있어요.")
    n = await redis.incr(daily_key)
    if n == 1:
        await redis.expire(daily_key, 3 * 24 * 3600)
    if n > GUEST_DAILY_CAP:
        await redis.delete(used_key)
        await redis.decr(daily_key)
        return _err(429, "guest_daily_cap", "오늘 체험이 마감됐어요. 가입하면 바로 만들 수 있어요.")
    rid = (x_gen_request_id or "").strip().lower()
    rid = rid if _REQ_RE.match(rid) else None
    out = await _run_analysis(owner={"guest_device": device}, key_base="guest:" + device, body=body, photos=[],
                              child=False, request_id=rid, tag=f"guest={device[:8]}")
    if isinstance(out, JSONResponse) and out.status_code >= 500:
        await redis.delete(used_key)  # 서버 쪽 실패는 체험권을 돌려준다
        await redis.decr(daily_key)
    if isinstance(out, dict):
        out["guest"] = True
    return out


@router.get("/analyses/{analysis_id}")
async def get_analysis(analysis_id: str, current_user=Depends(get_current_user)):
    if not ObjectId.is_valid(analysis_id):
        return _err(404, "not_found", "기록을 찾을 수 없어요.")
    doc = await get_mongo().story_analyses.find_one({"_id": ObjectId(analysis_id), "user_id": str(current_user["id"])})
    if not doc:
        return _err(404, "not_found", "기록을 찾을 수 없어요.")
    return _public(doc)


# ── 작사 연결(routes/generate.py 에서 호출) ────────────────────────────────────

async def lyrics_hook(analysis_id: Optional[str], *, user_id: Optional[str] = None,
                      guest_device: Optional[str] = None) -> Optional[dict]:
    """본인 분석 문서면 반환(작사 안전 메모용), 아니면 None. Never raises."""
    try:
        if not analysis_id or not ObjectId.is_valid(analysis_id):
            return None
        q = {"_id": ObjectId(analysis_id)}
        if user_id:
            q["user_id"] = str(user_id)
        elif guest_device:
            q["guest_device"] = guest_device
        else:
            return None
        return await get_mongo().story_analyses.find_one(
            q, {"result.book": 1, "result.picks": 1, "result.twist": 1, "photos": 1, "source": 1})
    except Exception as e:  # noqa: BLE001
        logger.warning("[StoryRead] lyrics_hook failed %s", type(e).__name__)
        return None


async def mark_used(analysis_id: str, pick: Optional[str], lyrics_id: Optional[str]) -> None:
    try:
        await get_mongo().story_analyses.update_one(
            {"_id": ObjectId(analysis_id)},
            {"$set": {"used_pick": (pick or "custom")[:12], "lyrics_id": lyrics_id, "used_at": datetime.now(timezone.utc)}},
        )
    except Exception as e:  # noqa: BLE001
        logger.warning("[StoryRead] mark_used failed %s", type(e).__name__)

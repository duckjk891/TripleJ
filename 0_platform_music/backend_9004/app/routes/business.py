import asyncio
"""
Business (고객사) management & ad system routes.
"""

import gzip
import io
import json
import logging
import mimetypes
import time
import uuid as uuid_lib
from datetime import datetime, timezone, timedelta
from functools import lru_cache
from typing import Optional

from bson import ObjectId
from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel

from ..auth import get_current_user, get_current_user_optional
from ..config import settings
from ..database.mongodb import get_mongo
from ..database.minio import get_minio
from ..database.postgres import get_pg
from ..models.user import is_under_14
from ..services import kids_policy  # v3.232 F8 — 어린이 광고 링크·가격 제거(킬 스위치 OFF 면 no-op)

# v3.232 F8 — 어린이 응답에서 null 로 바꾸는 키(키는 유지 — 앱 필터·정렬 호환). 목록·이미지는 그대로(D9).
_KIDS_AD_LINK_KEYS = ("product_url", "link_url", "price_krw")


def _kids_strip_ad_links(items: list) -> int:
    """어린이 응답용 — 구매 링크·가격 키를 None 으로(존재하는 키만). 바꾼 항목 수 반환."""
    n = 0
    for it in items:
        touched = False
        for k in _KIDS_AD_LINK_KEYS:
            if k in it and it[k] is not None:
                it[k] = None
                touched = True
        if touched:
            n += 1
    return n

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/business")

MAX_AD_IMAGE_SIZE = 10 * 1024 * 1024  # 10MB
ALLOWED_IMAGE_TYPES = {"image/jpeg", "image/png", "image/gif", "image/webp"}
ALLOWED_AD_CATEGORIES = {"상의", "하의", "신발", "모자", "가방", "장소"}  # v3.206: 모자·가방 카테고리 개방(악세서리 커스텀)

# 인구통계 분포 소수 버킷 마스킹 기준 (미만이면 "기타(소수)" 합산)
MIN_DEMO_BUCKET = 5
ALLOWED_AD_GENDERS = {"남성용", "여성용", "공용"}
WEBAPP_URL = "https://app.maidol.ai.kr"  # v3.385 — 광고주 대시보드에서 곡 열기(?track=…&view=outfit)
WORN_SONGS_PER_ITEM = 20  # v3.385 — 채널·옷마다 보여 줄 곡 수 상한
DASHBOARD_ITEMS_MAX = 500  # v3.379 대시보드 상품별 표 최대 행(합계는 전체 상품 기준)


# ---------------------------------------------------------------------------
# Permission helpers
# ---------------------------------------------------------------------------

async def require_business(user=Depends(get_current_user)):
    if user.get("role") not in ("customer", "admin"):
        raise HTTPException(403, "고객사 권한이 필요합니다.")
    _kick_import_resume()  # v3.381 — 재기동으로 멈춘 대량 등록 이어서(2분에 한 번 확인)
    return user


async def _verified_user_ids(conn) -> list:
    """PG users.is_verified=TRUE 인 유저 id(text) 목록.

    verified_only 대시보드 필터용 — 엔드포인트당 1회 조회해 재사용한다.
    """
    rows = await conn.fetch("SELECT id::text FROM users WHERE is_verified IS TRUE")
    return [row["id"] for row in rows]


def _serialize_doc(doc: dict) -> dict:
    """Convert MongoDB document for JSON serialisation."""
    if doc is None:
        return None
    doc["id"] = str(doc.pop("_id"))
    for key in ("created_at", "updated_at"):
        if key in doc and isinstance(doc[key], datetime):
            doc[key] = doc[key].isoformat()
    return doc


# ---------------------------------------------------------------------------
# 1. Business Profile
# ---------------------------------------------------------------------------

def _pw_fingerprint(password_hash: Optional[str]) -> str:
    """v3.379 — 임시 비밀번호 발급 시점의 해시 지문(해시 자체는 저장하지 않음)."""
    import hashlib

    return hashlib.sha256((password_hash or "").encode()).hexdigest()[:16]


@router.get("/profile")
async def get_profile(user=Depends(require_business), conn=Depends(get_pg)):
    mongo = get_mongo()
    doc = await mongo.business_profiles.find_one({"user_id": user["id"]})
    # v3.379 — 임시 비밀번호 표식: 이메일 코드 재설정 등으로 비밀번호가 이미 바뀌었으면(지문 불일치) 표식을 지운다.
    if doc and doc.get("must_change_password"):
        try:
            import uuid as _uuid

            cur = await conn.fetchval("SELECT password_hash FROM users WHERE id = $1", _uuid.UUID(str(user["id"])))
            if doc.get("temp_pw_fp") and _pw_fingerprint(cur) != doc.get("temp_pw_fp"):
                await mongo.business_profiles.update_one(
                    {"_id": doc["_id"]},
                    {"$unset": {"must_change_password": "", "temp_pw_fp": ""},
                     "$set": {"password_changed_at": datetime.now(timezone.utc)}},
                )
                doc.pop("must_change_password", None)
                logger.info("[business] temp pw flag cleared (changed elsewhere) user=%s", str(user["id"])[:8])
        except Exception:
            logger.warning("[business] temp pw check failed user=%s", str(user["id"])[:8], exc_info=True)
    if doc:
        doc.pop("temp_pw_fp", None)
        doc.pop("created_by_admin", None)
    if not doc:
        now = datetime.now(timezone.utc)
        new_profile = {
            "user_id": user["id"],
            "company_name": "",
            "industry": "",
            "contact_name": "",
            "contact_phone": "",
            "created_at": now,
            "updated_at": now,
        }
        result = await mongo.business_profiles.insert_one(new_profile)
        new_profile["_id"] = result.inserted_id
        doc = new_profile
    return _serialize_doc(doc)


class ProfileUpdate(BaseModel):
    company_name: Optional[str] = None
    industry: Optional[str] = None
    contact_name: Optional[str] = None
    contact_phone: Optional[str] = None


@router.put("/profile")
async def update_profile(
    body: ProfileUpdate,
    user=Depends(require_business),
):
    mongo = get_mongo()
    update_fields = {"updated_at": datetime.now(timezone.utc)}
    if body.company_name is not None:
        update_fields["company_name"] = body.company_name
    if body.industry is not None:
        update_fields["industry"] = body.industry
    if body.contact_name is not None:
        update_fields["contact_name"] = body.contact_name
    if body.contact_phone is not None:
        update_fields["contact_phone"] = body.contact_phone

    result = await mongo.business_profiles.update_one(
        {"user_id": user["id"]},
        {"$set": update_fields},
    )
    if result.matched_count == 0:
        # Auto-create if not exists
        now = datetime.now(timezone.utc)
        new_profile = {
            "user_id": user["id"],
            # v3.379 — 미정의 변수(company_name 등) NameError 수정: 요청 본문 값 사용
            "company_name": body.company_name or "",
            "industry": body.industry or "",
            "contact_name": body.contact_name or "",
            "contact_phone": body.contact_phone or "",
            "created_at": now,
            "updated_at": now,
        }
        await mongo.business_profiles.insert_one(new_profile)

    doc = await mongo.business_profiles.find_one({"user_id": user["id"]})
    if doc:
        doc.pop("temp_pw_fp", None)
        doc.pop("created_by_admin", None)
    return _serialize_doc(doc)


# ---------------------------------------------------------------------------
# 2. Ad Items CRUD
# ---------------------------------------------------------------------------

def _upload_ad_image(contents: bytes, content_type: str, user_id: str) -> str:
    """Upload ad image to MinIO and return object_name."""
    ext_map = {"image/jpeg": ".jpg", "image/png": ".png", "image/gif": ".gif", "image/webp": ".webp"}
    ext = ext_map.get(content_type, ".jpg")
    object_name = f"ads/{user_id}/{uuid_lib.uuid4().hex}{ext}"

    minio_client = get_minio()
    minio_client.put_object(
        bucket_name=settings.minio_bucket_images,
        object_name=object_name,
        data=io.BytesIO(contents),
        length=len(contents),
        content_type=content_type,
    )
    return object_name


@router.post("/ads", status_code=201)
async def create_ad_item(
    image: UploadFile = File(...),
    name: str = Form(...),
    product_url: str = Form(...),
    category: str = Form(...),
    gender: str = Form(...),
    brand: str = Form(""),
    product_name: str = Form(""),
    color: str = Form(""),
    user=Depends(require_business),
):
    logger.info(
        "[business] create ad user=%s cat=%s gender=%s brand=%s color=%s",
        str(user["id"])[:8], category, gender, brand, color,
    )
    if category not in ALLOWED_AD_CATEGORIES:
        return JSONResponse(
            status_code=400,
            content={"error": f"허용되지 않는 카테고리입니다. 허용값: {', '.join(sorted(ALLOWED_AD_CATEGORIES))}"},
        )
    if gender not in ALLOWED_AD_GENDERS:
        return JSONResponse(
            status_code=400,
            content={"error": f"허용되지 않는 성별입니다. 허용값: {', '.join(sorted(ALLOWED_AD_GENDERS))}"},
        )

    contents = await image.read()
    if len(contents) > MAX_AD_IMAGE_SIZE:
        return JSONResponse(status_code=400, content={"error": "이미지 크기는 10MB 이하여야 합니다."})

    content_type = image.content_type or "image/jpeg"
    if content_type not in ALLOWED_IMAGE_TYPES:
        return JSONResponse(status_code=400, content={"error": "지원하지 않는 이미지 형식입니다."})

    object_name = _upload_ad_image(contents, content_type, user["id"])
    await _thumb_best_effort(contents, object_name)  # v3.381

    now = datetime.now(timezone.utc)
    mongo = get_mongo()
    doc = {
        "user_id": user["id"],
        "name": name,
        "image_object_name": object_name,
        "product_url": product_url,
        "category": category,
        "gender": gender,
        "brand": brand,
        "product_name": product_name,
        "color": color,
        "is_active": True,
        "created_at": now,
        "updated_at": now,
    }
    result = await mongo.ad_items.insert_one(doc)
    doc["_id"] = result.inserted_id

    return _serialize_doc(doc)


AD_LIST_MAX_LIMIT = 100  # v3.379 광고주 사이트 목록 한 쪽 최대
AD_LIST_STATUSES = {"active", "inactive", "hidden"}


def _ad_list_query(user_id: str, category: Optional[str], q: Optional[str], status: Optional[str]) -> dict:
    """v3.379 — 광고주 상품 목록 필터(카테고리·이름 검색·노출 상태). 검색어는 정규식 이스케이프."""
    import re as _re

    query: dict = {"user_id": user_id}
    if category is not None:
        query["category"] = category
    q = (q or "").strip()[:50]
    if q:
        pat = {"$regex": _re.escape(q), "$options": "i"}
        query["$or"] = [{"name": pat}, {"product_name": pat}, {"brand": pat}]
    if status == "active":
        query["is_active"] = {"$ne": False}
        query["admin_hidden"] = {"$ne": True}
    elif status == "inactive":
        query["is_active"] = False
    elif status == "hidden":
        query["admin_hidden"] = True
    return query


@router.get("/ads")
async def list_ad_items(
    category: Optional[str] = Query(None),
    page: Optional[int] = Query(None, ge=1),
    limit: int = Query(40, ge=1, le=AD_LIST_MAX_LIMIT),
    q: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    gender: Optional[str] = Query(None),
    sub: Optional[str] = Query(None, max_length=30),
    color: Optional[str] = Query(None, max_length=30),
    sort: Optional[str] = Query(None),
    stats_period: str = Query("monthly", regex="^(daily|weekly|monthly)$"),
    user=Depends(require_business),
    conn=Depends(get_pg),
):
    """광고주 상품 목록.

    page 미지정 = 기존 동작(최신 200개, {"items"}) 그대로. v3.379 광고주 사이트는 page 를 보내
    쪽 나누기·검색(q)·상태(status=active|inactive|hidden)와 total·counts 를 받는다.
    """
    if category is not None and category not in ALLOWED_AD_CATEGORIES:
        return JSONResponse(
            status_code=400,
            content={"error": f"허용되지 않는 카테고리입니다. 허용값: {', '.join(sorted(ALLOWED_AD_CATEGORIES))}"},
        )
    if status is not None and status not in AD_LIST_STATUSES:
        return JSONResponse(status_code=400, content={"error": "상태 값이 올바르지 않습니다."})

    if gender is not None and gender not in ALLOWED_AD_GENDERS:
        return JSONResponse(status_code=400, content={"error": "대상 값이 올바르지 않습니다."})
    if sort is not None and sort not in AD_LIST_SORTS:
        return JSONResponse(status_code=400, content={"error": "정렬 값이 올바르지 않습니다."})

    mongo = get_mongo()
    # v3.381 — 광고주 사이트 새 목록(세부 종류·색상·대상 필터, 성과 정렬, 상품별 성과)은 sort 를 보낼 때만.
    if page is not None and sort is not None:
        return await _ad_list_rich(user["id"], conn, category, q, status, gender, sub, color, sort, page, limit, stats_period)
    if page is None:
        query = {"user_id": user["id"]}
        if category is not None:
            query["category"] = category
        cursor = mongo.ad_items.find(query).sort("created_at", -1)
        items = await cursor.to_list(length=200)
        return {"items": [_serialize_doc(item) for item in items]}

    query = _ad_list_query(user["id"], category, q, status)
    total = await mongo.ad_items.count_documents(query)
    cursor = mongo.ad_items.find(query).sort([("created_at", -1), ("_id", -1)]).skip((page - 1) * limit).limit(limit)
    items = await cursor.to_list(length=limit)
    base = {"user_id": user["id"]}
    counts = {
        "all": await mongo.ad_items.count_documents(base),
        "active": await mongo.ad_items.count_documents({**base, "is_active": {"$ne": False}, "admin_hidden": {"$ne": True}}),
        "hidden": await mongo.ad_items.count_documents({**base, "admin_hidden": True}),
    }
    logger.info(
        "[business] list ads user=%s page=%d limit=%d total=%d qlen=%d status=%s",
        str(user["id"])[:8], page, limit, total, len((q or "").strip()), status,
    )
    return {
        "items": [_serialize_doc(item) for item in items],
        "total": total,
        "page": page,
        "limit": limit,
        "counts": counts,
    }


@router.get("/ads/item/{item_id}")
async def get_ad_item(item_id: str, user=Depends(require_business)):
    """v3.379 — 광고주 상품 1개(상품별 성과 화면 머리글용). 소유자만.

    경로를 /ads/{item_id} 로 두면 아래에 등록된 공개 GET /ads/active·/ads/catalog 를 가로채므로 /ads/item/ 아래에 둔다.
    """
    if not ObjectId.is_valid(item_id):
        return JSONResponse(status_code=404, content={"error": "아이템을 찾을 수 없습니다."})
    doc = await get_mongo().ad_items.find_one({"_id": ObjectId(item_id), "user_id": user["id"]})
    if not doc:
        return JSONResponse(status_code=404, content={"error": "아이템을 찾을 수 없습니다."})
    return _serialize_doc(doc)


@router.put("/ads/{item_id}")
async def update_ad_item(
    item_id: str,
    name: Optional[str] = Form(None),
    product_url: Optional[str] = Form(None),
    category: Optional[str] = Form(None),
    gender: Optional[str] = Form(None),
    brand: Optional[str] = Form(None),
    product_name: Optional[str] = Form(None),
    color: Optional[str] = Form(None),
    image: Optional[UploadFile] = File(None),
    user=Depends(require_business),
):
    logger.info(
        "[business] update ad item=%s user=%s brand=%s color=%s",
        item_id, str(user["id"])[:8], brand, color,
    )
    if not ObjectId.is_valid(item_id):
        return JSONResponse(status_code=400, content={"error": "유효하지 않은 아이템 ID입니다."})

    if category is not None and category not in ALLOWED_AD_CATEGORIES:
        return JSONResponse(
            status_code=400,
            content={"error": f"허용되지 않는 카테고리입니다. 허용값: {', '.join(sorted(ALLOWED_AD_CATEGORIES))}"},
        )
    if gender is not None and gender not in ALLOWED_AD_GENDERS:
        return JSONResponse(
            status_code=400,
            content={"error": f"허용되지 않는 성별입니다. 허용값: {', '.join(sorted(ALLOWED_AD_GENDERS))}"},
        )

    mongo = get_mongo()
    doc = await mongo.ad_items.find_one({"_id": ObjectId(item_id), "user_id": user["id"]})
    if not doc:
        return JSONResponse(status_code=404, content={"error": "아이템을 찾을 수 없습니다."})

    update_fields = {"updated_at": datetime.now(timezone.utc)}

    if name is not None:
        update_fields["name"] = name
    if product_url is not None:
        update_fields["product_url"] = product_url
    if gender is not None:
        update_fields["gender"] = gender
    if category is not None:
        update_fields["category"] = category
    if brand is not None:
        update_fields["brand"] = brand
    if product_name is not None:
        update_fields["product_name"] = product_name
    if color is not None:
        update_fields["color"] = color

    if image is not None:
        contents = await image.read()
        if len(contents) > MAX_AD_IMAGE_SIZE:
            return JSONResponse(status_code=400, content={"error": "이미지 크기는 10MB 이하여야 합니다."})
        content_type = image.content_type or "image/jpeg"
        if content_type not in ALLOWED_IMAGE_TYPES:
            return JSONResponse(status_code=400, content={"error": "지원하지 않는 이미지 형식입니다."})

        # Remove old image from MinIO (best effort)
        old_object = doc.get("image_object_name")
        if old_object:
            try:
                minio_client = get_minio()
                minio_client.remove_object(settings.minio_bucket_images, old_object)
            except Exception:
                pass

        object_name = _upload_ad_image(contents, content_type, user["id"])
        await _thumb_best_effort(contents, object_name)  # v3.381
        update_fields["image_object_name"] = object_name

    await mongo.ad_items.update_one(
        {"_id": ObjectId(item_id)},
        {"$set": update_fields},
    )

    updated = await mongo.ad_items.find_one({"_id": ObjectId(item_id)})
    return _serialize_doc(updated)


@router.delete("/ads/{item_id}")
async def delete_ad_item(
    item_id: str,
    user=Depends(require_business),
):
    if not ObjectId.is_valid(item_id):
        return JSONResponse(status_code=400, content={"error": "유효하지 않은 아이템 ID입니다."})

    mongo = get_mongo()
    doc = await mongo.ad_items.find_one({"_id": ObjectId(item_id), "user_id": user["id"]})
    if not doc:
        return JSONResponse(status_code=404, content={"error": "아이템을 찾을 수 없습니다."})

    # Remove image from MinIO
    old_object = doc.get("image_object_name")
    if old_object:
        try:
            minio_client = get_minio()
            minio_client.remove_object(settings.minio_bucket_images, old_object)
        except Exception:
            pass

    await mongo.ad_items.delete_one({"_id": ObjectId(item_id)})
    return {"message": "아이템이 삭제되었습니다.", "item_id": item_id}


@router.patch("/ads/{item_id}/toggle")
async def toggle_ad_item(
    item_id: str,
    user=Depends(require_business),
):
    if not ObjectId.is_valid(item_id):
        return JSONResponse(status_code=400, content={"error": "유효하지 않은 아이템 ID입니다."})

    mongo = get_mongo()
    doc = await mongo.ad_items.find_one({"_id": ObjectId(item_id), "user_id": user["id"]})
    if not doc:
        return JSONResponse(status_code=404, content={"error": "아이템을 찾을 수 없습니다."})

    new_status = not doc.get("is_active", True)
    await mongo.ad_items.update_one(
        {"_id": ObjectId(item_id)},
        {"$set": {"is_active": new_status, "updated_at": datetime.now(timezone.utc)}},
    )

    msg = "광고가 활성화되었습니다." if new_status else "광고가 비활성화되었습니다."
    return {"message": msg, "item_id": item_id, "is_active": new_status}


# ---------------------------------------------------------------------------
# 2-b. v3.379 광고주 사이트(business.maidol.ai.kr) — 세션 연장·비밀번호·입점 문의
# ---------------------------------------------------------------------------
# must_change_password: 관리자 웹이 발급한 임시 비밀번호 계정 표식(Mongo business_profiles).
# 광고주 사이트는 GET /profile 의 must_change_password 가 true 면 새 비밀번호 화면부터 보여 준다.

INQUIRY_HOURLY_LIMIT = 5          # 같은 IP 1시간 최대 문의 수
INQUIRY_RETENTION_SECONDS = 365 * 24 * 3600  # 문의 1년 보관 후 자동 삭제
_INQUIRY_TTL_READY = False
INQUIRY_FIELD_LIMITS = {
    "company": 100, "contact_name": 50, "email": 120, "phone": 40, "channel_url": 300, "message": 2000,
}


class BusinessPasswordBody(BaseModel):
    current_password: str
    new_password: str


class InquiryBody(BaseModel):
    company: str = ""
    contact_name: str = ""
    email: str = ""
    phone: str = ""
    channel_url: str = ""
    message: str = ""
    agree: bool = False
    website: str = ""  # 봇 함정(화면에 안 보이는 칸) — 값이 있으면 저장하지 않고 성공처럼 응답


def _inquiry_ip_hash(request: Request) -> str:
    """nginx X-Real-IP($remote_addr — 위조 불가) 우선. 원문 대신 해시만 저장·사용."""
    import hashlib

    ip = (request.headers.get("x-real-ip") or "").strip() or (request.client.host if request.client else "")
    return hashlib.sha256(f"biz-inq:{ip}".encode()).hexdigest()[:24]


@router.post("/session/refresh")
async def refresh_business_session(user=Depends(require_business), conn=Depends(get_pg)):
    """광고주 사이트 자동 로그인 — 유효한 토큰으로 새 7일 토큰·세션 재발급(관리자 웹 /admin/session/refresh 와 같은 방식).

    DB 의 현재 role·정지·계정 상태를 다시 확인한다(권한 회수·정지 계정은 연장 불가).
    """
    from .auth import _create_token, _save_session
    import uuid as _uuid

    try:
        uid = _uuid.UUID(str(user["id"]))
    except (ValueError, KeyError, TypeError):
        return JSONResponse(status_code=401, content={"error": "세션이 만료되었습니다. 다시 로그인해주세요."})
    row = await conn.fetchrow(
        "SELECT id, email, nickname, profile_image, role, is_banned, account_status FROM users WHERE id = $1", uid,
    )
    role = (row["role"] or "user") if row else "user"
    if (not row or role not in ("customer", "admin") or row["is_banned"]
            or (row["account_status"] or "active") != "active"):
        return JSONResponse(status_code=403, content={"error": "고객사 권한이 필요합니다."})
    user_id = str(row["id"])
    token = _create_token(user_id, row["email"], row["nickname"], role)
    await _save_session(user_id, row["email"], row["nickname"], row["profile_image"], role=role)
    logger.info("[business] session refresh user=%s", user_id[:8])
    return {
        "token": token,
        "user": {"id": user_id, "email": row["email"], "nickname": row["nickname"], "role": role},
    }


@router.post("/password")
async def change_business_password(body: BusinessPasswordBody, user=Depends(require_business), conn=Depends(get_pg)):
    """광고주 비밀번호 변경 — 앱의 POST /api/auth/me/password 규칙·검증을 그대로 쓰고, 성공하면
    임시 비밀번호 표식(must_change_password)을 지운다."""
    from .auth import change_my_password, ChangePasswordBody

    res = await change_my_password(
        ChangePasswordBody(current_password=body.current_password, new_password=body.new_password),
        current_user=user, conn=conn,
    )
    if isinstance(res, JSONResponse):
        return res
    await get_mongo().business_profiles.update_one(
        {"user_id": user["id"]},
        {"$unset": {"must_change_password": "", "temp_pw_fp": ""}, "$set": {"password_changed_at": datetime.now(timezone.utc)}},
    )
    logger.info("[business] password changed user=%s", str(user["id"])[:8])
    return res


@router.post("/inquiries", status_code=201)
async def create_inquiry(body: InquiryBody, request: Request, background: BackgroundTasks):
    """입점·광고 문의 접수(무인증) — Mongo business_inquiries 에 저장, 관리자 웹 '광고 문의'에서 확인.

    같은 IP 1시간 INQUIRY_HOURLY_LIMIT 건. 값은 로그에 남기지 않는다(길이만).
    """
    from ..database.redis import get_redis

    data = {k: (getattr(body, k) or "").strip() for k in INQUIRY_FIELD_LIMITS}
    if body.website.strip():
        logger.info("[biz-inquiry] honeypot filled — dropped")
        return {"ok": True}
    if not data["company"] or not data["contact_name"] or not data["email"] or not data["message"]:
        return JSONResponse(status_code=400, content={"error": "회사명·담당자 이름·이메일·문의 내용을 입력해 주세요."})
    if "@" not in data["email"] or "." not in data["email"].split("@")[-1] or " " in data["email"]:
        return JSONResponse(status_code=400, content={"error": "이메일 주소를 다시 확인해 주세요."})
    for k, lim in INQUIRY_FIELD_LIMITS.items():
        if len(data[k]) > lim:
            return JSONResponse(status_code=400, content={"error": "입력한 내용이 너무 길어요. 조금 줄여 주세요."})
    if not body.agree:
        return JSONResponse(status_code=400, content={"error": "개인정보 수집·이용에 동의해 주세요."})

    ip_hash = _inquiry_ip_hash(request)
    try:
        redis = get_redis()
        rl_key = f"biz:inquiry:rl:{ip_hash}"
        n = await redis.incr(rl_key)
        if int(n) == 1:
            await redis.expire(rl_key, 3600)
        if int(n) > INQUIRY_HOURLY_LIMIT:
            logger.info("[biz-inquiry] rate-limited ip=%s n=%s", ip_hash[:8], n)
            return JSONResponse(status_code=429, content={"error": "문의가 너무 자주 접수됐어요. 잠시 후 다시 보내 주세요."})
    except Exception:
        logger.warning("[biz-inquiry] rate limit check failed — continue", exc_info=True)

    global _INQUIRY_TTL_READY
    coll = get_mongo().business_inquiries
    if not _INQUIRY_TTL_READY:
        try:  # 1년 보관(동의 문구와 같음) — 멱등 TTL 인덱스
            await coll.create_index("created_at", expireAfterSeconds=INQUIRY_RETENTION_SECONDS, name="ttl_created_at_1y")
            _INQUIRY_TTL_READY = True
        except Exception:
            logger.warning("[biz-inquiry] ttl index ensure failed", exc_info=True)
    now = datetime.now(timezone.utc)
    res = await coll.insert_one({
        **data,
        "status": "new",
        "ip_hash": ip_hash,
        "consent_at": now,
        "created_at": now,
        "updated_at": now,
    })
    logger.info(
        "[biz-inquiry] created id=%s company_len=%d msg_len=%d",
        str(res.inserted_id)[-6:], len(data["company"]), len(data["message"]),
    )
    # v3.445: 새 문의 알림 메일 — 응답을 보낸 뒤 뒤에서(메일이 실패해도 접수는 그대로)
    from ..services.mailer import send_inquiry_notice

    background.add_task(send_inquiry_notice, data)
    return {"ok": True}


# ---------------------------------------------------------------------------
# 3. Ad Image Proxy
# ---------------------------------------------------------------------------

@router.get("/items/image/{object_name:path}")
async def ad_image_proxy(object_name: str):
    """Proxy ad image from MinIO for external access.

    ads/ prefix 외 객체(profiles/ 등)는 이 문으로 내보내지 않는다 — 버킷 전체
    노출 방지. 모든 광고 이미지는 _upload_ad_image 가 ads/ 아래에만 저장한다.
    """
    if not object_name.startswith("ads/") or ".." in object_name:
        logger.warning("[ad-img] rejected object prefix (len=%d)", len(object_name))
        return JSONResponse(status_code=404, content={"error": "이미지를 찾을 수 없습니다."})
    minio_client = get_minio()

    def _read_sync() -> bytes:
        response = minio_client.get_object(
            bucket_name=settings.minio_bucket_images,
            object_name=object_name,
        )
        try:
            return response.read()
        finally:
            response.close()
            response.release_conn()

    try:
        # v3.275 [perf]: 동기 S3 read 가 이벤트 루프를 막던 결함 — to_thread + 불변 캐시(ads/ 는 uuid 파일명)
        data = await asyncio.to_thread(_read_sync)

        # Determine media type from extension
        media_type = mimetypes.guess_type(object_name)[0] or "image/png"
        return Response(
            content=data, media_type=media_type,
            headers={"Cache-Control": "public, max-age=31536000, immutable"},
        )
    except Exception:
        return JSONResponse(
            status_code=404,
            content={"error": "이미지를 찾을 수 없습니다."},
        )


# ---------------------------------------------------------------------------
# 4. Active Ads (public, no auth required)
# ---------------------------------------------------------------------------

class AdLookupBody(BaseModel):
    """v3.317 착용 아이템 정확 조회 — id 또는 image_object_name 목록(각 최대 50)."""
    ids: Optional[list] = None
    image_object_names: Optional[list] = None


@router.post("/ads/lookup")
async def lookup_ads(body: AdLookupBody):
    """v3.317 (대표 10-09 "대부분의 꾸미기 아이템이 판매종료로 표시 — 실제 판매 중"):
    /ads/active 는 무작위 500개 표본이라(활성 8천여 개) 그 목록에 없는 착용 아이템을 판매종료로 오표시했다.
    착용 아이템만 정확히 조회해 활성 여부(active = is_active·admin_hidden 아님)를 돌려준다. 무인증·읽기 전용.
    """
    ids = [str(x) for x in (body.ids or []) if isinstance(x, str) and ObjectId.is_valid(x)][:50]
    names = [x for x in (body.image_object_names or []) if isinstance(x, str) and x.startswith("ads/") and len(x) <= 300][:50]
    if not ids and not names:
        return {"items": []}
    ors = []
    if ids:
        ors.append({"_id": {"$in": [ObjectId(x) for x in ids]}})
    if names:
        ors.append({"image_object_name": {"$in": names}})
    docs = await get_mongo().ad_items.find({"$or": ors}).to_list(length=200)
    items = []
    for d in docs:
        it = _serialize_doc(d)
        it["active"] = bool(d.get("is_active")) and not d.get("admin_hidden")
        items.append(it)
    logger.info("[AdsLookup] ids=%d names=%d found=%d active=%d", len(ids), len(names), len(items),
                sum(1 for i in items if i["active"]))
    return {"items": items}


@router.get("/ads/active")
async def get_active_ads(
    request: Request,
    category: Optional[str] = Query(None),
    conn=Depends(get_pg),
):
    """Return all active ad items in random order. No auth required.

    Optional query params:
    - category: filter by category (상의, 하의, 신발, 장소)
    """
    if category is not None and category not in ALLOWED_AD_CATEGORIES:
        return JSONResponse(
            status_code=400,
            content={"error": f"허용되지 않는 카테고리입니다. 허용값: {', '.join(sorted(ALLOWED_AD_CATEGORIES))}"},
        )

    # v184: 관리자 강제 숨김(admin_hidden) 제외 — 필드 부재 기존 문서는 $ne 로 통과
    match_filter: dict = {"is_active": True, "admin_hidden": {"$ne": True}}
    if category is not None:
        match_filter["category"] = category

    mongo = get_mongo()
    # v148: 카탈로그 규모 확대(플랫폼별 실데이터 대량 등록)로 샘플 상한 100→500 상향.
    # 컬렉션이 500 미만이면 전량 반환(랜덤 순). 드릴다운/패싯이 전체 아이템을 볼 수 있게 함.
    pipeline = [
        {"$match": match_filter},
        {"$sample": {"size": 500}},
    ]
    items = await mongo.ad_items.aggregate(pipeline).to_list(length=500)
    serialized = [_serialize_doc(item) for item in items]

    # Collect unique user_ids and fetch nicknames from PostgreSQL
    user_ids = list({item["user_id"] for item in serialized if item.get("user_id")})
    nickname_map: dict = {}
    if user_ids:
        rows = await conn.fetch(
            "SELECT id::text, nickname FROM users WHERE id::text = ANY($1::text[])",
            user_ids,
        )
        nickname_map = {row["id"]: row["nickname"] for row in rows}

    for item in serialized:
        item["advertiser_nickname"] = nickname_map.get(item.get("user_id"), "")

    # v3.232 F8 — 어린이(토큰 조용히 디코드 — 세션·DAU 무접촉): 구매 링크·가격만 null. 성인·비로그인 무변화.
    if kids_policy.kids_enabled() and await kids_policy.optional_child_from_request(request):
        n = _kids_strip_ad_links(serialized)
        logger.info("[kids.ads] strip links n=%d route=active", n)
        # 본문 직렬화는 FastAPI 기본(dict 반환)과 같은 jsonable_encoder — 헤더만 캐시 금지 추가
        from fastapi.encoders import jsonable_encoder

        return JSONResponse(
            content=jsonable_encoder({"items": serialized}),
            headers={"Cache-Control": "private, no-store", "Vary": "Authorization"},
        )

    return {"items": serialized}


# ---------------------------------------------------------------------------
# 4-b. v3.227 (D) Catalog — 카테고리 전량 + 서버 계산 sub_category·color_family
# ---------------------------------------------------------------------------
#
# /ads/active 는 $sample 500 랜덤이라 상의·하의(1.4k~1.5k건)는 매번 1/3만 보인다.
# catalog 는 활성·비숨김 전량을 source_rank 순으로, 필요한 필드만 추려 반환한다.
# - 분류는 응답 생성 시 계산(app/services/item_taxonomy.py 순수 함수) — DB 쓰기 없음.
# - gzip: 전역 GZipMiddleware 는 main.py 수정 + 오디오 Range 스트리밍 리스크가 있어
#   쓰지 않고, 이 라우트에서만 Accept-Encoding: gzip 이면 직접 압축한다.
#   (nginx gzip_types 에 JSON 이 없어 기존에는 무압축 — 이미 Content-Encoding 이 붙은
#   응답은 nginx 가 재압축하지 않는다.)
# - /ads/active 는 구버전 앱·PlayerScreen 호환을 위해 그대로 둔다.

CATALOG_CATEGORIES = {"상의", "하의", "신발", "모자", "가방"}
_CATALOG_PROJECTION = {
    "_id": 1, "user_id": 1, "name": 1, "product_name": 1, "brand": 1, "gender": 1,
    "color": 1, "price_krw": 1, "image_object_name": 1, "product_url": 1,
    "seed_source": 1, "source_rank": 1, "created_at": 1, "category": 1,
}
_CATALOG_GZIP_MIN_BYTES = 1024


@lru_cache(maxsize=16384)
def _catalog_classify(category: str, name: str, product_name: str, color: str) -> tuple:
    """(sub_category, display_color, color_family) — 순수 함수 결과 캐시(프로세스 메모리)."""
    from ..services.item_taxonomy import classify_sub_category, clean_color, color_family

    return (
        classify_sub_category(category, name, product_name),
        clean_color(color),
        color_family(color, name, product_name),
    )


def _source_rank_key(doc: dict) -> tuple:
    raw = doc.get("source_rank")
    try:
        rank = int(str(raw).strip())
    except (TypeError, ValueError):
        rank = 10 ** 9  # 순위 없음 → 뒤로
    created = doc.get("created_at")
    ts = created.timestamp() if isinstance(created, datetime) else 0.0
    # 순위 오름차순 → 같은 순위면 최신 먼저 → 그래도 동률이면 _id 오름차순(호출 간 순서 고정)
    return (rank, -ts, str(doc.get("_id") or ""))


def _price_or_none(v):
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)) and v > 0:
        return int(v)
    return None


@router.get("/ads/catalog")
async def get_ads_catalog(
    request: Request,
    category: Optional[str] = Query(None),
):
    """v3.227 — 꾸미기 피커 카탈로그 (인증 없음 — /ads/active 와 동일 공개 범위).

    Query: category ∈ {상의, 하의, 신발, 모자, 가방} (필수).
    Response(JSON, Accept-Encoding: gzip 이면 gzip 본문):
      {category, count, sub_categories:[순서], color_families:[13계열],
       items:[{id, name, product_name, brand, gender, color, color_family,
               sub_category, price_krw|null, image_object_name, product_url,
               source:'brand'|'platform'}]}
    """
    t0 = time.monotonic()
    _kick_import_resume()  # v3.381 — 광고주 대량 등록이 재기동으로 멈췄으면 이어서(2분에 한 번)
    cat = (category or "").strip()
    if cat not in CATALOG_CATEGORIES:
        return JSONResponse(
            status_code=400,
            content={"error": "허용되지 않는 카테고리입니다. 허용값: {}".format(", ".join(sorted(CATALOG_CATEGORIES)))},
        )

    from ..services.item_taxonomy import COLOR_FAMILIES, SUB_CATEGORIES

    mongo = get_mongo()
    docs = await mongo.ad_items.find(
        {"is_active": True, "admin_hidden": {"$ne": True}, "category": cat},
        _CATALOG_PROJECTION,
    ).to_list(length=None)
    docs.sort(key=_source_rank_key)

    # brand 가 비어 있는 문서만 광고주 닉네임으로 폴백 (전량 brand 보유가 일반적 — PG 조회 생략).
    need_nick = sorted({str(d.get("user_id")) for d in docs if not (d.get("brand") or "").strip() and d.get("user_id")})
    nickname_map: dict = {}
    if need_nick:
        try:
            from ..database.postgres import get_pg

            agen = get_pg()
            conn = await agen.__anext__()
            try:
                rows = await conn.fetch(
                    "SELECT id::text, nickname FROM users WHERE id::text = ANY($1::text[])",
                    need_nick,
                )
                nickname_map = {row["id"]: row["nickname"] or "" for row in rows}
            finally:
                await agen.aclose()
        except Exception as e:  # noqa: BLE001 — 폴백 실패는 빈 brand 로 계속
            logger.warning("[Catalog] nickname fallback failed n=%d err=%s", len(need_nick), str(e)[:120])

    items = []
    for d in docs:
        name = d.get("name") or ""
        pname = d.get("product_name") or ""
        sub, disp_color, fam = _catalog_classify(cat, name, pname, d.get("color") or "")
        brand = (d.get("brand") or "").strip() or nickname_map.get(str(d.get("user_id")), "")
        items.append({
            "id": str(d["_id"]),
            "name": name,
            "product_name": pname,
            "brand": brand,
            "gender": d.get("gender") or "",
            "color": disp_color,
            "color_family": fam,
            "sub_category": sub,
            "price_krw": _price_or_none(d.get("price_krw")),
            "image_object_name": d.get("image_object_name") or "",
            "product_url": d.get("product_url") or "",
            "source": "brand" if d.get("seed_source") == "fashion_brands_csv" else "platform",
        })

    # v3.232 F8 — 어린이: 구매 링크·가격만 null(목록·이미지·브랜드 유지 — 의상 피커 보호, D9).
    # 캐시 분리: 서버측 응답 캐시는 없고(HTTP Cache-Control 만), 어린이 응답은 private/no-store +
    # Vary: Authorization 으로 공유·브라우저 캐시에 남기지 않는다. 성인·비로그인 헤더·본문은 원본 그대로.
    _kids_child = kids_policy.kids_enabled() and await kids_policy.optional_child_from_request(request)
    if _kids_child:
        _n = _kids_strip_ad_links(items)
        logger.info("[kids.ads] strip links n=%d route=catalog category=%s", _n, cat)

    payload = {
        "category": cat,
        "count": len(items),
        "sub_categories": SUB_CATEGORIES.get(cat, []),
        "color_families": COLOR_FAMILIES,
        "items": items,
    }
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    headers = {"Vary": "Accept-Encoding", "Cache-Control": "public, max-age=60"}
    if _kids_child:
        headers = {"Vary": "Accept-Encoding, Authorization", "Cache-Control": "private, no-store"}
    accept = (request.headers.get("accept-encoding") or "").lower()
    gz_len = 0
    if "gzip" in accept and len(body) >= _CATALOG_GZIP_MIN_BYTES:
        gz = gzip.compress(body, compresslevel=6)
        gz_len = len(gz)
        headers["Content-Encoding"] = "gzip"
        out = gz
    else:
        out = body
    logger.info(
        "[Catalog] category=%s n=%d bytes=%d gzip=%d ms=%d nick_fallback=%d",
        cat, len(items), len(body), gz_len, int((time.monotonic() - t0) * 1000), len(need_nick),
    )
    return Response(content=out, media_type="application/json", headers=headers)


# ---------------------------------------------------------------------------
# 5. Impression & Click tracking
# ---------------------------------------------------------------------------

@router.post("/ads/{item_id}/impression")
async def record_impression(
    item_id: str,
    user=Depends(get_current_user),
):
    if not ObjectId.is_valid(item_id):
        return JSONResponse(status_code=400, content={"error": "유효하지 않은 아이템 ID입니다."})

    mongo = get_mongo()
    now = datetime.now(timezone.utc)
    six_hours_ago = now - timedelta(hours=6)

    recent = await mongo.ad_impressions.find_one({
        "item_id": item_id,
        "user_id": user.get("id"),
        "timestamp": {"$gte": six_hours_ago},
    })
    if recent:
        return {"status": "duplicate", "message": "6시간 내 중복"}

    await mongo.ad_impressions.insert_one({
        "item_id": item_id,
        "user_id": user.get("id"),
        "timestamp": now,
    })
    return {"message": "노출 기록 완료"}


class ClickBody(BaseModel):
    """Optional click attribution body. 기존 무바디 호출과 호환."""
    track_id: Optional[str] = None
    anon_id: Optional[str] = None  # 비로그인 클릭 추적용 클라이언트 UUID


@router.post("/ads/{item_id}/click")
async def record_click(
    item_id: str,
    body: Optional[ClickBody] = None,
    user=Depends(get_current_user_optional),
):
    if not ObjectId.is_valid(item_id):
        return JSONResponse(status_code=400, content={"error": "유효하지 않은 아이템 ID입니다."})

    # v3.232 F8 — 어린이 클릭은 기록하지 않는다(광고 통계 제외). OFF 면 DB 0회.
    if user is not None and kids_policy.kids_enabled() and await kids_policy.is_child_user(user.get("id")):
        logger.info("[kids.ads] click skipped user=%s", str(user.get("id"))[:8])
        return {"ok": True, "skipped": "child"}

    mongo = get_mongo()
    now = datetime.now(timezone.utc)
    six_hours_ago = now - timedelta(hours=6)

    if user is not None:
        # 로그인 클릭 — 기존과 동일 (user_id 저장 + user_id 기준 6h 가드)
        actor_fields = {"user_id": user.get("id")}
        guard_query = {
            "item_id": item_id,
            "user_id": user.get("id"),
            "timestamp": {"$gte": six_hours_ago},
        }
    else:
        # 익명 클릭 — 유효 UUID anon_id 필수, 없거나 무효면 기록 skip (값 미출력)
        anon_id = body.anon_id if body else None
        anon_valid = False
        if anon_id:
            try:
                uuid_lib.UUID(str(anon_id))
                anon_valid = True
            except (ValueError, TypeError):
                anon_valid = False
        if not anon_valid:
            logger.warning(
                "[adclick] anon click skipped item=%s has_anon_id=%s",
                item_id, bool(anon_id),
            )
            return {"status": "skipped"}
        actor_fields = {"anon_id": anon_id}
        guard_query = {
            "item_id": item_id,
            "anon_id": anon_id,
            "timestamp": {"$gte": six_hours_ago},
        }

    recent = await mongo.ad_clicks.find_one(guard_query)
    if recent:
        return {"status": "duplicate", "message": "6시간 내 중복"}

    doc = {
        "item_id": item_id,
        **actor_fields,
        "timestamp": now,
    }

    # 옵션: track 귀속 태깅 (star_user_id = track uploader)
    track_id = body.track_id if body else None
    if track_id:
        if ObjectId.is_valid(track_id):
            track = await mongo.tracks.find_one(
                {"_id": ObjectId(track_id)}, {"uploader_id": 1}
            )
            if track and track.get("uploader_id"):
                doc["track_id"] = track_id
                doc["star_user_id"] = track["uploader_id"]
                logger.info(
                    "[adclick] attributed item=%s track=%s star=%s",
                    item_id, track_id, str(track["uploader_id"])[:8],
                )
            else:
                logger.warning(
                    "[adclick] track not found, skip attribution item=%s track=%s",
                    item_id, track_id,
                )
        else:
            logger.warning(
                "[adclick] invalid track_id, skip attribution item=%s track=%s",
                item_id, track_id,
            )

    await mongo.ad_clicks.insert_one(doc)
    logger.info("[adclick] recorded item=%s anon=%s", item_id, user is None)
    return {"message": "클릭 기록 완료"}


# ---------------------------------------------------------------------------
# 6. Dashboard
# ---------------------------------------------------------------------------

_KST = timezone(timedelta(hours=9))
_PERIOD_DAYS = {"daily": 1, "weekly": 7, "monthly": 30}


def _kst_today_start() -> datetime:
    """오늘 0시(KST)를 UTC aware 로."""
    now_kst = datetime.now(_KST)
    return now_kst.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)


def _period_start(period: str) -> datetime:
    """기간 시작 — v3.379: 한국 시간 기준 '오늘 / 최근 7일 / 최근 30일'(오늘 포함).

    종전은 UTC 0시(=KST 09시)부터의 오늘, 월요일·1일에 초기화되는 이번 주·이번 달이었다
    (차트 v3.378 과 같은 문제). daily·weekly·monthly 값 이름은 호환을 위해 그대로 둔다.
    """
    days = _PERIOD_DAYS.get(period, 1)
    return _kst_today_start() - timedelta(days=days - 1)


def _chart_days(period: str) -> int:
    """chart_data 일별 점 개수 — 오늘·최근 7일은 7일, 최근 30일은 30일."""
    return 30 if period == "monthly" else 7


def _chart_time_ranges(period: str):
    """Return a list of (label, start, end) tuples — KST 일 단위(v3.379)."""
    today = _kst_today_start()
    n = _chart_days(period)
    ranges = []
    for i in range(n - 1, -1, -1):
        day_start = today - timedelta(days=i)
        label = day_start.astimezone(_KST).strftime("%m-%d")
        ranges.append((label, day_start, day_start + timedelta(days=1)))
    return ranges


async def _worn_counts_by_item(mongo, item_ids: set) -> dict:
    """Returns {item_id: {uploader_id: track_count}} — v3.385 부터 _worn_tracks_by_item 의 곡 수(동작 동일)."""
    by_tracks = await _worn_tracks_by_item(mongo, item_ids)
    return {iid: {uid: len(tids) for uid, tids in per.items()} for iid, per in by_tracks.items()}


async def _worn_tracks_by_item(mongo, item_ids: set) -> dict:
    """공개 트랙 1회 전수 스캔으로 아이템별 착장 스타(업로더)와 그 곡 id 목록 집계.

    Returns {item_id: {uploader_id: [track_id, ...]}} (v3.385 — 광고주 대시보드 '이 옷이 나온 곡' 목록용).
    스냅샷 우선순위는 tracks.py 트랙 상세와 동일:
    완료 mv_job(include_my_character=True) snapshot 우선, 없으면 track snapshot 폴백.
    v3.238 S3(D5) — track snapshot 폴백으로 뽑힌 곡은 곡 상세와 같은 스타일링 노출 판정
    (tracks._styling_visibility — 커버에 곡 아티스트가 있을 때만)을 통과한 곡만 센다. 판정은 item_ids 와
    교집합이 있는 곡만(세션 조회 최소화), 판정 예외 = 제외(곡 상세의 오류 = 미노출과 같은 방향). MV 경로 무변경.
    """
    if not item_ids:
        return {}

    tracks = await mongo.tracks.find(
        {"is_public": True},
        {
            "uploader_id": 1,
            "generation_id": 1,
            "user_character_snapshot.used_items.id": 1,
            # v3.238 S3 — 스타일링 노출 판정 재료(tracks._styling_visibility)
            "cover_image_url": 1,
            "character_id": 1,
            "user_character_snapshot.character_id": 1,
            "user_character_snapshot.sheet_object_name": 1,
            "user_character_snapshot.sheet_object_name_origin": 1,
        },
    ).to_list(length=None)

    # 트랙과 연결된 완료 mv_job 일괄 조회 (_find_completed_mv 와 동일 조건)
    gen_ids = [t.get("generation_id") for t in tracks if t.get("generation_id")]
    mv_map: dict = {}
    if gen_ids:
        mv_jobs = await mongo.mv_jobs.find(
            {
                "audio_generation_id": {"$in": gen_ids},
                "status": "completed",
                "result_music_video_url": {"$exists": True, "$ne": None},
            },
            {
                "audio_generation_id": 1,
                "include_my_character": 1,
                "user_character_snapshot.used_items.id": 1,
            },
        ).to_list(length=None)
        mv_map = {mv.get("audio_generation_id"): mv for mv in mv_jobs}

    result: dict = {}
    for t in tracks:
        uploader_id = t.get("uploader_id")
        if not uploader_id:
            continue

        mv_job = mv_map.get(t.get("generation_id"))
        snap = None
        from_track = False
        if (
            mv_job
            and mv_job.get("include_my_character") is True
            and mv_job.get("user_character_snapshot")
        ):
            snap = mv_job.get("user_character_snapshot")
        elif t.get("user_character_snapshot"):
            snap = t.get("user_character_snapshot")
            from_track = True
        if not snap:
            continue

        used_ids = {
            str(it.get("id"))
            for it in (snap.get("used_items") or [])
            if it.get("id")
        }
        hit_ids = used_ids & item_ids
        if not hit_ids:
            continue
        if from_track:
            # v3.238 S3 — 곡 상세에서 착장이 안 보이는 곡(커버에 곡 아티스트 없음)은 착용곡에서 제외
            try:
                from .tracks import _styling_visibility

                visible, why = await _styling_visibility(mongo, t, None)
            except Exception as e:  # noqa: BLE001
                visible, why = False, "error"
                logger.warning(
                    "[AdWorn] styling check error track=%s err=%s: %s — excluded",
                    str(t.get("_id"))[:8], type(e).__name__, str(e)[:160],
                )
            if not visible:
                logger.info("[AdWorn] styling_hidden track=%s reason=%s", str(t.get("_id"))[:8], why)
                continue
        for iid in hit_ids:
            per_star = result.setdefault(iid, {})
            per_star.setdefault(uploader_id, []).append(str(t.get("_id")))

    return result


async def build_item_stars_data(mongo, conn, user_id, item_id, period, verified_only):
    """아이템별 '스타별 성과' 집계 본문 — v184 순수 추출(ad_item_stars 에서 이동).

    require_business 게이트 때문에 admin 이 라우트를 직접 호출할 수 없어
    admin_ads.py 가 이 함수를 재사용한다(v179 추출 전례). 소유 검증
    ({"user_id": user_id})·JSONResponse 오류 경로 포함 본문 그대로 —
    소유 불일치는 기존과 동일 404. 대외 동작·응답·로그 불변.

    verified_only=true 면 위시/클릭 카운트를 본인인증 유저 행적만으로 집계
    (익명 클릭 제외). worn_count 는 행적이 아니므로 무필터 유지.
    """
    logger.info(
        "[adstars] enter item=%s period=%s user=%s verified_only=%s",
        item_id, period, str(user_id)[:8], verified_only,
    )

    if not ObjectId.is_valid(item_id):
        logger.warning("[adstars] invalid item id item=%s", item_id)
        return JSONResponse(status_code=404, content={"error": "아이템을 찾을 수 없습니다."})

    doc = await mongo.ad_items.find_one(
        {"_id": ObjectId(item_id), "user_id": user_id}, {"_id": 1}
    )
    if not doc:
        logger.warning("[adstars] item not found or not owned item=%s user=%s", item_id, str(user_id)[:8])
        return JSONResponse(status_code=404, content={"error": "아이템을 찾을 수 없습니다."})

    start = _period_start(period)

    # verified_only — 본인인증 유저 id 집합 1회 조회 후 재사용
    verified_ids = await _verified_user_ids(conn) if verified_only else None

    # 1) 착장 (기간 무관 소급, 행적이 아니므로 verified_only 무필터)
    worn_by_item = await _worn_counts_by_item(mongo, {item_id})
    worn_map = worn_by_item.get(item_id, {})
    logger.info("[adstars] worn item=%s stars=%d", item_id, len(worn_map))

    # 2) 위시 (ad_wish_events, action=add, 기간 내)
    wish_match = {
        "item_id": item_id,
        "action": "add",
        "star_user_id": {"$ne": None},
        "timestamp": {"$gte": start},
    }
    if verified_ids is not None:
        wish_match["actor_user_id"] = {"$in": verified_ids}
    wish_pipeline = [
        {"$match": wish_match},
        {"$group": {"_id": "$star_user_id", "count": {"$sum": 1}}},
    ]
    wish_results = await mongo.ad_wish_events.aggregate(wish_pipeline).to_list(length=1000)
    wish_map = {r["_id"]: r["count"] for r in wish_results}
    logger.info("[adstars] wish item=%s stars=%d", item_id, len(wish_map))

    # 3) 클릭 (star_user_id 귀속 클릭, 기간 내 — verified_only 면 익명 anon_id 클릭 자동 제외)
    click_match = {
        "item_id": item_id,
        "star_user_id": {"$ne": None},
        "timestamp": {"$gte": start},
    }
    if verified_ids is not None:
        click_match["user_id"] = {"$in": verified_ids}
    click_pipeline = [
        {"$match": click_match},
        {"$group": {"_id": "$star_user_id", "count": {"$sum": 1}}},
    ]
    click_results = await mongo.ad_clicks.aggregate(click_pipeline).to_list(length=1000)
    click_map = {r["_id"]: r["count"] for r in click_results}
    logger.info("[adstars] click item=%s stars=%d", item_id, len(click_map))

    # 기간 내 star_user_id 미귀속 클릭 수 ({star_user_id: None} 은 missing 도 매치)
    untracked_query = {
        "item_id": item_id,
        "star_user_id": None,
        "timestamp": {"$gte": start},
    }
    if verified_ids is not None:
        untracked_query["user_id"] = {"$in": verified_ids}
    untracked_clicks = await mongo.ad_clicks.count_documents(untracked_query)

    # union → PG nickname join
    star_ids = list(set(worn_map) | set(wish_map) | set(click_map))
    nickname_map: dict = {}
    follower_map: dict = {}
    if star_ids:
        rows = await conn.fetch(
            "SELECT id::text, nickname FROM users WHERE id::text = ANY($1::text[])",
            star_ids,
        )
        nickname_map = {row["id"]: row["nickname"] for row in rows}

        # 스타별 팔로워 수 (한 번의 GROUP BY)
        follower_rows = await conn.fetch(
            "SELECT followee_id::text AS uid, COUNT(*) AS cnt FROM follows "
            "WHERE followee_id::text = ANY($1::text[]) GROUP BY followee_id",
            star_ids,
        )
        follower_map = {row["uid"]: row["cnt"] for row in follower_rows}

    # 스타별 공개 트랙 재생수 합 (한 번의 Mongo 집계)
    plays_map: dict = {}
    if star_ids:
        plays_pipeline = [
            {"$match": {"uploader_id": {"$in": star_ids}, "is_public": True}},
            {"$group": {"_id": "$uploader_id", "plays": {"$sum": {"$ifNull": ["$play_count", 0]}}}},
        ]
        plays_results = await mongo.tracks.aggregate(plays_pipeline).to_list(length=1000)
        plays_map = {r["_id"]: r["plays"] for r in plays_results}
    logger.info(
        "[adstars] enrich item=%s followed_stars=%d played_stars=%d",
        item_id, len(follower_map), len(plays_map),
    )

    def _engagement(uid: str):
        total_plays = plays_map.get(uid, 0)
        if not total_plays:
            return None
        return round((wish_map.get(uid, 0) + click_map.get(uid, 0)) / total_plays, 4)

    stars = [
        {
            "user_id": uid,
            "nickname": nickname_map.get(uid, ""),
            "worn_count": worn_map.get(uid, 0),
            "wish_count": wish_map.get(uid, 0),
            "click_count": click_map.get(uid, 0),
            "follower_count": follower_map.get(uid, 0),
            "total_plays": plays_map.get(uid, 0),
            "engagement_rate": _engagement(uid),
        }
        for uid in star_ids
    ]
    stars.sort(key=lambda s: (-s["click_count"], -s["wish_count"], -s["worn_count"]))

    logger.info(
        "[adstars] done item=%s stars=%d untracked_clicks=%d verified_only=%s",
        item_id, len(stars), untracked_clicks, verified_only,
    )
    return {"stars": stars, "untracked_clicks": untracked_clicks, "verified_only": verified_only}


@router.get("/ads/{item_id}/stars")
async def ad_item_stars(
    item_id: str,
    period: str = Query("daily", regex="^(daily|weekly|monthly)$"),
    verified_only: bool = Query(False),
    user=Depends(require_business),
    conn=Depends(get_pg),
):
    """아이템별 '스타별 성과' 집계 (착장/위시/클릭) — build_item_stars_data 위임(v184)."""
    return await build_item_stars_data(
        get_mongo(), conn, user["id"], item_id, period, verified_only
    )


KST = timezone(timedelta(hours=9))


def _label_keys(track: dict, field: str) -> list:
    """트랙의 genre/mood 값을 카운트 키 목록으로 변환 (list 면 각각, 없으면 '기타')."""
    val = track.get(field)
    if isinstance(val, list):
        keys = [str(v) for v in val if v]
        return keys or ["기타"]
    if val:
        return [str(val)]
    return ["기타"]


async def build_item_insights_data(mongo, conn, user_id, item_id, period, verified_only):
    """아이템별 인사이트 집계 본문 — v184 순수 추출(ad_item_insights 에서 이동).

    admin_ads.py 재사용(v179 추출 전례). 소유 검증({"user_id": user_id})·
    JSONResponse 오류 경로(period 400 포함) 본문 그대로 — 소유 불일치는 기존과
    동일 404. 대외 동작·응답·로그 불변.

    개별 user_id 는 응답에 포함하지 않는다(집계만).
    verified_only=true 면 본인인증 유저의 위시/클릭 이벤트만 집계(익명 클릭 제외)
    — demographics/by_* 분포도 동일 필터가 적용된다.
    """
    if period not in ("daily", "weekly", "monthly"):
        return JSONResponse(
            status_code=400,
            content={"error": "period 는 daily, weekly, monthly 중 하나여야 합니다."},
        )

    logger.info(
        "[adinsights] enter item=%s period=%s user=%s verified_only=%s",
        item_id, period, str(user_id)[:8], verified_only,
    )

    if not ObjectId.is_valid(item_id):
        logger.warning("[adinsights] invalid item id item=%s", item_id)
        return JSONResponse(status_code=404, content={"error": "아이템을 찾을 수 없습니다."})

    doc = await mongo.ad_items.find_one(
        {"_id": ObjectId(item_id), "user_id": user_id}, {"_id": 1}
    )
    if not doc:
        logger.warning(
            "[adinsights] item not found or not owned item=%s user=%s",
            item_id, str(user_id)[:8],
        )
        return JSONResponse(status_code=404, content={"error": "아이템을 찾을 수 없습니다."})

    start = _period_start(period)

    # verified_only — 본인인증 유저 id 집합 1회 조회 후 재사용
    verified_ids = await _verified_user_ids(conn) if verified_only else None

    wish_query = {"item_id": item_id, "action": "add", "timestamp": {"$gte": start}}
    click_query = {"item_id": item_id, "timestamp": {"$gte": start}}
    if verified_ids is not None:
        wish_query["actor_user_id"] = {"$in": verified_ids}
        # user_id $in 조건은 익명(anon_id-only) 클릭도 자동 제외한다
        click_query["user_id"] = {"$in": verified_ids}

    wish_events = await mongo.ad_wish_events.find(
        wish_query,
        {"track_id": 1, "actor_user_id": 1, "timestamp": 1},
    ).to_list(length=None)
    click_events = await mongo.ad_clicks.find(
        click_query,
        {"track_id": 1, "user_id": 1, "timestamp": 1},
    ).to_list(length=None)
    logger.info(
        "[adinsights] events item=%s wishes=%d clicks=%d",
        item_id, len(wish_events), len(click_events),
    )

    # GuardSquad — 만14세 미만 actor(birth_date 기준 만나이) 이벤트는 광고 분석에서
    # 전면 제외 (아동 행적 분석 금지). 이후의 전환/장르/시간대/인구통계 집계 전부에
    # 필터가 적용된다. 로그는 제외 개수만.
    raw_actor_ids = {str(e["actor_user_id"]) for e in wish_events if e.get("actor_user_id")}
    raw_actor_ids |= {str(e["user_id"]) for e in click_events if e.get("user_id")}
    minor_ids: set = set()
    if raw_actor_ids:
        minor_rows = await conn.fetch(
            "SELECT id, birth_date FROM users WHERE id::text = ANY($1::text[]) AND birth_date IS NOT NULL",
            list(raw_actor_ids),
        )
        minor_ids = {str(r["id"]) for r in minor_rows if is_under_14(r["birth_date"])}
    events_before = len(wish_events) + len(click_events)
    if minor_ids:
        wish_events = [e for e in wish_events if str(e.get("actor_user_id")) not in minor_ids]
        click_events = [e for e in click_events if str(e.get("user_id")) not in minor_ids]
    logger.info(
        "[adinsights] minors_excluded=%d",
        events_before - (len(wish_events) + len(click_events)),
    )

    # 1) 위시→클릭 전환
    wishes = len(wish_events)
    clicks = len(click_events)
    wish_to_click = {
        "wishes": wishes,
        "clicks": clicks,
        "rate": round(clicks / wishes, 4) if wishes else None,
    }

    # 2) 장르/무드별 분포 (track_id 있는 이벤트만 트랙 조인, 없으면 '미귀속')
    track_ids = {
        str(e["track_id"])
        for e in (wish_events + click_events)
        if e.get("track_id")
    }
    track_map: dict = {}
    if track_ids:
        obj_ids = [ObjectId(t) for t in track_ids if ObjectId.is_valid(t)]
        if obj_ids:
            tdocs = await mongo.tracks.find(
                {"_id": {"$in": obj_ids}}, {"genre": 1, "mood": 1}
            ).to_list(length=None)
            track_map = {str(t["_id"]): t for t in tdocs}
    logger.info(
        "[adinsights] tracks item=%s referenced=%d resolved=%d",
        item_id, len(track_ids), len(track_map),
    )

    genre_agg: dict = {}
    mood_agg: dict = {}

    def _bump(agg: dict, key: str, idx: int):
        ent = agg.setdefault(key, [0, 0])
        ent[idx] += 1

    for events, idx in ((wish_events, 0), (click_events, 1)):
        for e in events:
            tid = e.get("track_id")
            if not tid:
                _bump(genre_agg, "미귀속", idx)
                _bump(mood_agg, "미귀속", idx)
                continue
            track = track_map.get(str(tid))
            if track is None:
                _bump(genre_agg, "기타", idx)
                _bump(mood_agg, "기타", idx)
                continue
            for key in _label_keys(track, "genre"):
                _bump(genre_agg, key, idx)
            for key in _label_keys(track, "mood"):
                _bump(mood_agg, key, idx)

    def _to_rows(agg: dict) -> list:
        rows = [
            {"key": key, "wishes": ent[0], "clicks": ent[1]}
            for key, ent in agg.items()
        ]
        rows.sort(key=lambda r: (-(r["wishes"] + r["clicks"]), r["key"]))
        return rows

    by_genre = _to_rows(genre_agg)
    by_mood = _to_rows(mood_agg)

    # 3) 시간대/요일별 분포 (UTC → KST 변환 후 버킷팅)
    hour_counts = [0] * 24
    weekday_counts = [0] * 7
    for e in wish_events + click_events:
        ts = e.get("timestamp")
        if not isinstance(ts, datetime):
            continue
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        local = ts.astimezone(KST)
        hour_counts[local.hour] += 1
        weekday_counts[local.weekday()] += 1
    by_hour = [{"hour": h, "count": c} for h, c in enumerate(hour_counts)]
    by_weekday = [{"weekday": d, "count": c} for d, c in enumerate(weekday_counts)]

    # 4) 인구통계 (고유 actor 유저 집합 기준, 집계만 — 개별 id 미포함)
    actor_ids = {e.get("actor_user_id") for e in wish_events}
    actor_ids |= {e.get("user_id") for e in click_events}
    actor_ids.discard(None)

    age_band_agg: dict = {}
    gender_agg: dict = {}
    region_agg: dict = {}
    nationality_agg: dict = {}
    matched_users = 0
    if actor_ids:
        user_rows = await conn.fetch(
            "SELECT birth_date, gender, region, nationality FROM users WHERE id::text = ANY($1::text[])",
            [str(a) for a in actor_ids],
        )
        matched_users = len(user_rows)
        current_year = datetime.now(KST).year
        for row in user_rows:
            birth_date = row["birth_date"]
            if birth_date:
                age = current_year - birth_date.year + 1  # 연 나이 (한국식)
                band = f"{(age // 10) * 10}대" if age >= 10 else "10대 미만"
            else:
                band = "미입력"
            age_band_agg[band] = age_band_agg.get(band, 0) + 1

            gender = row["gender"] if row["gender"] in ("male", "female", "other") else "미입력"
            gender_agg[gender] = gender_agg.get(gender, 0) + 1

            region = row["region"] or "미입력"
            region_agg[region] = region_agg.get(region, 0) + 1

            # GuardSquad — 내/외국인 축 (자기신고, 무효/미입력은 "미입력")
            nationality = row["nationality"] if row["nationality"] in ("domestic", "foreign") else "미입력"
            nationality_agg[nationality] = nationality_agg.get(nationality, 0) + 1
    logger.info(
        "[adinsights] demographics item=%s unique_actors=%d matched=%d",
        item_id, len(actor_ids), matched_users,
    )

    def _count_rows(agg: dict, label_key: str) -> list:
        # k-익명성 보호: 인원이 MIN_DEMO_BUCKET 미만인 버킷은 "기타(소수)" 로 합산
        # (아이템×기간 단위로 쪼개진 분포에서 소수 버킷은 개인 식별 위험이 있음)
        rows = []
        minority_total = 0
        for key, cnt in agg.items():
            if 0 < cnt < MIN_DEMO_BUCKET:
                minority_total += cnt
            else:
                rows.append({label_key: key, "count": cnt})
        if minority_total > 0:
            rows.append({label_key: "기타(소수)", "count": minority_total})
        rows.sort(key=lambda r: (-r["count"], r[label_key]))
        return rows

    demographics = {
        "age_bands": _count_rows(age_band_agg, "band"),
        "genders": _count_rows(gender_agg, "key"),
        "regions": _count_rows(region_agg, "key"),
        "nationalities": _count_rows(nationality_agg, "key"),
        "min_bucket": MIN_DEMO_BUCKET,
    }

    logger.info(
        "[adinsights] done item=%s wishes=%d clicks=%d genres=%d moods=%d",
        item_id, wishes, clicks, len(by_genre), len(by_mood),
    )
    return {
        "period": period,
        "verified_only": verified_only,
        "wish_to_click": wish_to_click,
        "by_genre": by_genre,
        "by_mood": by_mood,
        "by_hour": by_hour,
        "by_weekday": by_weekday,
        "demographics": demographics,
    }


@router.get("/ads/{item_id}/insights")
async def ad_item_insights(
    item_id: str,
    period: str = Query("daily"),
    verified_only: bool = Query(False),
    user=Depends(require_business),
    conn=Depends(get_pg),
):
    """아이템별 전환/장르·무드/시간대/인구통계 인사이트 — build_item_insights_data 위임(v184)."""
    return await build_item_insights_data(
        get_mongo(), conn, user["id"], item_id, period, verified_only
    )


async def _hourly_today(mongo, item_ids, actor_filter):
    """v3.384 — '오늘' 그래프: 오늘 0시(KST)부터 지금까지 시간대별(0시~현재 시) 착장 선택·클릭,
    그리고 비교용 '어제 같은 시각까지' 합계(어제 0시 ~ 지금-24시간). 대표 10-21: 오늘은 시간 단위로."""
    today = _kst_today_start()
    now = datetime.now(timezone.utc)
    cur_hour = now.astimezone(_KST).hour
    hour_key = {"$dateToString": {"format": "%H", "date": "$timestamp", "timezone": "+09:00"}}
    match = {"item_id": {"$in": item_ids}, "timestamp": {"$gte": today, "$lte": now}, **actor_filter}
    imp_rows = await mongo.ad_impressions.aggregate([
        {"$match": match},
        {"$group": {"_id": hour_key, "count": {"$sum": 1}, "unique_users": {"$addToSet": "$user_id"}}},
    ]).to_list(length=None)
    clk_rows = await mongo.ad_clicks.aggregate([
        {"$match": match},
        {"$group": {"_id": hour_key, "count": {"$sum": 1}}},
    ]).to_list(length=None)
    imp_by = {int(r["_id"]): r for r in imp_rows if str(r.get("_id") or "").isdigit()}
    clk_by = {int(r["_id"]): r["count"] for r in clk_rows if str(r.get("_id") or "").isdigit()}
    chart = []
    for h in range(cur_hour + 1):
        imp = (imp_by.get(h) or {}).get("count", 0)
        clk = clk_by.get(h, 0)
        chart.append({
            "label": f"{h}시",
            "impressions": imp,
            "clicks": clk,
            "ctr": round(clk / imp * 100, 2) if imp else 0.0,
            "users": len([u for u in ((imp_by.get(h) or {}).get("unique_users") or []) if u]),
        })
    y_match = {"item_id": {"$in": item_ids}, "timestamp": {"$gte": today - timedelta(days=1), "$lte": now - timedelta(days=1)}, **actor_filter}
    compare = {
        "label": "어제 같은 시각까지",
        "impressions": await mongo.ad_impressions.count_documents(y_match),
        "clicks": await mongo.ad_clicks.count_documents(y_match),
        "until_hour": cur_hour,
    }
    return chart, compare


async def build_dashboard_data(mongo, conn, user_id, period, category, verified_only):
    """대시보드 집계 본문 — v184 순수 추출(business_dashboard 에서 이동).

    require_business 게이트 때문에 admin 이 라우트를 직접 호출할 수 없어
    admin_ads.py 가 이 함수를 재사용한다(v179 추출 전례). category 400 등
    JSONResponse 오류 경로 포함 본문 그대로 — 대외 동작·응답·로그 불변.
    """
    if category is not None and category not in ALLOWED_AD_CATEGORIES:
        return JSONResponse(
            status_code=400,
            content={"error": f"허용되지 않는 카테고리입니다. 허용값: {', '.join(sorted(ALLOWED_AD_CATEGORIES))}"},
        )

    start = _period_start(period)

    # verified_only — 본인인증 유저 id 집합 1회 조회 후 재사용 (익명 클릭 자동 제외)
    verified_ids = await _verified_user_ids(conn) if verified_only else None
    actor_filter = {"user_id": {"$in": verified_ids}} if verified_ids is not None else {}

    # Get ad items for this user (optionally filtered by category)
    item_query = {"user_id": user_id}
    if category is not None:
        item_query["category"] = category
    # v3.379 — 500개 상한 제거(상품 수천 개 계정의 합계가 작게 나오던 문제). 필요한 필드만 읽는다.
    items_cursor = mongo.ad_items.find(
        item_query,
        {"name": 1, "image_object_name": 1, "product_url": 1, "category": 1, "is_active": 1, "admin_hidden": 1},
    )
    items = await items_cursor.to_list(length=None)

    item_ids = [str(item["_id"]) for item in items]

    time_filter = {"timestamp": {"$gte": start}}

    # Aggregate impressions
    imp_pipeline = [
        {"$match": {"item_id": {"$in": item_ids}, **time_filter, **actor_filter}},
        {"$group": {"_id": "$item_id", "count": {"$sum": 1}}},
    ]
    imp_results = await mongo.ad_impressions.aggregate(imp_pipeline).to_list(length=None)
    imp_map = {r["_id"]: r["count"] for r in imp_results}

    # Aggregate clicks
    click_pipeline = [
        {"$match": {"item_id": {"$in": item_ids}, **time_filter, **actor_filter}},
        {"$group": {"_id": "$item_id", "count": {"$sum": 1}}},
    ]
    click_results = await mongo.ad_clicks.aggregate(click_pipeline).to_list(length=None)
    click_map = {r["_id"]: r["count"] for r in click_results}

    total_impressions = sum(imp_map.values())
    total_clicks = sum(click_map.values())
    ctr = (total_clicks / total_impressions * 100) if total_impressions > 0 else 0.0

    # 아이템별 현재 총 담김수 (PG ad_wishlist — verified_only 면 인증 유저 위시만)
    wish_map: dict = {}
    if item_ids:
        try:
            if verified_ids is not None:
                wish_rows = await conn.fetch(
                    "SELECT item_id, COUNT(*) AS cnt FROM ad_wishlist "
                    "WHERE item_id = ANY($1::text[]) AND user_id::text = ANY($2::text[]) "
                    "GROUP BY item_id",
                    item_ids, verified_ids,
                )
            else:
                wish_rows = await conn.fetch(
                    "SELECT item_id, COUNT(*) AS cnt FROM ad_wishlist "
                    "WHERE item_id = ANY($1::text[]) GROUP BY item_id",
                    item_ids,
                )
            wish_map = {row["item_id"]: row["cnt"] for row in wish_rows}
        except Exception:
            logger.exception("[dashboard] wishlist count query failed user=%s", str(user_id)[:8])

    # 아이템별 착장 스타 카운트 (공개 트랙 1회 전수 스캔)
    worn_by_item = await _worn_counts_by_item(mongo, set(item_ids))

    dashboard_items = []
    for item in items:
        iid = str(item["_id"])
        impressions = imp_map.get(iid, 0)
        clicks = click_map.get(iid, 0)
        item_ctr = (clicks / impressions * 100) if impressions > 0 else 0.0
        dashboard_items.append({
            "item_id": iid,
            "name": item.get("name", ""),
            "image_object_name": item.get("image_object_name", ""),
            "product_url": item.get("product_url", ""),
            "impressions": impressions,
            "clicks": clicks,
            "ctr": round(item_ctr, 2),
            "wish_count": wish_map.get(iid, 0),
            "worn_count": sum(worn_by_item.get(iid, {}).values()),
            # v3.379 가산 필드 — 광고주 사이트 표시용
            "category": item.get("category", ""),
            "is_active": item.get("is_active", True) is not False,
            "admin_hidden": bool(item.get("admin_hidden", False)),
        })
    # v3.379 — 성과 순 정렬 후 상위 DASHBOARD_ITEMS_MAX 개만 응답(합계는 전체 기준). item_total = 전체 상품 수.
    item_total = len(dashboard_items)
    dashboard_items.sort(key=lambda d: (-d["clicks"], -d["impressions"], -d["wish_count"], -d["worn_count"]))
    dashboard_items = dashboard_items[:DASHBOARD_ITEMS_MAX]

    total_wishes = sum(wish_map.values())
    total_worn = sum(
        sum(per_star.values()) for per_star in worn_by_item.values()
    )

    # ------------------------------------------------------------------
    # total_users: 활성(비차단) 사용자 수 from PostgreSQL
    # ------------------------------------------------------------------
    try:
        user_count_row = await conn.fetchrow(
            "SELECT COUNT(*) AS cnt FROM users WHERE is_banned IS NOT TRUE"
        )
        total_users = user_count_row["cnt"] if user_count_row else 0
    except Exception:
        total_users = 0

    # ------------------------------------------------------------------
    # chart_data: 시계열 데이터 (period별 시간 범위)
    # ------------------------------------------------------------------
    time_ranges = [] if period == "daily" else _chart_time_ranges(period)
    chart_data = []
    compare = None
    if period == "daily":  # v3.384 — 오늘은 시간대별
        chart_data, compare = await _hourly_today(mongo, item_ids, actor_filter)
    # v3.379 — 날짜마다 2번씩 집계하던 것을 KST 날짜별 묶음 집계 1번씩으로(30일 = 60회 → 2회)
    if time_ranges:
        range_match = {
            "item_id": {"$in": item_ids},
            "timestamp": {"$gte": time_ranges[0][1], "$lt": time_ranges[-1][2]},
            **actor_filter,
        }
        day_key = {"$dateToString": {"format": "%m-%d", "date": "$timestamp", "timezone": "+09:00"}}
        imp_days = await mongo.ad_impressions.aggregate([
            {"$match": range_match},
            {"$group": {"_id": day_key, "count": {"$sum": 1}, "unique_users": {"$addToSet": "$user_id"}}},
        ]).to_list(length=None)
        click_days = await mongo.ad_clicks.aggregate([
            {"$match": range_match},
            {"$group": {"_id": day_key, "count": {"$sum": 1}}},
        ]).to_list(length=None)
        imp_by_day = {r["_id"]: r for r in imp_days}
        click_by_day = {r["_id"]: r["count"] for r in click_days}
        for label, _range_start, _range_end in time_ranges:
            imp_row = imp_by_day.get(label) or {}
            range_impressions = imp_row.get("count", 0)
            range_users = len([u for u in (imp_row.get("unique_users") or []) if u])
            range_clicks = click_by_day.get(label, 0)
            range_ctr = (range_clicks / range_impressions * 100) if range_impressions > 0 else 0.0
            chart_data.append({
                "label": label,
                "impressions": range_impressions,
                "clicks": range_clicks,
                "ctr": round(range_ctr, 2),
                "users": range_users,
            })

    logger.info(
        "[dashboard] done user=%s items=%d verified_only=%s",
        str(user_id)[:8], len(dashboard_items), verified_only,
    )
    return {
        "category": category,
        "verified_only": verified_only,
        "total_impressions": total_impressions,
        "total_clicks": total_clicks,
        "ctr": round(ctr, 2),
        "items": dashboard_items,
        "total_users": total_users,
        "chart_data": chart_data,
        "total_wishes": total_wishes,
        "total_worn": total_worn,
        "item_total": item_total,  # v3.379
        "period_start": start.isoformat(),  # v3.379 — 집계 시작 시각(KST 0시, UTC 표기)
        "chart_unit": "hour" if period == "daily" else "day",  # v3.384
        "compare": compare,  # v3.384 — 오늘: 어제 같은 시각까지 합계(그 외 None)
    }


@router.get("/dashboard")
async def business_dashboard(
    period: str = Query("daily", regex="^(daily|weekly|monthly)$"),
    category: Optional[str] = Query(None),
    verified_only: bool = Query(False),
    user=Depends(require_business),
    conn=Depends(get_pg),
):
    """고객사 대시보드 — build_dashboard_data 위임(v184)."""
    return await build_dashboard_data(
        get_mongo(), conn, user["id"], period, category, verified_only
    )


# ---------------------------------------------------------------------------
# 7. v3.381 광고주 사이트 강화 — 상품 목록(세부 종류·색상·성과 정렬)·한꺼번에 바꾸기·
#    엑셀/CSV 대량 등록(백그라운드·재기동 후 이어서)·브랜드 전체 반응(성비·연령·입힌 아티스트)
# ---------------------------------------------------------------------------
# 모든 기능은 로그인한 광고주 본인 상품(ad_items.user_id == 본인)만 다룬다.
# 세부 종류·색상 계열은 앱 꾸미기 카탈로그와 같은 규칙(_catalog_classify)으로 응답 때 계산 — DB 저장 없음.

import httpx  # noqa: E402 — v3.381 대량 등록 사진 받기

AD_LIST_SORTS = {"recent", "name", "impressions", "clicks", "ctr", "wishes"}
AD_LIST_GENDERS = ALLOWED_AD_GENDERS
BULK_MAX = 20000
_NO_COLOR = "색상 정보 없음"


def _classify_doc(d: dict) -> tuple:
    """(sub_category, color_family) — 앱 카탈로그와 같은 분류."""
    sub, _disp, fam = _catalog_classify(
        d.get("category") or "", d.get("name") or "", d.get("product_name") or "", d.get("color") or ""
    )
    return sub, fam or _NO_COLOR


async def _my_item_rows(user_id: str, category, q, status, gender, sub, color) -> tuple:
    """필터에 맞는 내 상품 [(doc, sub, fam)] + 세부 종류·색상 집계(세부·색상 필터 적용 전)."""
    query = _ad_list_query(user_id, category, q, status)
    if gender:
        query["gender"] = gender
    docs = await get_mongo().ad_items.find(
        query, {"name": 1, "product_name": 1, "category": 1, "color": 1, "created_at": 1}
    ).to_list(length=None)
    rows = []
    sub_counts: dict = {}
    color_counts: dict = {}
    for d in docs:
        s, fam = _classify_doc(d)
        rows.append((d, s, fam))
        if category:
            sub_counts[s] = sub_counts.get(s, 0) + 1
        color_counts[fam] = color_counts.get(fam, 0) + 1
    if sub:
        rows = [r for r in rows if r[1] == sub]
    if color:
        rows = [r for r in rows if r[2] == color]
    return rows, sub_counts, color_counts


async def _item_stats(conn, item_ids: list, start: datetime) -> dict:
    """{item_id: {impressions, clicks, ctr, wishes}} — 기간 내 착장 선택·클릭, 현재 담김 수."""
    if not item_ids:
        return {}
    mongo = get_mongo()
    match = {"item_id": {"$in": item_ids}, "timestamp": {"$gte": start}}
    imp = await mongo.ad_impressions.aggregate([
        {"$match": match}, {"$group": {"_id": "$item_id", "n": {"$sum": 1}}},
    ]).to_list(length=None)
    clk = await mongo.ad_clicks.aggregate([
        {"$match": match}, {"$group": {"_id": "$item_id", "n": {"$sum": 1}}},
    ]).to_list(length=None)
    imp_map = {r["_id"]: r["n"] for r in imp}
    clk_map = {r["_id"]: r["n"] for r in clk}
    wish_map: dict = {}
    try:
        wrows = await conn.fetch(
            "SELECT item_id, COUNT(*) AS cnt FROM ad_wishlist WHERE item_id = ANY($1::text[]) GROUP BY item_id",
            item_ids,
        )
        wish_map = {r["item_id"]: r["cnt"] for r in wrows}
    except Exception:
        logger.warning("[biz381] wish count failed n=%d", len(item_ids), exc_info=True)
    out = {}
    for iid in item_ids:
        i = imp_map.get(iid, 0)
        c = clk_map.get(iid, 0)
        out[iid] = {
            "impressions": i, "clicks": c, "wishes": int(wish_map.get(iid, 0)),
            "ctr": round(c / i * 100, 2) if i else 0.0,
        }
    return out


async def _ad_list_rich(user_id, conn, category, q, status, gender, sub, color, sort, page, limit, stats_period):
    t0 = time.monotonic()
    mongo = get_mongo()
    rows, sub_counts, color_counts = await _my_item_rows(user_id, category, q, status, gender, sub, color)
    total = len(rows)
    start = _period_start(stats_period)
    stats: dict = {}
    if sort in ("impressions", "clicks", "ctr", "wishes"):
        stats = await _item_stats(conn, [str(r[0]["_id"]) for r in rows], start)
        rows.sort(key=lambda r: (
            -stats[str(r[0]["_id"])][sort],
            -stats[str(r[0]["_id"])]["clicks"],
            -(r[0].get("created_at") or datetime.min.replace(tzinfo=timezone.utc)).timestamp(),
        ))
    elif sort == "name":
        rows.sort(key=lambda r: (r[0].get("name") or "").lower())
    else:
        rows.sort(key=lambda r: ((r[0].get("created_at") or datetime.min.replace(tzinfo=timezone.utc)).timestamp(), str(r[0]["_id"])), reverse=True)
    page_rows = rows[(page - 1) * limit: page * limit]
    page_ids = [r[0]["_id"] for r in page_rows]
    full = {d["_id"]: d for d in await mongo.ad_items.find({"_id": {"$in": page_ids}, "user_id": user_id}).to_list(length=None)}
    if not stats:
        stats = await _item_stats(conn, [str(i) for i in page_ids], start)
    items = []
    for d0, s, fam in page_rows:
        d = full.get(d0["_id"])
        if not d:
            continue
        it = _serialize_doc(d)
        it["sub_category"] = s
        it["color_family"] = fam
        it["stats"] = stats.get(it["id"])
        items.append(it)
    base = {"user_id": user_id}
    counts = {
        "all": await mongo.ad_items.count_documents(base),
        "active": await mongo.ad_items.count_documents({**base, "is_active": {"$ne": False}, "admin_hidden": {"$ne": True}}),
        "hidden": await mongo.ad_items.count_documents({**base, "admin_hidden": True}),
    }
    cat_rows = await mongo.ad_items.aggregate([
        {"$match": base}, {"$group": {"_id": {"c": "$category", "g": "$gender"}, "n": {"$sum": 1}}},
    ]).to_list(length=None)
    by_cat: dict = {}
    by_gender: dict = {}
    for r in cat_rows:
        c, g = r["_id"].get("c"), r["_id"].get("g")
        if c:
            by_cat[c] = by_cat.get(c, 0) + r["n"]
        if g:
            by_gender[g] = by_gender.get(g, 0) + r["n"]
    sub_order = SUB_ORDER.get(category or "", [])
    facets = {
        "categories": by_cat,
        "genders": by_gender,
        "subs": [{"key": k, "count": sub_counts[k]} for k in sub_order if sub_counts.get(k)]
        + [{"key": k, "count": v} for k, v in sub_counts.items() if k not in sub_order],
        "colors": sorted(({"key": k, "count": v} for k, v in color_counts.items()), key=lambda x: (x["key"] == _NO_COLOR, -x["count"])),
    }
    logger.info(
        "[biz381] list user=%s total=%d page=%d sort=%s sub=%s color=%s ms=%d",
        str(user_id)[:8], total, page, sort, bool(sub), bool(color), int((time.monotonic() - t0) * 1000),
    )
    return {
        "items": items, "total": total, "page": page, "limit": limit, "counts": counts,
        "facets": facets, "stats_period": stats_period, "stats_start": start.isoformat(),
    }


def _sub_order() -> dict:
    try:
        from ..services.item_taxonomy import SUB_CATEGORIES
        return SUB_CATEGORIES
    except Exception:  # noqa: BLE001
        return {}


SUB_ORDER = _sub_order()


# ---- 한꺼번에 바꾸기 ----

class BulkFilter(BaseModel):
    category: Optional[str] = None
    q: Optional[str] = None
    status: Optional[str] = None
    gender: Optional[str] = None
    sub: Optional[str] = None
    color: Optional[str] = None


class BulkBody(BaseModel):
    action: str  # show | hide | delete
    ids: Optional[list] = None
    filter: Optional[BulkFilter] = None


def _thumb_name(object_name: str) -> Optional[str]:
    """ads/<uid>/<hex>.<ext> → ads/thumb320/<uid>/<hex>.jpg (광고주 사이트 thumbUrl 과 같은 규칙)."""
    if not object_name or not object_name.startswith("ads/") or object_name.startswith("ads/thumb320/"):
        return None
    rest = object_name[4:]
    dot = rest.rfind(".")
    return f"ads/thumb320/{rest[:dot] if dot > 0 else rest}.jpg"


def _remove_objects_sync(names: list) -> int:
    client = get_minio()
    n = 0
    for name in names:
        try:
            client.remove_object(settings.minio_bucket_images, name)
            n += 1
        except Exception:
            pass
    return n


@router.post("/ads/bulk")
async def bulk_ad_items(body: BulkBody, user=Depends(require_business)):
    """내 상품 여러 개를 한꺼번에 노출 켜기(show)·끄기(hide)·삭제(delete).

    ids(고른 상품) 또는 filter(지금 목록 조건에 맞는 상품 전체) 중 하나. 운영 숨김(admin_hidden)은 풀지 않는다.
    """
    if body.action not in ("show", "hide", "delete"):
        return JSONResponse(status_code=400, content={"error": "할 일을 다시 골라 주세요."})
    mongo = get_mongo()
    uid = user["id"]
    if body.ids:
        oids = [ObjectId(i) for i in body.ids[:BULK_MAX] if isinstance(i, str) and ObjectId.is_valid(i)]
    elif body.filter is not None:
        f = body.filter
        if f.category is not None and f.category not in ALLOWED_AD_CATEGORIES:
            return JSONResponse(status_code=400, content={"error": "카테고리를 다시 골라 주세요."})
        if f.status is not None and f.status not in AD_LIST_STATUSES:
            return JSONResponse(status_code=400, content={"error": "노출 상태를 다시 골라 주세요."})
        if f.gender is not None and f.gender not in AD_LIST_GENDERS:
            return JSONResponse(status_code=400, content={"error": "대상을 다시 골라 주세요."})
        rows, _, _ = await _my_item_rows(uid, f.category, f.q, f.status, f.gender, f.sub, f.color)
        oids = [r[0]["_id"] for r in rows][:BULK_MAX]
    else:
        return JSONResponse(status_code=400, content={"error": "바꿀 상품을 골라 주세요."})
    if not oids:
        return {"matched": 0, "changed": 0, "admin_hidden_kept": 0}
    q = {"_id": {"$in": oids}, "user_id": uid}
    now = datetime.now(timezone.utc)
    if body.action in ("show", "hide"):
        res = await mongo.ad_items.update_many(q, {"$set": {"is_active": body.action == "show", "updated_at": now}})
        kept = await mongo.ad_items.count_documents({**q, "admin_hidden": True}) if body.action == "show" else 0
        logger.info("[biz381] bulk %s user=%s matched=%d changed=%d", body.action, str(uid)[:8], res.matched_count, res.modified_count)
        return {"matched": res.matched_count, "changed": res.modified_count, "admin_hidden_kept": kept}
    docs = await mongo.ad_items.find(q, {"image_object_name": 1}).to_list(length=None)
    names = []
    for d in docs:
        obj = d.get("image_object_name")
        if obj:
            names.append(obj)
            t = _thumb_name(obj)
            if t:
                names.append(t)
    res = await mongo.ad_items.delete_many(q)
    asyncio.get_running_loop().run_in_executor(None, _remove_objects_sync, names)
    logger.info("[biz381] bulk delete user=%s deleted=%d", str(uid)[:8], res.deleted_count)
    return {"matched": len(docs), "changed": res.deleted_count, "admin_hidden_kept": 0}


# ---- 엑셀/CSV 대량 등록 ----

BIZ_IMPORT_TAG = "business_import"
BIZ_IMPORT_MAX_FILE = 10 * 1024 * 1024
BIZ_IMPORT_MAX_ROWS = 10000
BIZ_IMPORT_CONCURRENCY = 4
BIZ_IMPORT_CHUNK = 24
BIZ_IMPORT_STALE_SEC = 90
BIZ_IMG_MAX = 10 * 1024 * 1024
_BIZ_UA = "Mozilla/5.0 (compatible; MAIDOL-Business-Import/1.0)"

_IMPORT_COLS = {
    "이름": ["착장에보일이름", "이름", "표시이름", "아이템명", "상품명", "제품명", "name"],
    "상품명": ["판매페이지상품명", "정식상품명", "쇼핑몰상품명", "productname"],
    "카테고리": ["카테고리", "분류", "부위", "종류", "category"],
    "대상": ["대상", "성별", "gender"],
    "브랜드": ["브랜드", "브랜드명", "brand"],
    "색상": ["색상", "컬러", "색", "color"],
    "상품URL": ["상품페이지주소", "상품페이지url", "상품주소", "상품url", "디테일페이지url", "제품url",
               "상품링크", "구매링크", "링크", "url", "producturl"],
    "이미지URL": ["사진주소", "이미지주소", "이미지url", "이미지", "이미지링크", "사진", "사진url", "imageurl"],
}
_COL_ALIAS = {a: std for std, aliases in _IMPORT_COLS.items() for a in aliases}

_CAT_WORDS = {
    "상의": ["상의", "top", "티셔츠", "셔츠", "블라우스", "니트", "스웨터", "후드", "맨투맨", "원피스", "가디건",
            "나시", "아우터", "자켓", "재킷", "코트", "패딩", "점퍼"],
    "하의": ["하의", "bottom", "바지", "팬츠", "청바지", "데님", "스커트", "치마", "반바지", "슬랙스", "조거"],
    "신발": ["신발", "shoes", "슈즈", "운동화", "스니커즈", "부츠", "구두", "로퍼", "샌들", "슬리퍼"],
    "모자": ["모자", "hat", "cap", "캡", "볼캡", "비니", "버킷햇", "햇", "베레모"],
    "가방": ["가방", "bag", "백", "백팩", "크로스백", "토트백", "숄더백", "에코백", "파우치"],
}
_GENDER_WORDS = {
    "남성용": ["남", "남성", "남성용", "남자", "men", "male", "m", "man"],
    "여성용": ["여", "여성", "여성용", "여자", "women", "female", "w", "f", "woman"],
    "공용": ["", "공용", "남녀공용", "유니섹스", "unisex", "u", "all"],
}


def _norm_key(s) -> str:
    import re as _re

    s = str(s or "").strip().lower()
    s = _re.sub(r"\(.*?\)|\*|필수|선택", "", s)
    return _re.sub(r"[\s_\-./]", "", s)


def _parse_category(raw: str) -> tuple:
    """(gender_hint or None, category or None). '여성_상의' 같은 관리자 양식도 받는다."""
    v = (raw or "").strip()
    g_hint = None
    if "_" in v:
        g_raw, v = v.split("_", 1)
        g_hint = _parse_gender(g_raw)
    key = _norm_key(v)
    for cat, words in _CAT_WORDS.items():
        if key in words:
            return g_hint, cat
    return g_hint, None


def _parse_gender(raw: str) -> Optional[str]:
    key = _norm_key(raw)
    for g, words in _GENDER_WORDS.items():
        if key in words:
            return g
    return None


def _xlsx_to_rows(raw: bytes) -> list:
    """첫 시트를 [[셀 문자열]] 로. 외부 라이브러리 없이 표준 zip+xml 로 읽는다(서식·수식 결과값만)."""
    import re as _re
    import zipfile
    import xml.etree.ElementTree as ET

    M = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
    z = zipfile.ZipFile(io.BytesIO(raw))
    for info in z.infolist():
        if info.file_size > 80 * 1024 * 1024:
            raise ValueError("too large")
    names = set(z.namelist())
    shared = []
    if "xl/sharedStrings.xml" in names:
        for si in ET.fromstring(z.read("xl/sharedStrings.xml")).iter(f"{M}si"):
            shared.append("".join(t.text or "" for t in si.iter(f"{M}t")))
    path = "xl/worksheets/sheet1.xml"
    try:
        wb = ET.fromstring(z.read("xl/workbook.xml"))
        first = next(wb.iter(f"{M}sheet"))
        rid = first.get(f"{R}id")
        rels = ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))
        for rel in rels:
            if rel.get("Id") == rid:
                tgt = rel.get("Target") or ""
                path = tgt.lstrip("/") if tgt.startswith("/") else "xl/" + tgt
                break
    except Exception:  # noqa: BLE001 — 표준 위치로 폴백
        pass
    sheet = ET.fromstring(z.read(path))
    out = []
    for row in sheet.iter(f"{M}row"):
        cells = {}
        for c in row.iter(f"{M}c"):
            ref = c.get("r") or ""
            letters = _re.match(r"[A-Z]+", ref)
            if letters:
                col = 0
                for ch in letters.group(0):
                    col = col * 26 + (ord(ch) - 64)
                col -= 1
            else:
                col = len(cells)
            t = c.get("t")
            v = c.find(f"{M}v")
            if t == "s" and v is not None and (v.text or "").isdigit():
                idx = int(v.text)
                val = shared[idx] if idx < len(shared) else ""
            elif t == "inlineStr":
                val = "".join(x.text or "" for x in c.iter(f"{M}t"))
            else:
                val = (v.text or "") if v is not None else ""
                if t is None and _re.fullmatch(r"-?\d+\.0", val):
                    val = val[:-2]
            cells[col] = val
        if cells:
            out.append([cells.get(i, "") for i in range(max(cells) + 1)])
        if len(out) > BIZ_IMPORT_MAX_ROWS + 50:
            break
    return out


def _file_to_rows(raw: bytes, filename: str) -> list:
    import csv as _csv

    if raw[:2] == b"PK" or (filename or "").lower().endswith(".xlsx"):
        return _xlsx_to_rows(raw)
    for enc in ("utf-8-sig", "cp949"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        text = raw.decode("utf-8", errors="replace")
    sample = text[:4096]
    delim = "\t" if sample.count("\t") > sample.count(",") else ","
    return [r for r in _csv.reader(io.StringIO(text), delimiter=delim)]


def _parse_import(raw: bytes, filename: str) -> tuple:
    """파일 → (유효 행, 오류[{line,error}], 전체 행 수). 오류 문구는 광고주에게 그대로 보인다(쉬운 말)."""
    table = _file_to_rows(raw, filename)
    while table and not any(str(c).strip() for c in table[0]):
        table.pop(0)
    if not table:
        return [], [{"line": 1, "error": "파일에 내용이 없어요."}], 0
    header = [_COL_ALIAS.get(_norm_key(h)) for h in table[0]]
    if "이름" not in header and "상품명" in header:
        header = ["이름" if h == "상품명" else h for h in header]
    missing = [c for c in ("카테고리", "상품URL", "이미지URL") if c not in header] + (["이름"] if "이름" not in header else [])
    if missing:
        return [], [{"line": 1, "error": f"첫 줄(제목 줄)에 {', '.join(missing)} 칸이 없어요. 양식을 받아 같은 제목으로 적어 주세요."}], 0
    valid, errors = [], []
    body_rows = table[1:]
    total = 0
    for i, cells in enumerate(body_rows, start=2):
        row = {}
        for idx, std in enumerate(header):
            if std and idx < len(cells) and std not in row:
                row[std] = str(cells[idx] or "").strip()
        if not any(row.values()):
            continue
        total += 1
        if total > BIZ_IMPORT_MAX_ROWS:
            errors.append({"line": i, "error": f"한 번에 {BIZ_IMPORT_MAX_ROWS:,}개까지 올릴 수 있어요. 파일을 나눠 올려 주세요."})
            break
        g_hint, cat = _parse_category(row.get("카테고리", ""))
        if not cat:
            errors.append({"line": i, "error": f"카테고리 '{row.get('카테고리', '')[:20]}'를 알 수 없어요. 상의·하의·신발·모자·가방 중 하나로 적어 주세요."})
            continue
        gender = _parse_gender(row.get("대상", "")) if row.get("대상") else (g_hint or "공용")
        if not gender:
            errors.append({"line": i, "error": f"대상 '{row.get('대상', '')[:20]}'를 알 수 없어요. 남성용·여성용·공용 중 하나로 적어 주세요."})
            continue
        name = (row.get("이름") or row.get("상품명") or "").strip()
        if not name:
            errors.append({"line": i, "error": "착장에 보일 이름이 비어 있어요."})
            continue
        url = (row.get("상품URL") or "").replace("&amp;", "&").strip()
        if not url.lower().startswith(("http://", "https://")):
            errors.append({"line": i, "error": "상품 페이지 주소가 없거나 http(s)로 시작하지 않아요."})
            continue
        img = (row.get("이미지URL") or "").replace("&amp;", "&").strip()
        if not img.lower().startswith(("http://", "https://")):
            errors.append({"line": i, "error": "사진 주소가 없거나 http(s)로 시작하지 않아요."})
            continue
        valid.append({
            "line": i, "name": name[:60], "product_name": (row.get("상품명") or "")[:120] if row.get("이름") else "",
            "category": cat, "gender": gender, "brand": (row.get("브랜드") or "")[:60],
            "color": (row.get("색상") or "")[:30], "product_url": url[:1000], "image_url": img[:2000],
        })
    return valid, errors, total


def _dedupe_key(url: str, color: str) -> str:
    return f"{(url or '').strip().lower()}|{(color or '').strip().lower()}"


async def _dedupe_rows(user_id: str, rows: list, mode: str) -> tuple:
    """같은 파일 안 중복 + 이미 등록된 상품(같은 상품 주소·색상) 제외. replace 면 대량 등록분은 비교에서 뺀다."""
    q = {"user_id": user_id}
    if mode == "replace":
        q["seed_source"] = {"$exists": False}
    existing = set()
    async for d in get_mongo().ad_items.find(q, {"product_url": 1, "color": 1}):
        existing.add(_dedupe_key(d.get("product_url"), d.get("color")))
    seen = set()
    out, dup = [], 0
    for r in rows:
        k = _dedupe_key(r["product_url"], r["color"])
        if k in existing or k in seen:
            dup += 1
            continue
        seen.add(k)
        out.append(r)
    return out, dup


class _ImgErr(Exception):
    pass


async def _public_host_ok(url: str) -> bool:
    """서버 내부·사설망 주소(예: 169.254.169.254, 10.x, localhost)로는 사진을 받으러 가지 않는다."""
    import ipaddress
    from urllib.parse import urlparse

    try:
        p = urlparse(url)
    except Exception:  # noqa: BLE001
        return False
    if p.scheme not in ("http", "https") or not p.hostname:
        return False
    if p.port not in (None, 80, 443):
        return False
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(p.hostname, None)
    except Exception:  # noqa: BLE001
        return False
    if not infos:
        return False
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0])
        except ValueError:
            return False
        if not ip.is_global or ip.is_multicast:
            return False
    return True


async def _download_image(client, url: str) -> tuple:
    from urllib.parse import urljoin

    for _ in range(5):
        if not await _public_host_ok(url):
            raise _ImgErr("사진 주소를 열 수 없어요.")
        async with client.stream("GET", url) as resp:
            if resp.status_code in (301, 302, 303, 307, 308) and resp.headers.get("location"):
                url = urljoin(url, resp.headers["location"])
                continue
            if resp.status_code != 200:
                raise _ImgErr("사진 주소에서 사진을 받지 못했어요.")
            buf = bytearray()
            async for chunk in resp.aiter_bytes():
                buf += chunk
                if len(buf) > BIZ_IMG_MAX:
                    raise _ImgErr("사진이 10MB보다 커요.")
            return bytes(buf)
    raise _ImgErr("사진 주소가 너무 여러 번 다른 곳으로 넘어가요.")


def _prepare_image_sync(data: bytes) -> tuple:
    """(원본 content_type, 확장자, 320px 썸네일 JPEG). 사진이 아니면 _ImgErr."""
    from PIL import Image

    try:
        im = Image.open(io.BytesIO(data))
        fmt = (im.format or "").upper()
        im.load()
    except Exception:  # noqa: BLE001
        raise _ImgErr("사진 파일이 아니거나 읽을 수 없어요.")
    ct, ext = {"JPEG": ("image/jpeg", ".jpg"), "PNG": ("image/png", ".png"), "GIF": ("image/gif", ".gif"),
               "WEBP": ("image/webp", ".webp")}.get(fmt, (None, None))
    if not ct:
        raise _ImgErr("JPG·PNG·GIF·WEBP 사진만 쓸 수 있어요.")
    thumb = None
    try:
        t = im.convert("RGBA")
        bg = Image.new("RGB", t.size, (255, 255, 255))
        bg.paste(t, mask=t.split()[-1])
        bg.thumbnail((320, 320))
        out = io.BytesIO()
        bg.save(out, "JPEG", quality=82, optimize=True)
        thumb = out.getvalue()
    except Exception:  # noqa: BLE001 — 썸네일 실패는 원본으로 대체(광고주 사이트가 원본으로 폴백)
        thumb = None
    return ct, ext, thumb


def _put_object_sync(name: str, data: bytes, ct: str):
    get_minio().put_object(
        bucket_name=settings.minio_bucket_images, object_name=name,
        data=io.BytesIO(data), length=len(data), content_type=ct,
    )


_IMPORT_RUNNING: set = set()
_IMPORT_TASKS: set = set()
_LAST_RESUME_CHECK = 0.0


def _spawn_import(job_id: str):
    task = asyncio.get_running_loop().create_task(_run_biz_import(job_id))
    _IMPORT_TASKS.add(task)
    task.add_done_callback(_IMPORT_TASKS.discard)


async def _run_biz_import(job_id: str):
    """대량 등록 본체 — 사진 받기 → 저장(+썸네일) → 상품 추가. 묶음마다 진행 위치를 저장해 재기동 뒤 이어서 한다."""
    if job_id in _IMPORT_RUNNING:
        return
    _IMPORT_RUNNING.add(job_id)
    mongo = get_mongo()
    jobs = mongo.business_import_jobs
    hb_stop = asyncio.Event()

    async def _heartbeat():
        while not hb_stop.is_set():
            try:
                await jobs.update_one({"_id": job_id}, {"$set": {"heartbeat_at": datetime.now(timezone.utc)}})
            except Exception:  # noqa: BLE001
                pass
            try:
                await asyncio.wait_for(hb_stop.wait(), timeout=20)
            except asyncio.TimeoutError:
                pass

    hb = asyncio.get_running_loop().create_task(_heartbeat())
    try:
        job = await jobs.find_one({"_id": job_id})
        if not job or job.get("status") != "running":
            return
        uid = job["user_id"]
        rows = job.get("rows") or []
        idx = int(job.get("next_index") or 0)
        inserted = int(job.get("inserted") or 0)
        skipped = list(job.get("skipped") or [])
        skipped_count = int(job.get("skipped_count") or 0)
        activate = job.get("activate", True) is not False
        done_lines = set()
        if idx > 0:
            async for d in mongo.ad_items.find({"user_id": uid, "import_job_id": job_id}, {"import_line": 1}):
                done_lines.add(d.get("import_line"))
            logger.info("[biz381] import resume job=%s from=%d already=%d", job_id[:8], idx, len(done_lines))
        sem = asyncio.Semaphore(BIZ_IMPORT_CONCURRENCY)

        async with httpx.AsyncClient(timeout=20, follow_redirects=False, headers={"User-Agent": _BIZ_UA}) as client:

            async def process(row):
                if row["line"] in done_lines:
                    return "ok"
                async with sem:
                    try:
                        data = await _download_image(client, row["image_url"])
                        ct, ext, thumb = await asyncio.to_thread(_prepare_image_sync, data)
                        obj = f"ads/{uid}/{uuid_lib.uuid4().hex}{ext}"
                        await asyncio.to_thread(_put_object_sync, obj, data, ct)
                        if thumb:
                            try:
                                await asyncio.to_thread(_put_object_sync, _thumb_name(obj), thumb, "image/jpeg")
                            except Exception:  # noqa: BLE001
                                pass
                    except _ImgErr as e:
                        return {"line": row["line"], "name": row["name"], "error": str(e)}
                    except Exception as e:  # noqa: BLE001
                        logger.warning("[biz381] import img fail job=%s line=%s err=%s", job_id[:8], row["line"], type(e).__name__)
                        return {"line": row["line"], "name": row["name"], "error": "사진을 받지 못했어요."}
                now = datetime.now(timezone.utc)
                await mongo.ad_items.insert_one({
                    "user_id": uid, "name": row["name"], "image_object_name": obj,
                    "product_url": row["product_url"], "category": row["category"], "gender": row["gender"],
                    "brand": row["brand"], "product_name": row["product_name"], "color": row["color"],
                    "is_active": activate, "seed_source": BIZ_IMPORT_TAG, "import_job_id": job_id,
                    "import_line": row["line"], "created_at": now, "updated_at": now,
                })
                return "ok"

            while idx < len(rows):
                chunk = rows[idx: idx + BIZ_IMPORT_CHUNK]
                results = await asyncio.gather(*(process(r) for r in chunk))
                for r in results:
                    if r == "ok":
                        inserted += 1
                    else:
                        skipped_count += 1
                        if len(skipped) < 300:
                            skipped.append(r)
                idx += len(chunk)
                await jobs.update_one({"_id": job_id}, {"$set": {
                    "next_index": idx, "processed": idx, "inserted": inserted,
                    "skipped": skipped, "skipped_count": skipped_count,
                    "heartbeat_at": datetime.now(timezone.utc),
                }})

        replaced = 0
        if job.get("mode") == "replace" and inserted > 0:
            old_q = {"user_id": uid, "seed_source": {"$exists": True}, "import_job_id": {"$ne": job_id}}
            old = await mongo.ad_items.find(old_q, {"image_object_name": 1}).to_list(length=None)
            names = []
            for d in old:
                if d.get("image_object_name"):
                    names.append(d["image_object_name"])
                    t = _thumb_name(d["image_object_name"])
                    if t:
                        names.append(t)
            res = await mongo.ad_items.delete_many(old_q)
            replaced = res.deleted_count
            await asyncio.to_thread(_remove_objects_sync, names)
        await jobs.update_one({"_id": job_id}, {
            "$set": {"status": "done", "replaced": replaced, "finished_at": datetime.now(timezone.utc)},
            "$unset": {"rows": ""},
        })
        logger.info("[biz381] import done job=%s user=%s inserted=%d skipped=%d replaced=%d",
                    job_id[:8], str(uid)[:8], inserted, skipped_count, replaced)
    except Exception:
        logger.exception("[biz381] import failed job=%s", job_id[:8])
        try:
            await jobs.update_one({"_id": job_id}, {"$set": {
                "status": "failed", "error": "등록 중 문제가 생겨 멈췄어요. 잠시 후 다시 올려 주세요.",
                "finished_at": datetime.now(timezone.utc)}})
        except Exception:  # noqa: BLE001
            pass
    finally:
        hb_stop.set()
        hb.cancel()
        _IMPORT_RUNNING.discard(job_id)


async def _resume_stale_imports():
    """재기동 등으로 멈춘 대량 등록(진행 중인데 심장박동 90초 이상 끊김)을 이어서 실행."""
    try:
        cutoff = datetime.now(timezone.utc) - timedelta(seconds=BIZ_IMPORT_STALE_SEC)
        async for j in get_mongo().business_import_jobs.find(
            {"status": "running", "$or": [{"heartbeat_at": {"$lt": cutoff}}, {"heartbeat_at": {"$exists": False}}]},
            {"_id": 1},
        ):
            if j["_id"] not in _IMPORT_RUNNING:
                logger.info("[biz381] import resume scheduled job=%s", str(j["_id"])[:8])
                _spawn_import(j["_id"])
    except Exception:
        logger.warning("[biz381] resume check failed", exc_info=True)


def _kick_import_resume():
    """가벼운 확인 — 2분에 한 번만 멈춘 대량 등록을 찾는다(광고주·앱 요청 경로에서 호출)."""
    global _LAST_RESUME_CHECK
    now = time.monotonic()
    if now - _LAST_RESUME_CHECK < 120:
        return
    _LAST_RESUME_CHECK = now
    try:
        task = asyncio.get_running_loop().create_task(_resume_stale_imports())
        _IMPORT_TASKS.add(task)
        task.add_done_callback(_IMPORT_TASKS.discard)
    except RuntimeError:
        pass


def _job_public(d: dict) -> dict:
    out = {k: v for k, v in d.items() if k not in ("rows", "user_id", "_id")}
    out["job_id"] = str(d["_id"])
    for k in ("started_at", "finished_at", "heartbeat_at"):
        if isinstance(out.get(k), datetime):
            out[k] = out[k].isoformat()
    return out


@router.post("/ads/import")
async def import_ad_items(
    file: UploadFile = File(...),
    mode: str = Form("append"),
    dry_run: bool = Form(True),
    activate: bool = Form(True),
    user=Depends(require_business),
):
    """엑셀(.xlsx)/CSV 대량 등록. dry_run=true 는 검사 결과만(저장 없음), false 는 백그라운드 등록 시작.

    mode=append: 추가(이미 있는 상품 주소+색상은 건너뜀). mode=replace: 새로 다 넣은 뒤
    예전에 대량으로 올린 내 상품(seed_source 있음)만 지운다 — 한 개씩 직접 등록한 상품은 남는다.
    """
    if mode not in ("append", "replace"):
        return JSONResponse(status_code=400, content={"error": "등록 방식을 다시 골라 주세요."})
    raw = await file.read()
    if len(raw) > BIZ_IMPORT_MAX_FILE:
        return JSONResponse(status_code=400, content={"error": "파일은 10MB까지 올릴 수 있어요. 나눠서 올려 주세요."})
    try:
        valid, errors, total = await asyncio.to_thread(_parse_import, raw, file.filename or "")
    except Exception:
        logger.warning("[biz381] import parse failed user=%s fname_len=%d", str(user["id"])[:8], len(file.filename or ""), exc_info=True)
        return JSONResponse(status_code=400, content={"error": "파일을 읽지 못했어요. 엑셀(.xlsx)이나 CSV로 저장해 다시 올려 주세요."})
    rows, dup = await _dedupe_rows(user["id"], valid, mode)
    by_category: dict = {}
    for r in rows:
        by_category[r["category"]] = by_category.get(r["category"], 0) + 1
    summary = {
        "total_rows": total, "valid_rows": len(valid), "duplicates": dup, "will_insert": len(rows),
        "by_category": by_category, "errors": errors[:200], "error_count": len(errors), "mode": mode,
    }
    if mode == "replace":
        summary["will_replace"] = await get_mongo().ad_items.count_documents(
            {"user_id": user["id"], "seed_source": {"$exists": True}})
    if dry_run:
        logger.info("[biz381] import dry user=%s total=%d ok=%d dup=%d err=%d mode=%s",
                    str(user["id"])[:8], total, len(valid), dup, len(errors), mode)
        return {"dry_run": True, **summary}
    if not rows:
        return JSONResponse(status_code=400, content={"error": "새로 등록할 상품이 없어요.", **summary})
    mongo = get_mongo()
    if await mongo.business_import_jobs.find_one({"user_id": user["id"], "status": "running"}, {"_id": 1}):
        return JSONResponse(status_code=409, content={"error": "이미 등록이 진행 중이에요. 끝난 뒤에 다시 올려 주세요."})
    job_id = uuid_lib.uuid4().hex
    now = datetime.now(timezone.utc)
    await mongo.business_import_jobs.insert_one({
        "_id": job_id, "user_id": user["id"], "status": "running", "mode": mode, "activate": bool(activate),
        "filename": (file.filename or "")[:120], "total": len(rows), "processed": 0, "inserted": 0,
        "skipped": [], "skipped_count": 0, "duplicates": dup, "parse_errors": len(errors),
        "by_category": by_category, "rows": rows, "next_index": 0,
        "started_at": now, "heartbeat_at": now,
    })
    _spawn_import(job_id)
    logger.info("[biz381] import queued job=%s user=%s rows=%d mode=%s", job_id[:8], str(user["id"])[:8], len(rows), mode)
    return {"dry_run": False, "job_id": job_id, **summary}


@router.get("/ads/import-jobs")
async def list_import_jobs_mine(user=Depends(require_business)):
    docs = await get_mongo().business_import_jobs.find(
        {"user_id": user["id"]}, {"rows": 0, "skipped": 0}
    ).sort("started_at", -1).limit(5).to_list(length=5)
    return {"jobs": [_job_public(d) for d in docs]}


@router.get("/ads/import-jobs/{job_id}")
async def get_import_job_mine(job_id: str, user=Depends(require_business)):
    d = await get_mongo().business_import_jobs.find_one({"_id": job_id, "user_id": user["id"]}, {"rows": 0})
    if not d:
        return JSONResponse(status_code=404, content={"error": "등록 기록을 찾을 수 없어요."})
    return _job_public(d)


# ---- 브랜드 전체 반응(성비·연령·입힌 아티스트·세부 종류별) ----

_INSIGHTS_CACHE: dict = {}
_INSIGHTS_TTL = 120


@router.get("/insights")
async def business_insights(
    period: str = Query("weekly", regex="^(daily|weekly|monthly)$"),
    category: Optional[str] = Query(None),
    user=Depends(require_business),
    conn=Depends(get_pg),
):
    """내 상품 전체에 반응한 사용자(성별·연령대 — 5명 미만 묶음은 '기타(소수)', 만 14세 미만 제외),
    내 옷을 입힌 아티스트(공개곡 기준), 세부 종류별 성과. 개인 식별 정보 없이 집계만."""
    if category is not None and category not in CATALOG_CATEGORIES:
        return JSONResponse(status_code=400, content={"error": "카테고리를 다시 골라 주세요."})
    key = (user["id"], period, category)
    hit = _INSIGHTS_CACHE.get(key)
    if hit and time.monotonic() - hit[0] < _INSIGHTS_TTL:
        return hit[1]
    t0 = time.monotonic()
    mongo = get_mongo()
    start = _period_start(period)
    iq = {"user_id": user["id"]}
    if category:
        iq["category"] = category
    items = await mongo.ad_items.find(iq, {"name": 1, "product_name": 1, "category": 1, "color": 1}).to_list(length=None)
    ids = [str(d["_id"]) for d in items]
    match = {"item_id": {"$in": ids}, "timestamp": {"$gte": start}}

    imp_ev = await mongo.ad_impressions.find(match, {"item_id": 1, "user_id": 1}).to_list(length=None) if ids else []
    clk_ev = await mongo.ad_clicks.find(match, {"item_id": 1, "user_id": 1, "star_user_id": 1}).to_list(length=None) if ids else []
    wish_ev = await mongo.ad_wish_events.find(
        {**match, "action": "add"}, {"item_id": 1, "actor_user_id": 1, "star_user_id": 1}
    ).to_list(length=None) if ids else []

    actors = {str(e["user_id"]) for e in imp_ev + clk_ev if e.get("user_id")}
    actors |= {str(e["actor_user_id"]) for e in wish_ev if e.get("actor_user_id")}
    gender_agg: dict = {}
    age_agg: dict = {}
    minors: set = set()
    if actors:
        urows = await conn.fetch(
            "SELECT id::text AS id, birth_date, gender FROM users WHERE id::text = ANY($1::text[])", list(actors)
        )
        cy = datetime.now(KST).year
        for r in urows:
            if r["birth_date"] and is_under_14(r["birth_date"]):
                minors.add(r["id"])
                continue
            g = {"male": "남성", "female": "여성"}.get(r["gender"], "기타·미입력")
            gender_agg[g] = gender_agg.get(g, 0) + 1
            if r["birth_date"]:
                age = cy - r["birth_date"].year + 1
                band = f"{(age // 10) * 10}대" if age >= 10 else "10대 미만"
            else:
                band = "미입력"
            age_agg[band] = age_agg.get(band, 0) + 1

    def _rows(agg: dict) -> list:
        out, minority = [], 0
        for k, n in agg.items():
            if 0 < n < MIN_DEMO_BUCKET:
                minority += n
            else:
                out.append({"key": k, "count": n})
        if minority:
            out.append({"key": "기타(소수)", "count": minority})
        out.sort(key=lambda r: (-r["count"], r["key"]))
        return out

    # 세부 종류별 성과
    cls = {str(d["_id"]): (d.get("category") or "", _classify_doc(d)[0]) for d in items}
    by_sub: dict = {}

    def _bump(iid, field):
        c = cls.get(str(iid))
        if not c:
            return
        ent = by_sub.setdefault(c, {"category": c[0], "sub": c[1], "items": 0, "impressions": 0, "clicks": 0, "wishes": 0})
        ent[field] += 1

    for iid, c in cls.items():
        ent = by_sub.setdefault(c, {"category": c[0], "sub": c[1], "items": 0, "impressions": 0, "clicks": 0, "wishes": 0})
        ent["items"] += 1
    for e in imp_ev:
        if str(e.get("user_id")) not in minors:
            _bump(e.get("item_id"), "impressions")
    for e in clk_ev:
        if str(e.get("user_id")) not in minors:
            _bump(e.get("item_id"), "clicks")
    for e in wish_ev:
        if str(e.get("actor_user_id")) not in minors:
            _bump(e.get("item_id"), "wishes")
    subs = sorted(by_sub.values(), key=lambda r: (-r["clicks"], -r["impressions"], -r["items"]))

    # 내 옷을 입힌 아티스트 — 공개곡 착장(기간 무관 누적) + 기간 내 그 곡에서 나온 클릭·담기
    worn = await _worn_tracks_by_item(mongo, set(ids)) if ids else {}
    star: dict = {}
    for iid, per in worn.items():
        for sid, tids in per.items():
            s = star.setdefault(sid, {"worn_count": 0, "items": set(), "click_count": 0, "wish_count": 0})
            s["worn_count"] += len(tids)
            s["items"].add(iid)
            s.setdefault("item_tracks", {})[iid] = tids
    for e in clk_ev:
        sid = e.get("star_user_id")
        if sid and str(e.get("user_id")) not in minors:
            star.setdefault(sid, {"worn_count": 0, "items": set(), "click_count": 0, "wish_count": 0})["click_count"] += 1
    for e in wish_ev:
        sid = e.get("star_user_id")
        if sid and str(e.get("actor_user_id")) not in minors:
            star.setdefault(sid, {"worn_count": 0, "items": set(), "click_count": 0, "wish_count": 0})["wish_count"] += 1
    top = sorted(star.items(), key=lambda kv: (-kv[1]["worn_count"], -kv[1]["click_count"], -kv[1]["wish_count"]))[:30]
    nick: dict = {}
    foll: dict = {}
    if top:
        sids = [k for k, _ in top]
        for r in await conn.fetch("SELECT id::text AS id, nickname FROM users WHERE id::text = ANY($1::text[])", sids):
            nick[r["id"]] = r["nickname"] or ""
        for r in await conn.fetch(
            "SELECT followee_id::text AS uid, COUNT(*) AS cnt FROM follows WHERE followee_id::text = ANY($1::text[]) GROUP BY followee_id",
            sids,
        ):
            foll[r["uid"]] = r["cnt"]
    name_of = {str(d["_id"]): d.get("name") or "" for d in items}
    # v3.385 — 채널별로 '어떤 옷이 어떤 곡에 나왔는지'(대표 10-21): 곡 제목 + 웹앱 링크(곡 재생 + 착장 탭)
    song_ids = {tid for _, v in top for tids in (v.get("item_tracks") or {}).values() for tid in tids[:WORN_SONGS_PER_ITEM]}
    title_of: dict = {}
    oids = [ObjectId(t) for t in song_ids if ObjectId.is_valid(t)]
    if oids:
        async for tr in mongo.tracks.find({"_id": {"$in": oids}}, {"title": 1}):
            title_of[str(tr["_id"])] = (tr.get("title") or "").strip() or "제목 없는 곡"
    img_of = {str(d["_id"]): d.get("image_object_name") or "" for d in items}
    cat_of = {str(d["_id"]): d.get("category") or "" for d in items}

    def _worn_items(v: dict) -> list:
        out_items = []
        for iid, tids in (v.get("item_tracks") or {}).items():
            out_items.append({
                "item_id": iid, "name": name_of.get(iid, ""), "category": cat_of.get(iid, ""),
                "image_object_name": img_of.get(iid, ""), "song_count": len(tids),
                "songs": [{"id": t, "title": title_of.get(t, "제목 없는 곡"), "url": f"{WEBAPP_URL}/?track={t}&view=outfit"}
                          for t in tids[:WORN_SONGS_PER_ITEM] if t in title_of],
            })
        out_items.sort(key=lambda x: (-x["song_count"], x["name"]))
        return out_items

    stars = [{
        "nickname": nick.get(sid) or "이름 없는 아티스트",
        "worn_count": v["worn_count"], "click_count": v["click_count"], "wish_count": v["wish_count"],
        "follower_count": int(foll.get(sid, 0)),
        "items": [name_of.get(i, "") for i in list(v["items"])[:3]],
        "worn_items": _worn_items(v),
    } for sid, v in top]

    out = {
        "period": period, "period_start": start.isoformat(), "category": category,
        "reacted_users": len(actors) - len(minors & actors),
        "genders": _rows(gender_agg), "age_bands": _rows(age_agg), "min_bucket": MIN_DEMO_BUCKET,
        "subs": subs, "stars": stars,
    }
    _INSIGHTS_CACHE[key] = (time.monotonic(), out)
    if len(_INSIGHTS_CACHE) > 500:
        _INSIGHTS_CACHE.clear()
    logger.info("[biz381] insights user=%s items=%d actors=%d stars=%d ms=%d",
                str(user["id"])[:8], len(ids), len(actors), len(stars), int((time.monotonic() - t0) * 1000))
    return out


async def _thumb_best_effort(contents: bytes, object_name: str):
    """한 개씩 등록·사진 교체 때도 목록용 320px 썸네일을 만든다(실패해도 원본으로 보임)."""
    try:
        _ct, _ext, thumb = await asyncio.to_thread(_prepare_image_sync, contents)
        name = _thumb_name(object_name)
        if thumb and name:
            await asyncio.to_thread(_put_object_sync, name, thumb, "image/jpeg")
    except Exception:  # noqa: BLE001
        logger.info("[biz381] thumb skipped obj_len=%d", len(object_name or ""))

"""공지 푸시 — MAIDOL 공식 계정 공지 1건을 앱(Expo)·웹 푸시로 보낸다.

- 받는 사람: 알림을 켠 기기 중, 정지·탈퇴가 아닌 활성 회원의 기기.
- 같은 공지(feed_id)는 한 번만: notice_push_log._id = feed_id 를 먼저 저장한 쪽만 발송한다.
- 실패는 로그만(never raises). 본문·토큰 원문은 로그에 남기지 않는다.
"""
from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timezone

import httpx
from pymongo.errors import DuplicateKeyError

from . import expo_push, webpush

logger = logging.getLogger(__name__)

NOTICE_PREFIX = "[MAIDOL 공지]"
LOG = "notice_push_log"
EXPO_CHUNK = 100  # Expo 요청당 최대
WEB_CONCURRENCY = 20
BODY_MAX = 120


def is_notice(title: str, text: str = "") -> bool:
    """제목(없으면 본문 첫머리)이 '[MAIDOL 공지]'로 시작하는 글만 푸시한다."""
    return ((title or "").strip() or (text or "").strip()).startswith(NOTICE_PREFIX)


def build_payload(feed_id: str, title: str, text: str = "") -> dict:
    head = (title or "").strip() or (text or "").strip().split("\n", 1)[0]
    body = head[len(NOTICE_PREFIX):].strip() if head.startswith(NOTICE_PREFIX) else head
    return {
        "title": "MAIDOL 공지",
        "body": (body or "새 공지가 올라왔어요")[:BODY_MAX],
        "url": "/app",
        "tag": f"maidol-notice-{feed_id}",
    }


async def active_user_ids(conn) -> set:
    rows = await conn.fetch(
        "SELECT id::text AS id FROM users WHERE NOT is_banned AND account_status = 'active'"
    )
    return {r["id"] for r in rows}


async def load_targets(mongo, user_ids: set) -> tuple[list, list]:
    tokens = [d["token"] async for d in mongo[expo_push.TOKENS].find({}, {"token": 1, "user_id": 1})
              if str(d.get("user_id")) in user_ids]
    subs = [d async for d in mongo[webpush.SUBS].find({}) if str(d.get("user_id")) in user_ids]
    return list(dict.fromkeys(tokens)), subs


async def _send_expo(mongo, client, tokens: list, payload: dict) -> dict:
    res = {"ok": 0, "gone": 0, "fail": 0}
    gone = []
    for i in range(0, len(tokens), EXPO_CHUNK):
        part = tokens[i:i + EXPO_CHUNK]
        try:
            resp = await client.post(
                expo_push.EXPO_PUSH_URL,
                json=[expo_push.build_message(t, payload) for t in part],
                headers={"Accept": "application/json"},
            )
            if resp.status_code != 200:
                res["fail"] += len(part)
                logger.warning("[NoticePush] expo status=%d n=%d", resp.status_code, len(part))
                continue
            tickets = (resp.json() or {}).get("data") or []
        except Exception:
            res["fail"] += len(part)
            logger.exception("[NoticePush] expo chunk failed n=%d", len(part))
            continue
        for j, t in enumerate(part):
            tk = tickets[j] if j < len(tickets) else {}
            err = ((tk.get("details") or {}).get("error")) or ""
            if tk.get("status") == "ok":
                res["ok"] += 1
            elif err == "DeviceNotRegistered":
                res["gone"] += 1
                gone.append(t)
            else:
                res["fail"] += 1
                logger.warning("[NoticePush] expo ticket error=%s", err or "?")
    if gone:
        await mongo[expo_push.TOKENS].delete_many({"token": {"$in": gone}})
    return res


async def _send_web(mongo, client, subs: list, payload: dict) -> dict:
    res = {"ok": 0, "gone": 0, "fail": 0}
    if not subs:
        return res
    vapid = await webpush.get_vapid()
    body = json.dumps(payload, ensure_ascii=False).encode()
    sem = asyncio.Semaphore(WEB_CONCURRENCY)

    async def one(s):
        async with sem:
            return await webpush._send_one(client, s, body, vapid)

    outs = await asyncio.gather(*[one(s) for s in subs])
    for o in outs:
        res[o] += 1
    gone = [s["_id"] for s, o in zip(subs, outs) if o == "gone"]
    if gone:
        await mongo[webpush.SUBS].delete_many({"_id": {"$in": gone}})
    return res


async def send_notice(mongo, user_ids: set, feed_id: str, payload: dict) -> dict:
    """공지 1건 발송. 이미 보낸 공지면 {'skipped': True}. never raises."""
    out: dict = {"skipped": False}
    try:
        tokens, subs = await load_targets(mongo, user_ids)
        try:
            await mongo[LOG].insert_one({
                "_id": str(feed_id), "started_at": datetime.now(timezone.utc),
                "app_targets": len(tokens), "web_targets": len(subs),
            })
        except DuplicateKeyError:
            logger.warning("[NoticePush] already sent feed=%s", str(feed_id)[:8])
            return {"skipped": True}
        async with httpx.AsyncClient(timeout=15) as client:
            app, web = await asyncio.gather(
                _send_expo(mongo, client, tokens, payload),
                _send_web(mongo, client, subs, payload),
            )
        out.update({"app": app, "web": web})
        await mongo[LOG].update_one(
            {"_id": str(feed_id)}, {"$set": {**out, "finished_at": datetime.now(timezone.utc)}})
        logger.info("[NoticePush] done feed=%s app=%s web=%s", str(feed_id)[:8], app, web)
    except Exception:
        out["error"] = True
        logger.exception("[NoticePush] failed feed=%s", str(feed_id)[:8])
    return out

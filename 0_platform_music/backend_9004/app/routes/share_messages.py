"""
MAIDOL 곡 공유 문구 API (v3.237) — 공유 화면(ShareCompose)이 쓰는 안 목록·테마·혜택 줄·링크.

- GET /api/share/track/{track_id}   (인증 선택)  곡 1개의 공유 문구 설정

문구·안·테마 키워드·혜택 문구·OG 설명은 코드 밖에서 관리한다:
  Mongo `share_message_config` 문서 `_id:"active"`(scripts/seed_share_messages.py 로만 기록)
  → 없거나 검증 실패면 내장 기본값 app/constants/share_messages_default.json(앱 constants/shareMessages.ts 와 같은 내용).
  메모리 캐시 60초 — 시드 후 60초 안에 반영(배포 불필요).

곡 theme 결정(요청 시 계산, 저장된 자동값 없음):
  관리자 지정(`track_share_themes` 컬렉션 {_id: 곡 id, theme} — scripts/set_share_theme.py, 'default' 도 지정값)
  > 설정 규칙 자동 분류 > "default".
  ※ PLAN 은 tracks.share_theme 필드였으나 GET /api/tracks·차트 등 곡 직렬화가 문서 전체를 내보내 필드가 새어 나가므로
    (TESTPLAN SC-S2 노출 0) 별도 컬렉션에 둔다(v3.235 track_outfit_follows 와 같은 이유). tracks 문서 무변경.
  자동 분류 원천 = 제목 + prompt 의 `주제:` 줄(가사형 `[` 시작 prompt 는 제외, `주제:` 줄이 없으면 앞 200자) + search_keywords.
  ① (선택) 주제 줄이 설정 topics 와 정확히 같으면 그 테마 ② 아니면 keywords 일치(한글 = 부분일치,
  영문·숫자만인 키워드 = 단어 경계 — cat ≠ education), (선택) 테마별 exclude 구는 판정 전에 지움, priority 순 첫 테마.
  내장 기본값 JSON 은 앱 A조 덤프와 바이트 동일(topics·exclude 없음 — 필요 시 seed 로 추가).
  가사 본문은 쓰지 않는다(오탐 과다 — PLAN v3.237 §1).
안 칩 표기 = label 그대로(요청서 표기 — 이모지 포함, D4 변경). 별도 emoji 필드 없음(설정에 있어도 응답엔 안 나감).
v3.238 — 공유 화면은 모든 안을 항상 표시(대표 결정 D8): 응답 = [곡 테마 안] + [바치는 노래] + [default 안] +
  [나머지 테마 안(설정 themes priority 순)] — 곡 테마 = default 면 [default 안] + [바치는 노래] + [나머지 테마 안].
  내장 JSON 칩 라벨에 테마명 포함(D10 — "🎧 청춘 짧게"·"📣 팀 짧게" …, version 2, 앱 상수와 동일본).

노출 정책(공유 랜딩과 같은 원칙):
  공개(is_public != False)·비블라인드 곡 = 누구나 200. 비공개 곡 = 업로더 본인만 200(나머지 404).
  블라인드 곡 = 업로더도 404(공개 전환 자체가 막혀 공유 불가). 형식 오류·없는 곡 = 같은 404 본문.
  노출 필드 = 곡 id·제목·곡 아티스트명(tracks.artist_name)뿐 — 업로더 닉네임 폴백 없음.
  받는 사람 이름·편집 본문은 이 API 로 받지도 저장하지도 않는다(앱 로컬 치환).
"""

import asyncio
import copy
import json
import logging
import os
import re
import time
import unicodedata
from datetime import datetime, timezone
from typing import Optional

from bson import ObjectId
from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from ..auth import get_current_user_optional
from ..database.mongodb import get_mongo

router = APIRouter(prefix="/api/share", tags=["share"])

logger = logging.getLogger(__name__)

PUBLIC_BASE_URL = "https://api.maidol.ai.kr"
CONFIG_COLLECTION = "share_message_config"
THEME_OVERRIDE_COLLECTION = "track_share_themes"
CONFIG_DOC_ID = "active"
CONFIG_TTL_SEC = 60.0
DEFAULT_THEME = "default"
DEDICATION_THEME = "*"
OG_DESCRIPTION_FALLBACK = "이런 날엔 이런 노래 🎵 탭하면 재생 · 나도 1분 만에 만들기"
DEFAULT_JSON_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                 "constants", "share_messages_default.json")

_TRACK_ID_RE = re.compile(r"^[0-9a-f]{24}$")
_THEME_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,15}$")
_TEMPLATE_ID_RE = re.compile(r"^[a-z0-9_]{1,32}$")
_TITLE_MAX = 100
_ARTIST_MAX = 40
_NOT_FOUND = {"error": "곡을 찾을 수 없어요."}
_UNAVAILABLE = {"error": "잠시 후 다시 시도해 주세요."}
_NO_STORE = {"Cache-Control": "no-store"}

# 설정 스키마 상한(시드 스크립트와 공용 검증)
MAX_THEMES = 32
MAX_TEMPLATES = 100
MAX_KEYWORDS = 200
MAX_BODY_CHARS = 1000


def _t8(track_id: str) -> str:
    return track_id[:8] if _TRACK_ID_RE.match(track_id or "") else "invalid"


def _now_utc() -> datetime:
    """테스트가 시계를 주입할 수 있게 한 곳으로 모은다."""
    return datetime.now(timezone.utc)


def _clean_text(value, limit: int) -> str:
    """제어문자(줄바꿈 포함) 제거 + 공백 정리 + 길이 상한(share_landing 과 같은 규칙)."""
    s = "".join(ch if unicodedata.category(ch)[0] != "C" else " " for ch in str(value or ""))
    s = " ".join(s.split())
    if len(s) > limit:
        s = s[: limit - 1].rstrip() + "…"
    return s


# ── 설정 검증 ────────────────────────────────────────────────────────────────
def _is_int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _str_ok(v, lo: int, hi: int) -> bool:
    return isinstance(v, str) and lo <= len(v) <= hi


def validate_config(raw) -> tuple:
    """(정규화된 설정 | None, 오류 목록). 모르는 키는 버린다(저장 문서의 _id·updated_* 등).

    정규화 결과 키: version, themes[], default_theme_name, templates[], benefit|None, og_description,
    limits{body,recipient,head_title}, recipient_default.
    """
    errs = []
    if not isinstance(raw, dict):
        return None, ["config is not an object"]
    out = {}
    ver = raw.get("version", 0)
    if not _is_int(ver) or ver < 0:
        errs.append("version must be a non-negative int")
        ver = 0
    out["version"] = ver

    themes, seen = [], set()
    raw_themes = raw.get("themes")
    if not isinstance(raw_themes, list) or len(raw_themes) > MAX_THEMES:
        errs.append(f"themes must be a list (<= {MAX_THEMES})")
        raw_themes = []
    for i, th in enumerate(raw_themes):
        if not isinstance(th, dict):
            errs.append(f"themes[{i}] not an object")
            continue
        key = th.get("key")
        if not isinstance(key, str) or not _THEME_KEY_RE.match(key) or key == DEFAULT_THEME:
            errs.append(f"themes[{i}].key invalid ({key!r}) — [a-z][a-z0-9_]{{0,15}}, 'default' 예약")
            continue
        if key in seen:
            errs.append(f"themes[{i}].key duplicate ({key})")
            continue
        name = th.get("name")
        if not _str_ok(name, 1, 16):
            errs.append(f"themes[{i}].name must be 1..16 chars")
            continue
        prio = th.get("priority", 100)
        if not _is_int(prio):
            errs.append(f"themes[{i}].priority must be int")
            continue
        kws = th.get("keywords", [])
        tops = th.get("topics", [])
        excl = th.get("exclude", [])
        if (not isinstance(kws, list) or len(kws) > MAX_KEYWORDS
                or not all(_str_ok(k, 1, 40) and k.strip() for k in kws)):
            errs.append(f"themes[{i}].keywords must be a list of 1..40-char strings (<= {MAX_KEYWORDS})")
            continue
        if (not isinstance(tops, list) or len(tops) > MAX_KEYWORDS
                or not all(_str_ok(k, 1, 40) and k.strip() for k in tops)):
            errs.append(f"themes[{i}].topics must be a list of 1..40-char strings (<= {MAX_KEYWORDS})")
            continue
        if (not isinstance(excl, list) or len(excl) > MAX_KEYWORDS
                or not all(_str_ok(k, 1, 40) and k.strip() for k in excl)):
            errs.append(f"themes[{i}].exclude must be a list of 1..40-char strings (<= {MAX_KEYWORDS})")
            continue
        seen.add(key)
        themes.append({"key": key, "name": name, "priority": prio,
                       "keywords": [k.strip().lower() for k in kws],
                       "topics": [" ".join(k.split()).lower() for k in tops],
                       "exclude": [k.strip().lower() for k in excl]})
    themes.sort(key=lambda t: t["priority"])  # 안정 정렬 — 같은 priority 는 설정 순서
    out["themes"] = themes

    dname = raw.get("default_theme_name", "기본")
    if not _str_ok(dname, 1, 16):
        errs.append("default_theme_name must be 1..16 chars")
        dname = "기본"
    out["default_theme_name"] = dname

    tpls, tids = [], set()
    raw_tpls = raw.get("templates")
    if not isinstance(raw_tpls, list) or len(raw_tpls) > MAX_TEMPLATES:
        errs.append(f"templates must be a list (<= {MAX_TEMPLATES})")
        raw_tpls = []
    for i, tp in enumerate(raw_tpls):
        if not isinstance(tp, dict):
            errs.append(f"templates[{i}] not an object")
            continue
        tid = tp.get("id")
        if not isinstance(tid, str) or not _TEMPLATE_ID_RE.match(tid) or tid in tids:
            errs.append(f"templates[{i}].id invalid or duplicate ({tid!r})")
            continue
        kind = tp.get("kind", "normal")
        theme = tp.get("theme")
        if kind not in ("normal", "dedication"):
            errs.append(f"templates[{tid}].kind must be normal|dedication")
            continue
        if kind == "dedication" and theme != DEDICATION_THEME:
            errs.append(f"templates[{tid}] dedication must use theme '*'")
            continue
        if kind == "normal" and theme != DEFAULT_THEME and theme not in seen:
            errs.append(f"templates[{tid}].theme unknown ({theme!r})")
            continue
        body = tp.get("body")
        if not _str_ok(body, 1, MAX_BODY_CHARS) or not body.strip():
            errs.append(f"templates[{tid}].body must be 1..{MAX_BODY_CHARS} chars")
            continue
        body_other = tp.get("body_other")
        if body_other is not None and (not _str_ok(body_other, 1, MAX_BODY_CHARS) or not body_other.strip()):
            errs.append(f"templates[{tid}].body_other must be null or 1..{MAX_BODY_CHARS} chars")
            continue
        label = tp.get("label")
        if not _str_ok(label, 1, 24):
            errs.append(f"templates[{tid}].label must be 1..24 chars")
            continue
        order = tp.get("order", 100)
        enabled = tp.get("enabled", True)
        if not _is_int(order) or not isinstance(enabled, bool):
            errs.append(f"templates[{tid}].order int / enabled bool")
            continue
        tids.add(tid)
        tpls.append({"id": tid, "theme": theme, "kind": kind, "label": label, "order": order,
                     "enabled": enabled, "body": body, "body_other": body_other})
    if not any(t["enabled"] and t["kind"] == "normal" and t["theme"] == DEFAULT_THEME
               and t["body_other"] for t in tpls):
        # 남의 곡(body_other) 까지 항상 최소 1안이 나오도록 — 폴백이 비는 설정은 거부
        errs.append("at least one enabled default template with body and body_other is required")
    if not any(t["kind"] == "dedication" for t in tpls):
        # 요청서 §6 '바치는 노래(모든 곡)' 누락 = 손상 문서로 본다(끄려면 enabled:false 로 남길 것)
        errs.append("a dedication template (theme '*') is required (disable with enabled:false)")
    out["templates"] = tpls

    benefit = raw.get("benefit")
    if benefit is None:
        out["benefit"] = None
    elif isinstance(benefit, dict) and _str_ok(benefit.get("text"), 1, 100):
        out["benefit"] = {"text": benefit["text"]}
    else:
        errs.append("benefit must be null or {text: 1..100 chars}")
        out["benefit"] = None

    og = raw.get("og_description")
    if not _str_ok(og, 1, 200) or not og.strip():
        errs.append("og_description must be 1..200 chars")
        og = OG_DESCRIPTION_FALLBACK
    out["og_description"] = og

    lim = raw.get("limits") or {}
    limits = {}
    for k, lo, hi, dv in (("body", 20, 1000, 200), ("recipient", 1, 50, 20), ("head_title", 5, 100, 40)):
        v = lim.get(k, dv) if isinstance(lim, dict) else dv
        if not _is_int(v) or not lo <= v <= hi:
            errs.append(f"limits.{k} must be int {lo}..{hi}")
            v = dv
        limits[k] = v
    out["limits"] = limits

    rd = raw.get("recipient_default", "소중한 당신")
    if not _str_ok(rd, 1, 20) or not rd.strip():
        errs.append("recipient_default must be 1..20 chars")
        rd = "소중한 당신"
    out["recipient_default"] = rd
    return (None if errs else out), errs


# ── 내장 기본값 ───────────────────────────────────────────────────────────────
# JSON 파일이 이미지에 없거나 손상된 극단 상황용 최소본(공감형 1안 + 바치는 노래) — 정상 경로에선 쓰이지 않는다.
_EMERGENCY = {
    "version": 0,
    "themes": [],
    "templates": [
        {"id": "default_a", "theme": "default", "kind": "normal", "label": "🎵 기본", "order": 1,
         "enabled": True,
         "body": "🎵 이런 날엔 이런 노래 어때요?\n「{곡명}」 - {아티스트}\n제 이야기로 MAIDOL에서 직접 만든 곡이에요.\n듣다 보면… 나도 만들어볼까? 😆",
         "body_other": "🎵 이런 날엔 이런 노래 어때요?\n「{곡명}」 - {아티스트}\n누군가의 이야기로 MAIDOL에서 만든 곡이에요.\n듣다 보면… 나도 만들어볼까? 😆"},
        {"id": "dedication", "theme": "*", "kind": "dedication", "label": "💌 바치는 노래", "order": 1, "enabled": True,
         "body": "💌 {받는 사람}에게 바치는 노래\n「{곡명}」 - {아티스트}\n{받는 사람} 생각하면서 직접 만들었어요.\n세상에 하나뿐인 노래, 들어줄래요? 🎵",
         "body_other": "💌 {받는 사람}에게 바치는 노래\n「{곡명}」 - {아티스트}\n{받는 사람} 생각하면서 골랐어요.\n세상에 하나뿐인 노래, 들어줄래요? 🎵"},
    ],
    "benefit": {"text": "가입 이벤트 기간 가입 시 ⭐{amount} 추가 증정!"},
    "og_description": OG_DESCRIPTION_FALLBACK,
    "limits": {"body": 200, "recipient": 20, "head_title": 40},
    "recipient_default": "소중한 당신",
}


def load_builtin_config() -> dict:
    """내장 JSON → 검증된 설정. 실패 시 최소본(에러 로그)."""
    try:
        with open(DEFAULT_JSON_PATH, encoding="utf-8") as fh:
            raw = json.load(fh)
        cfg, errs = validate_config(raw)
        if cfg is not None:
            return cfg
        logger.error("[ShareMsg] builtin config invalid errs=%s", errs[:5])
    except Exception as e:  # noqa: BLE001
        logger.error("[ShareMsg] builtin config load failed err=%s", type(e).__name__)
    cfg, errs = validate_config(_EMERGENCY)  # 코드 상수 — 테스트로 유효성 고정(ER-1)
    if cfg is None:  # 도달 불가 — 그래도 import 실패로 앱 기동을 막지 않는다
        logger.error("[ShareMsg] emergency config invalid errs=%s", errs[:3])
        cfg = {"version": 0, "themes": [], "default_theme_name": "기본", "templates": [], "benefit": None,
               "og_description": OG_DESCRIPTION_FALLBACK, "limits": {"body": 200, "recipient": 20, "head_title": 40},
               "recipient_default": "소중한 당신"}
    return cfg


BUILTIN_CONFIG = load_builtin_config()

# 캐시: at = time.monotonic() 기준, source = db|builtin
_CACHE = {"at": None, "cfg": None, "source": None}
_RELOAD_LOCK: Optional[asyncio.Lock] = None
_RELOAD_LOCK_LOOP = None


def _reload_lock() -> asyncio.Lock:
    global _RELOAD_LOCK, _RELOAD_LOCK_LOOP
    loop = asyncio.get_running_loop()
    if _RELOAD_LOCK is None or _RELOAD_LOCK_LOOP is not loop:
        _RELOAD_LOCK, _RELOAD_LOCK_LOOP = asyncio.Lock(), loop
    return _RELOAD_LOCK


def _cache_fresh() -> bool:
    return _CACHE["cfg"] is not None and _CACHE["at"] is not None and time.monotonic() - _CACHE["at"] < CONFIG_TTL_SEC


async def get_share_config() -> tuple:
    """(설정, 상태) — 상태 = hit | reload | fallback. 절대 raise 하지 않는다.

    DB 문서 정상 = 그 설정(reload), 문서 없음·검증 실패 = 내장 기본값(fallback, 경고 로그),
    DB 조회 예외 = 직전에 받아 둔 DB 설정이 있으면 유지, 없으면 내장 기본값. 어느 경우든 60초 동안 재조회하지 않는다.
    """
    if _cache_fresh():
        return _CACHE["cfg"], "hit"
    async with _reload_lock():
        if _cache_fresh():
            return _CACHE["cfg"], "hit"
        state, cfg, source = "fallback", BUILTIN_CONFIG, "builtin"
        try:
            doc = await get_mongo()[CONFIG_COLLECTION].find_one({"_id": CONFIG_DOC_ID})
            if doc is None:
                logger.info("[ShareMsg] config=fallback reason=missing ver=%s", cfg["version"])
            else:
                parsed, errs = validate_config(doc)
                if parsed is None:
                    logger.warning("[ShareMsg] config=fallback reason=invalid errs=%s ver=%s",
                                   "; ".join(errs[:3])[:300], cfg["version"])
                else:
                    state, cfg, source = "reload", parsed, "db"
                    logger.info("[ShareMsg] config=reload ver=%s", cfg["version"])
        except Exception as e:  # noqa: BLE001
            if _CACHE["source"] == "db" and _CACHE["cfg"] is not None:
                state, cfg, source = "fallback", _CACHE["cfg"], "db"
                logger.warning("[ShareMsg] config=fallback reason=db_error(keep last) err=%s ver=%s",
                               type(e).__name__, cfg["version"])
            else:
                logger.warning("[ShareMsg] config=fallback reason=db_error err=%s ver=%s", type(e).__name__, cfg["version"])
        _CACHE.update(at=time.monotonic(), cfg=cfg, source=source)
        return cfg, state


def reset_cache() -> None:
    """테스트·스크립트용 — 다음 호출에서 재조회."""
    _CACHE.update(at=None, cfg=None, source=None)


async def get_og_description() -> str:
    """share_landing 용 OG 설명 — 어떤 실패에도 상수로 폴백."""
    try:
        cfg, _ = await get_share_config()
        og = cfg.get("og_description")
        return og if isinstance(og, str) and og.strip() else OG_DESCRIPTION_FALLBACK
    except Exception:  # noqa: BLE001
        return OG_DESCRIPTION_FALLBACK


# ── theme 분류 ───────────────────────────────────────────────────────────────
_TOPIC_RE = re.compile(r"주제\s*:\s*(.+)")
_ASCII_WORD_RE = re.compile(r"^[a-z0-9 ]+$")


def _keyword_hit(kw: str, text: str) -> bool:
    """한글 등 = 부분일치, 영문·숫자(공백 포함)만인 키워드 = 단어 경계 일치(앞뒤가 영문·숫자가 아님)."""
    if _ASCII_WORD_RE.match(kw):
        return re.search(r"(?<![a-z0-9])" + re.escape(kw) + r"(?![a-z0-9])", text) is not None
    return kw in text


def _topic_line(prompt) -> tuple:
    """(주제 줄 | None, 분류용 prompt 조각). 가사형 prompt(`[` 시작)는 둘 다 비운다."""
    p = prompt if isinstance(prompt, str) else ""
    m = _TOPIC_RE.search(p)
    if m:
        topic = m.group(1).strip()
        return topic, topic
    if p.lstrip().startswith("["):
        return None, ""
    return None, p[:200]


def classify_theme(track: dict, cfg: dict, override: Optional[str] = None) -> tuple:
    """(theme key, source) — source = override | auto | default. override = track_share_themes 의 theme 값."""
    themes = cfg.get("themes") or []
    keys = {t["key"] for t in themes}
    ov = override
    if isinstance(ov, str) and ov:
        if ov == DEFAULT_THEME or ov in keys:
            return ov, "override"
        logger.warning("[ShareMsg] override ignored (unknown theme) track=%s theme=%s",
                       _t8(str(track.get("_id") or "")), re.sub(r"[^a-z0-9_]", "?", ov[:16]))
    topic, prompt_part = _topic_line(track.get("prompt"))
    if topic:
        norm = " ".join(topic.split()).lower()
        for th in themes:
            if norm in th["topics"]:
                return th["key"], "auto"
    kws = track.get("search_keywords")
    kws = [str(k) for k in kws] if isinstance(kws, list) else []
    src = " ".join([str(track.get("title") or ""), prompt_part, " ".join(kws)]).lower()
    for th in themes:
        text = src
        for ex in th.get("exclude") or []:
            text = text.replace(ex, " ")
        if any(_keyword_hit(k, text) for k in th["keywords"]):
            return th["key"], "auto"
    return DEFAULT_THEME, "default"


async def get_theme_override(track_id: str) -> Optional[str]:
    """관리자 지정 theme — 없거나 조회 실패면 None(자동 분류로 진행, 경고 로그)."""
    try:
        doc = await get_mongo()[THEME_OVERRIDE_COLLECTION].find_one({"_id": track_id}, {"theme": 1})
    except Exception as e:  # noqa: BLE001
        logger.warning("[ShareMsg] override lookup failed track=%s err=%s", _t8(track_id), type(e).__name__)
        return None
    v = (doc or {}).get("theme")
    return v if isinstance(v, str) and v else None


def theme_name(key: str, cfg: dict) -> str:
    if key == DEFAULT_THEME:
        return cfg.get("default_theme_name") or "기본"
    for th in cfg.get("themes") or []:
        if th["key"] == key:
            return th["name"]
    return cfg.get("default_theme_name") or "기본"


def select_templates(cfg: dict, theme_key: str, audience: str) -> list:
    """응답용 안 목록(v3.238 — 모든 안) — [곡 테마 안들] + [바치는 노래] + [default 안들] + [나머지 테마 안들]
    (theme = default 면 [default 안들] + [바치는 노래] + [나머지 테마 안들]).

    나머지 테마 = 설정 themes 의 priority 순(validate_config 가 정렬 — 내장값 냥이·가족·팀·청춘), 곡 테마는 중복 없이 뺀다.
    각 묶음 안은 order 순(동률 id 순). disabled 안 제외, audience=other 면 body_other 로 해석하고 body_other 없는 안은 뺀다(D5).
    앱(v3.238 orderTemplates)은 이 순서를 그대로 칩으로 표시한다. 구 앱(v3.237)은 테마 → 바치는 노래 → default 첫 안만
    골라 쓰므로 안이 늘어도 화면 불변.
    """
    def pick(pred):
        rows = [t for t in cfg.get("templates") or [] if t["enabled"] and pred(t)]
        rows.sort(key=lambda t: (t["order"], t["id"]))  # 동률은 id 사전순(결정적)
        out = []
        for t in rows:
            body = t["body"] if audience == "own" else t["body_other"]
            if not body:
                continue
            out.append({"id": t["id"], "theme": t["theme"], "kind": t["kind"],
                        "label": t["label"], "order": t["order"], "body": body})
        return out

    dedication = pick(lambda t: t["kind"] == "dedication")
    defaults = pick(lambda t: t["kind"] == "normal" and t["theme"] == DEFAULT_THEME)
    others = []
    for th in cfg.get("themes") or []:
        if th["key"] == theme_key:
            continue
        others += pick(lambda t, k=th["key"]: t["kind"] == "normal" and t["theme"] == k)
    if theme_key == DEFAULT_THEME:
        return defaults + dedication + others
    themed = pick(lambda t: t["kind"] == "normal" and t["theme"] == theme_key)
    return themed + dedication + defaults + others


# ── 베타 혜택 줄 ─────────────────────────────────────────────────────────────
def benefit_line(cfg: dict, now_utc: Optional[datetime] = None) -> Optional[dict]:
    """베타 가입 보너스 기간(routes/auth.py 상수)이면 {text, until}, 끝났거나 설정이 null 이면 None."""
    b = cfg.get("benefit")
    if not b:
        return None
    try:
        from .auth import BETA_SIGNUP_BONUS_AMOUNT, BETA_SIGNUP_BONUS_UNTIL_KST, _beta_signup_bonus_active
    except Exception as e:  # noqa: BLE001 — 판단 불가 = 혜택 줄 없음(과대 약속 방지)
        logger.warning("[ShareMsg] benefit check unavailable err=%s", type(e).__name__)
        return None
    if not _beta_signup_bonus_active(now_utc or _now_utc()):
        return None
    y, m, d = BETA_SIGNUP_BONUS_UNTIL_KST
    text = b["text"]
    # v3.408 [SignupRewards] 가입 이벤트 별은 본인확인을 마쳐야 지급 — 설정 문구(앱 덤프와 같은 JSON)는 그대로 두고 여기서 조건을 붙인다
    try:
        from ..services import signup_rewards as _sr
        need_verify = _sr.enabled()
    except Exception:  # noqa: BLE001 — 판단 불가 = 조건 문구(과대 약속 방지)
        need_verify = True
    if need_verify and "본인확인" not in text:
        text = text.replace("기간 가입 시", "기간에 가입하고 본인확인하면").replace("가입 시", "가입하고 본인확인하면").replace("가입만 해도", "가입하고 본인확인하면")
    return {"text": text.replace("{amount}", str(BETA_SIGNUP_BONUS_AMOUNT)), "until_kst": f"{y:04d}-{m:02d}-{d:02d}"}


# ── API ──────────────────────────────────────────────────────────────────────
def _not_found() -> JSONResponse:
    return JSONResponse(status_code=404, content=dict(_NOT_FOUND), headers=dict(_NO_STORE))


@router.get("/track/{track_id}")
async def share_track_config(track_id: str, current_user=Depends(get_current_user_optional)):
    """v3.237 API-1 — 공유 화면 설정. 404 = 공유할 수 없는 곡(비공개·블라인드·없음·형식 오류 — 같은 본문)."""
    uid = str(current_user["id"]) if current_user and current_user.get("id") else None
    if not _TRACK_ID_RE.match(track_id or ""):
        logger.info("[ShareMsg] track=invalid ok=False reason=bad_id")
        return _not_found()
    try:
        doc = await get_mongo().tracks.find_one(
            {"_id": ObjectId(track_id)},
            {"title": 1, "artist_name": 1, "uploader_id": 1, "is_public": 1, "report_blinded": 1,
             "prompt": 1, "search_keywords": 1},
        )
    except Exception as e:  # noqa: BLE001 — 앱은 404 외 오류에서 내장 기본값으로 폴백
        logger.warning("[ShareMsg] track=%s ok=False reason=db_error err=%s", track_id[:8], type(e).__name__)
        return JSONResponse(status_code=503, content=dict(_UNAVAILABLE), headers=dict(_NO_STORE))
    is_owner = bool(uid) and doc is not None and str(doc.get("uploader_id") or "") == uid
    reason = None
    if doc is None:
        reason = "not_found"
    elif doc.get("report_blinded"):
        reason = "blinded"
    elif doc.get("is_public") is False and not is_owner:
        reason = "private"
    if reason:
        logger.info("[ShareMsg] track=%s ok=False reason=%s", track_id[:8], reason)
        return _not_found()

    cfg, cfg_state = await get_share_config()
    audience = "own" if is_owner else "other"
    key, source = classify_theme(doc, cfg, await get_theme_override(track_id))
    templates = select_templates(cfg, key, audience)
    if key != DEFAULT_THEME and not any(t["theme"] == key for t in templates):
        # 그 테마에 이 audience 로 쓸 안이 없음(전부 disabled·body_other 없음) → default 로 내려 앱이 default 순서로 표시
        logger.info("[ShareMsg] track=%s theme=%s has no usable templates aud=%s → default", track_id[:8], key, audience)
        key, source = DEFAULT_THEME, "default"
        templates = select_templates(cfg, key, audience)
    benefit = benefit_line(cfg)
    logger.info("[ShareMsg] track=%s theme=%s src=%s aud=%s tpl=%d benefit=%s cfg=%s ver=%s",
                track_id[:8], key, source, audience, len(templates), bool(benefit), cfg_state, cfg["version"])
    return JSONResponse(
        status_code=200,
        headers=dict(_NO_STORE),
        content={
            "track": {
                "id": track_id,
                "title": _clean_text(doc.get("title"), _TITLE_MAX),
                "artist_name": _clean_text(doc.get("artist_name"), _ARTIST_MAX) or None,
            },
            "audience": audience,
            "theme": {"key": key, "name": theme_name(key, cfg), "source": source},
            "templates": copy.deepcopy(templates),
            "benefit": benefit,
            "link": f"{PUBLIC_BASE_URL}/track/{track_id}",
            "limits": dict(cfg["limits"]),
            "recipient_default": cfg["recipient_default"],
            "config_version": cfg["version"],
        },
    )

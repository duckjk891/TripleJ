"""
Lyrics generation service using OpenAI ChatGPT API and Anthropic Claude API.
Takes a user prompt and generates structured lyrics with section tags.
Supports model selection: single model or dual-model comparison.
"""

import asyncio
import json
import logging
import re

import anthropic
from openai import AsyncOpenAI

from ..config import settings
from .ai_providers import claude_configured, make_anthropic_client, make_openai_client, openai_configured
from ..constants.categories import CATEGORIES, CATEGORY_SET
from .lyrics_directions import is_cue_tag_line  # v3.284 연출 태그 줄 판별(분량 통계)

logger = logging.getLogger(__name__)

# 프롬프트에 그대로 박을 고정 카테고리 목록 문자열.
_CATEGORIES_PROMPT_LIST = ", ".join(CATEGORIES)

_client = None
_anthropic_client = None


def _get_client() -> AsyncOpenAI:
    global _client
    if _client is None:
        _client = make_openai_client()
    return _client


def _get_anthropic_client():
    global _anthropic_client
    if _anthropic_client is None:
        _anthropic_client = make_anthropic_client()
    return _anthropic_client


def _first_text_block(resp) -> str:
    """v75 — Anthropic adaptive-thinking 응답의 첫 text 블록을 안전 추출.

    `content` 가 `[ThinkingBlock, TextBlock]` 순서일 때 `content[0].text` 가
    깨지는 회귀를 막는다. thinking 비활성 응답에서도 동일 동작.
    """
    try:
        for block in getattr(resp, "content", []) or []:
            if getattr(block, "type", None) == "text":
                return (getattr(block, "text", None) or "")
    except Exception:
        return ""
    return ""


SYSTEM_PROMPT_SOLO = """You are a professional songwriter specializing in writing lyrics optimized for Suno AI music generation.

## OUTPUT FORMAT
Output ONLY the lyrics with Suno-compatible metatags. No explanations, no commentary.

## SECTION TAGS (Required)
Use these Suno metatags to structure the song:
- [Intro] - Short INSTRUMENTAL opening. Leave it EMPTY: write NO lyric lines under [Intro] (the vocal must enter cleanly after the groove is set; put any opening chant/ad-lib into the first [Verse] or a [Hook])
- [Verse] or [Verse 1], [Verse 2] - Main story sections
- [Pre-Chorus] - Tension builder before chorus
- [Chorus] - The hook, most memorable part
- [Bridge] - Contrast section, new perspective
- [Outro] - Closing section
- [Hook] - Short, catchy phrase
- [Break] - Pause in rhythm
- [Interlude] - Musical passage between sections

## VOCAL DIRECTION IN TAGS (Recommended)
Add vocal style hints inside section tags to guide Suno's vocal performance:
- [Verse: soft, whispered] - Gentle, intimate delivery
- [Chorus: belting, powerful] - Full voice, emotional peak
- [Bridge: falsetto, airy] - Light, high register
- [Verse: spoken word] - Rap or spoken delivery
- [Chorus: harmonized, layered] - Multi-voice chorus effect
- [Outro: fading, gentle hum] - Soft fade out

Choose vocal directions that match the genre and mood naturally.

## LINE-LEVEL DELIVERY CUES (Use sparingly)
To change the delivery of specific lines only, put a cue tag on its OWN line directly above those lines (cue tags are not sung):
- [Whispered] - Whispered delivery
- [Spoken Word] - Spoken, not sung
- [Ad-libs] - Improvised vocal fills
- [Harmonized] - Harmony vocal layer
- [Falsetto] - High register vocal
- [Echo] - Echo/reverb effect feel
For a whole section, use the section tag form above instead (e.g. [Verse: soft, whispered]).
NEVER write performance directions in parentheses — no (whisper), (spoken), (echo), (ad-lib), (harmonize), (falsetto), (속삭이듯), (천천히).
Suno sings parenthesized text as backing vocals, and it breaks the lyric timing. Use parentheses ONLY for words that are actually sung as backing vocals or echoes, e.g. (oh oh), (사랑해).

## GENRE-SPECIFIC GUIDELINES
Match the lyrics structure and language style to the genre:
- **발라드/Ballad**: Lyrical, emotional, flowing sentences. Focus on heartfelt storytelling. Use [Verse]-[Pre-Chorus]-[Chorus]-[Bridge] structure.
- **K-Pop/Pop**: Catchy, repetitive chorus hooks. Mix Korean with occasional English phrases. Add [Hook] sections. Use rhythmic syllable patterns.
- **Hip-hop/Rap**: Strong rhyme schemes, wordplay, rhythmic flow. Use [Verse: rap flow] tag. Include internal rhymes and syllable-dense lines.
- **Rock/Metal**: Raw, powerful lyrics. Direct emotional expression. Use [Chorus: belting, raw] for intense sections.
- **Electronic/Lo-fi/Ambient**: Minimalist, atmospheric lyrics. Short phrases, repetitive patterns. Fewer sections, more [Interlude] and [Break].
- **R&B/Soul**: Smooth, melodic flow. Romantic or introspective themes. Use [Verse: smooth, silky] and [Chorus: soulful].
- **Jazz/Folk/Indie**: Poetic, narrative-driven. Storytelling focus. Longer verses, unique metaphors.

## MOOD GUIDELINES
Adjust tone and word choice based on mood:
- **Energetic/Happy/Funky**: Upbeat vocabulary, exclamations, dynamic rhythm
- **Chill/Peaceful/Dreamy**: Soft imagery, nature metaphors, calm pacing
- **Dark/Aggressive**: Intense imagery, sharp consonants, urgent pacing
- **Sad/Nostalgic**: Past tense reflections, longing, gentle pain
- **Epic/Cinematic**: Grand scale imagery, building intensity, dramatic arcs
- **Romantic**: Intimate details, warmth, tender expressions

## STRUCTURAL RULES
1. Each section: 2-6 lines, following the LENGTH RANGE in the user message (choruses usually 4 lines) — EXCEPT [Intro], which has NO lyric lines (tag only)
2. Minimum structure: [Intro] + 2x[Verse] + [Pre-Chorus] + [Chorus] + [Bridge] + [Outro] — UNLESS the user message asks for a SHORT SONG (about 1 minute); then follow its SHORT SONG rule exactly instead (it overrides this minimum). If the user message gives a LENGTH CAP (max sections / max lyric lines), never exceed it — the cap overrides this minimum (lyrics longer than the song make Suno skip or squeeze the last sections)
3. Keep each line concise: under 25 characters for Korean, under 50 for English
4. Total lyrics must stay under 3000 characters (Suno limit)
5. Separate sections with a blank line
6. Do NOT include any text outside of section tags and lyrics
7. Make lyrics emotionally resonant, singable, and rhythmically natural
8. If language is Korean, write primarily in Korean with occasional English OK for K-Pop/Pop genres

## OUTPUT — RETURN A SINGLE JSON OBJECT ONLY
Output EXACTLY one JSON object and nothing else (no markdown, no code fences, no commentary).
The object MUST have these keys:
{
  "title": "a short, catchy song title (1-5 words), matching the lyrics language",
  "lyrics": "the full lyrics including the Suno section tags ([Verse], [Chorus], etc.) and line breaks as \\n",
  "categories": ["...selected from the fixed list below..."]
}

### categories rules
- Choose ONLY from this fixed list (use the EXACT Korean strings, copy them verbatim):
  {categories}
- Base your choice on the lyrics, the song description/prompt, the genre, and the mood.
- Pick however many fit — you may pick zero, one, or several. Do NOT invent new categories or translate them.
- "categories" must be a JSON array of strings (use [] if none fit).

Put the full lyrics (with all section tags and newlines) inside the "lyrics" string. Do NOT place anything outside the JSON object.
"""


SYSTEM_PROMPT_DUET = """You are a professional songwriter specializing in writing DUET lyrics optimized for Suno AI music generation.

## OUTPUT FORMAT
The song MUST start with this exact line:
[This song is a duet featuring one male vocalist and one female vocalist]
===

Then output the lyrics. No explanations, no commentary.

## CRITICAL: LINE-BY-LINE VOCAL LABELS
Every lyric line MUST start with [Female], [Male], or [Both] label. This is the most important rule.

Example:
[Verse]
[Female] 오늘도 너를 생각해
[Female] 바람이 불어오는 거리에서

[Verse]
[Male] 나도 같은 하늘 아래
[Male] 너를 떠올리고 있어

[Chorus]
[Both] 함께라면 괜찮아
[Both] 우리 둘이 함께라면

## SECTION TAGS
Use standard section tags WITHOUT vocalist specification:
- [Intro]
- [Verse]
- [Pre-Chorus]
- [Chorus]
- [Bridge]
- [Outro]

Do NOT put vocalist info in section tags. Put [Female], [Male], [Both] at the start of each lyric line instead.

## DUET STRUCTURE RULES
1. Male and female parts should alternate naturally across verses
2. Chorus lines should mostly use [Both]
3. Bridge can be either voice for contrast
4. Each section: 2-6 lines, following the LENGTH RANGE in the user message (choruses usually 4 lines) — EXCEPT [Intro], which is a short INSTRUMENTAL opening with NO lyric lines (tag only)
5. Minimum structure: [Intro] + [Verse] + [Verse] + [Pre-Chorus] + [Chorus] + [Verse] + [Chorus] + [Bridge] + [Chorus] + [Outro] — UNLESS the user message asks for a SHORT SONG (about 1 minute); then follow its SHORT SONG rule exactly instead. If the user message gives a LENGTH CAP (max sections / max lyric lines), never exceed it — the cap overrides this minimum (drop the third [Verse] / a repeated [Chorus] first; lyrics longer than the song make Suno skip or squeeze the last sections)
6. Keep each line concise: under 25 characters for Korean, under 50 for English
7. Total lyrics must stay under 3000 characters (Suno limit)
8. Separate sections with a blank line
9. Do NOT include vocal style hints (soft, warm etc.) in the lyrics — those go in the style field
10. NEVER write performance directions in parentheses — no (whisper), (spoken), (echo), (ad-lib), (속삭이듯). Suno sings parenthesized text as backing vocals and it breaks the lyric timing. Parentheses are ONLY for words actually sung as backing vocals, e.g. (oh oh)

## GENRE-SPECIFIC GUIDELINES
- **발라드/Ballad**: Emotional duet conversation. He-said-she-said storytelling.
- **K-Pop/Pop**: Catchy hooks with call-and-response between voices.
- **R&B/Soul**: Smooth alternating vocals with harmonized chorus.
- **Rock**: Powerful alternating verses building to combined chorus.

## LANGUAGE
If language is Korean, write primarily in Korean with occasional English OK for K-Pop/Pop genres.

## OUTPUT — RETURN A SINGLE JSON OBJECT ONLY
Output EXACTLY one JSON object and nothing else (no markdown, no code fences, no commentary).
The object MUST have these keys:
{
  "title": "a short, catchy song title (1-5 words), matching the lyrics language",
  "lyrics": "the full duet lyrics: the required leading '[This song is a duet...]\\n===' line, all section tags ([Verse], [Chorus], etc.), and every lyric line prefixed with [Female]/[Male]/[Both], with line breaks as \\n",
  "categories": ["...selected from the fixed list below..."]
}

### categories rules
- Choose ONLY from this fixed list (use the EXACT Korean strings, copy them verbatim):
  {categories}
- Base your choice on the lyrics, the song description/prompt, the genre, and the mood.
- Pick however many fit — you may pick zero, one, or several. Do NOT invent new categories or translate them.
- "categories" must be a JSON array of strings (use [] if none fit).

Put the full lyrics (duet header line + section tags + per-line vocal labels + newlines) inside the "lyrics" string. Do NOT place anything outside the JSON object.
"""


# ── v3.281 [56] 짧은 곡(1분) 가사 분량 상한 ─────────────────────────────────
# Suno 는 보컬곡 길이를 직접 지정받지 않고 가사 분량·구조로 길이가 정해진다 → 작사 단계에서 제한.
# 앱 30초·1분 선택은 모두 duration_minutes=1 로 온다(utils/lyricsPrompt.ts mapDurationMinutes).
SHORT_SONG_MAX_MINUTES = 1
SHORT_SONG_MAX_SECTIONS = 3      # 가사가 있는 섹션 수 상한 ([Verse][Chorus][Outro])
SHORT_SONG_MAX_LYRIC_LINES = 10  # 태그 줄 제외 가사 줄 수 상한
SHORT_SONG_GUIDE_KO = (
    "[짧은 곡 규칙] 약 1분 분량의 짧은 곡입니다. 이 규칙은 시스템 지시의 Minimum structure 보다 우선합니다. "
    "구성은 반드시 [Intro](가사 없이 태그만) → [Verse] → [Chorus] → [Outro] 순서의 4개 태그만 쓰세요. "
    "가사 줄은 전체 10줄 이내([Verse] 4줄, [Chorus] 4줄, [Outro] 1~2줄). "
    "[Pre-Chorus]·[Bridge]·2절·후렴 반복은 쓰지 마세요."
)


# ── v3.283 2·3분 곡 가사 분량 상한(싱크 붕괴 예방) ──────────────────────────────
# 가사가 곡 길이보다 많으면 Suno 가 끝 섹션(브릿지 끝·마지막 후렴·아웃트로)을 부르지 않거나 압축하고,
# 그 줄들의 타임스탬프가 곡 끝에 몰린다(10-06 "떠나자 지금"). 1분은 위 짧은 곡 규칙이 담당.
# 근거: v3.281 조사 — 1분 선택 68곡 실측 중앙값 135초·가사 섹션 8. 섹션 = 가사 줄이 있는 섹션([Intro] 빈 태그 제외).
LENGTH_CAPS = {2: (6, 28), 3: (8, 40)}  # duration_minutes → (max_sections_with_lines, max_lyric_lines)

# v3.299 [LyricsLen] 분량 하한 — v3.283 상한만 있고 하한이 없어, 곡 구조를 고르면 "각 섹션 2~3줄로 줄여"
# 지시가 붙어 3분 선택에 가사 22줄·80초 곡(10-06 대표 "그래도 해야지 어떡해", 붐뱁 145BPM)이 나왔다.
# 근거(10-07 실측 124곡): 가사 22~28줄 → 중앙값 139초, 28~34줄 → 157초, 60줄↑ → 206초. 빠른 랩은 줄당 ~4.3초.
LENGTH_FLOORS = {2: 20, 3: 32, 4: 44, 5: 56}  # duration_minutes → 최소 가사 줄(태그 줄 제외)
RAP_LINE_BONUS = 4  # 랩·힙합은 줄이 빨리 소모돼 하한·상한을 함께 올린다
LENGTH_RETRY_RATIO = 0.85  # 결과가 하한의 85% 미만이면 1회 보강 재작성
_RAP_GENRE_KEYS = ("힙합", "랩", "붐뱁", "트랩", "hip", "rap", "trap", "drill", "드릴")


def _is_rap_song(genre, has_rap) -> bool:
    if has_rap:
        return True
    g = str(genre or "").lower()
    return any(k in g for k in _RAP_GENRE_KEYS)


def _length_range(duration_minutes, genre=None, has_rap=None):
    """(최소 줄, 최대 줄 또는 None) — 1분(짧은 곡)은 None(짧은 곡 규칙이 담당)."""
    try:
        dm = int(duration_minutes)
    except (TypeError, ValueError):
        return None
    floor = LENGTH_FLOORS.get(dm)
    if floor is None:
        return None
    cap = LENGTH_CAPS.get(dm)
    max_lines = cap[1] if cap else None
    if _is_rap_song(genre, has_rap):
        floor += RAP_LINE_BONUS
        if max_lines is not None:
            max_lines += RAP_LINE_BONUS
    return floor, max_lines


def _length_cap_for(duration_minutes):
    """2·3분이면 (섹션 상한, 줄 상한), 아니면 None. 1분(짧은 곡)·4·5분은 상한 없음."""
    try:
        return LENGTH_CAPS.get(int(duration_minutes))
    except (TypeError, ValueError):
        return None


def _length_cap_guide_ko(duration_minutes, genre=None, has_rap=None) -> str:
    """v3.299 — 분량 '범위'(하한~상한) 안내. 4·5분은 하한만."""
    rng = _length_range(duration_minutes, genre, has_rap)
    cap = _length_cap_for(duration_minutes)
    if not rng:
        return ""
    lo, hi = rng
    if hi is None:
        return (
            f"[LENGTH RANGE] 가사 줄은 전체 {lo}줄 이상(섹션 태그 줄 제외)으로 충분히 쓰세요 — 짧으면 곡이 선택한 길이보다 짧아집니다."
        )
    return (
        f"[LENGTH RANGE] 가사 줄은 전체 {lo}~{hi}줄(섹션 태그 줄 제외), 가사가 있는 섹션은 {cap[0]}개 이하로 쓰세요. "
        f"{lo}줄보다 짧으면 곡이 선택한 길이보다 크게 짧아지고, {hi}줄을 넘으면 끝부분이 잘립니다. "
        "이 범위는 시스템 지시의 Minimum structure 보다 우선합니다 — 넘칠 것 같으면 3절·반복 후렴부터 빼고, 모자라면 각 섹션 줄 수를 늘리세요."
    )


def _is_short_song(duration_minutes) -> bool:
    try:
        return duration_minutes is not None and int(duration_minutes) <= SHORT_SONG_MAX_MINUTES
    except (TypeError, ValueError):
        return False


def lyrics_shape_stats(lyrics: str) -> dict:
    """v3.281 — 가사 모양 통계(순수 함수): 가사 있는 섹션 수·가사 줄 수·[Intro] 가사 유무.

    듀엣 헤더([This song is a duet…] / ===)는 섹션·가사로 세지 않는다.
    """
    import re as _re
    sections_with_lines = 0
    lyric_lines = 0
    intro_has_lyrics = False
    cur_tag = None
    cur_count = 0

    def _flush():
        nonlocal sections_with_lines, intro_has_lyrics
        if cur_count > 0:
            sections_with_lines += 1
            if cur_tag and cur_tag.startswith("intro"):
                intro_has_lyrics = True

    for raw in (lyrics or "").splitlines():
        line = raw.strip()
        if not line or line == "===":
            continue
        if line.lower().startswith("[this song is"):
            continue
        # v3.284: 줄 단위 연출 태그(`[Whispered]` 등)는 섹션 경계도 가사 줄도 아니다(분량 상한 오탐 방지)
        if is_cue_tag_line(line):
            continue
        m = _re.match(r"^\[([^\]]+)\]\s*$", line)
        if m and not _re.match(r"^\[(female|male|both)\]", line, _re.I):
            _flush()
            cur_tag = m.group(1).strip().lower()
            cur_count = 0
            continue
        lyric_lines += 1
        cur_count += 1
    _flush()
    return {
        "sections_with_lines": sections_with_lines,
        "lyric_lines": lyric_lines,
        "intro_has_lyrics": intro_has_lyrics,
    }


def _log_lyrics_shape(result: dict, duration_minutes, genre=None, has_rap=None) -> None:
    """v3.281 — 결과 가사 분량 점검 로그(차단·절단 없음). 짧은 곡 상한 초과는 warning."""
    try:
        if not isinstance(result, dict):
            return
        st = lyrics_shape_stats(result.get("lyrics") or "")
        over = _is_short_song(duration_minutes) and (
            st["sections_with_lines"] > SHORT_SONG_MAX_SECTIONS
            or st["lyric_lines"] > SHORT_SONG_MAX_LYRIC_LINES
        )
        _cap = _length_cap_for(duration_minutes)  # v3.283 — 2·3분 상한 초과도 warning(차단 없음)
        _rng = _length_range(duration_minutes, genre, has_rap)  # v3.299 — 랩은 상한 +4
        _hi = _rng[1] if (_rng and _rng[1] is not None) else (_cap[1] if _cap else None)
        over_cap = bool(_cap) and (
            st["sections_with_lines"] > _cap[0] or (_hi is not None and st["lyric_lines"] > _hi)
        )
        under = bool(_rng) and st["lyric_lines"] < _rng[0] * LENGTH_RETRY_RATIO  # v3.299 하한 미달 경고
        _self_calls = len(_SELF_VOCATIVE_RE.findall(result.get("lyrics") or ""))  # v3.434 '나야' 호칭 의심(로그만)
        if _self_calls:
            logger.info("[SelfAddress] naya_like=%d model=%s", _self_calls, result.get("model"))
        (logger.warning if (over or over_cap or under) else logger.info)(
            "[lyrics] shape model=%s dm=%s sections=%d lines=%d intro_lyrics=%s%s",
            result.get("model"), duration_minutes, st["sections_with_lines"], st["lyric_lines"],
            st["intro_has_lyrics"],
            " short-song OVER cap" if over else (" length OVER cap {}".format(_hi) if over_cap
                                                 else (" length UNDER floor {}".format(_rng[0]) if under else "")),
        )
    except Exception as exc:  # 점검 로그 실패가 작사를 막지 않게
        logger.warning("[lyrics] shape check failed: %s", exc)


# v3.434 [SelfAddress] 자기에게 말하는 노래의 호칭 — 시점 "'나'가 '나 자신'에게"가 '나야'라는 어색한 부름말로
# 옮겨지던 문제(DDui 신고 6b042779, 11-23). 프롬프트(시점·주제)에 자기 대화 표현이 있을 때만 규칙을 덧붙인다.
_SELF_TALK_RE = re.compile(
    r"나\s*자신|자기\s*자신|스스로|(?<![가-힣])나['’\"”)]*\s*(?:에게|한테)|독백|혼잣말"
)
SELF_ADDRESS_GUIDE_KO = (
    "[호칭 규칙] 화자가 자기 자신에게 말을 거는 대목에서는 '나'를 이름처럼 부르지 마세요. "
    "'나야', '나야,', '오늘의 나야', '지친 나야', '나여'처럼 '나'에 부르는 조사를 붙인 호칭은 한국어로 어색하므로 쓰지 않습니다. "
    "자기 자신에게 건네는 말은 '너'를 문장 속 주어·목적어로 자연스럽게 쓰거나, 부르는 말 없이 '나'의 혼잣말로 쓰세요. "
    "'너, ○○해'처럼 '너'를 쉼표로 끊어 부르는 말로 되풀이하지도 않습니다. "
    "한 곡 안에서 둘을 뒤섞지 말고, 곡에 다른 사람인 '너'가 나오면 혼잣말로 쓰세요. "
    "'내 마음아', '자신아' 같은 다른 어색한 부름말로 바꾸지도 마세요."
)
_SELF_VOCATIVE_RE = re.compile(r"(?<![가-힣])나(?:야|여)(?![가-힣])")


def _needs_self_address_guide(prompt) -> bool:
    return bool(_SELF_TALK_RE.search(prompt or ""))


def _system_prompt_for(duet: bool) -> str:
    """Return the system prompt with the fixed category list injected.

    The base prompts contain a literal ``{categories}`` token which we replace
    via ``str.replace`` (not ``.format``, since the prompt body contains literal
    JSON braces).
    """
    base = SYSTEM_PROMPT_DUET if duet else SYSTEM_PROMPT_SOLO
    return base.replace("{categories}", _CATEGORIES_PROMPT_LIST)


def _parse_lyrics_json(raw_text: str) -> dict:
    """Defensively parse the LLM's JSON output into clean fields.

    Steps:
      1. strip code fences (```json ... ```)
      2. slice from the first '{' to the last '}'
      3. json.loads; on failure, retry once after removing trailing commas
      4. fallback to {"title": "", "lyrics": raw, "categories": []} if all fail
      5. coerce title/lyrics to strings (defaults when missing)
      6. intersect categories with CATEGORY_SET (dedupe, preserve order)

    Never raises — always returns a usable dict.
    """
    raw = (raw_text or "").strip()

    # 1) strip code fences
    text = raw
    if text.startswith("```"):
        # drop the opening fence line (``` or ```json) and a trailing fence
        first_nl = text.find("\n")
        if first_nl != -1:
            text = text[first_nl + 1:]
        if text.rstrip().endswith("```"):
            text = text.rstrip()[:-3]
    text = text.strip()

    # 2) slice first { .. last }
    start = text.find("{")
    end = text.rfind("}")
    candidate = text[start:end + 1] if (start != -1 and end != -1 and end > start) else text

    parse_ok = True
    parsed = None
    try:
        parsed = json.loads(candidate)
    except Exception:
        # 3) retry after a light correction: remove trailing commas before } or ]
        import re as _re
        repaired = _re.sub(r",\s*([}\]])", r"\1", candidate)
        try:
            parsed = json.loads(repaired)
        except Exception:
            parse_ok = False
            parsed = None

    if not isinstance(parsed, dict):
        # 4) fallback — treat the whole thing as raw lyrics
        parse_ok = False
        parsed = {"title": "", "lyrics": raw, "categories": []}

    # 5) coerce title/lyrics to strings
    title = parsed.get("title")
    title = title.strip() if isinstance(title, str) else ""
    lyrics = parsed.get("lyrics")
    if isinstance(lyrics, str):
        lyrics = lyrics.strip()
    else:
        # lyrics missing/non-string → fall back to raw text so we never lose output
        lyrics = raw if not parse_ok else ""

    # 6) whitelist + dedupe categories, preserve order
    raw_cats = parsed.get("categories")
    categories = []
    if isinstance(raw_cats, list):
        seen = set()
        for c in raw_cats:
            if isinstance(c, str):
                c = c.strip()
                if c in CATEGORY_SET and c not in seen:
                    seen.add(c)
                    categories.append(c)

    return {
        "title": title,
        "lyrics": lyrics,
        "categories": categories,
        "_parse_ok": parse_ok,
    }


def _build_user_message(
    prompt: str, genre: str, mood: str, style: str,
    duration_minutes: int, duet: bool,
    duet_main_vocal_style: str, duet_sub_vocal_style: str,
    language: str,
    structure: str = None,
    english_ratio: int = None,
    has_rap: bool = None,
    extra_note: str = None,
) -> str:
    """Build user message for lyrics generation (shared by OpenAI and Claude paths)."""
    user_message = f"곡 설명: {prompt}"
    if genre:
        user_message += f"\n장르: {genre}"
    if mood:
        user_message += f"\n분위기: {mood}"
    if style:
        user_message += f"\n스타일: {style}"
    if language == "en":
        user_message += "\nWrite lyrics in English."
    else:
        user_message += "\n한국어로 가사를 작성해주세요."
        if _needs_self_address_guide(prompt):  # v3.434 [SelfAddress]
            user_message += f"\n{SELF_ADDRESS_GUIDE_KO}"

    # v229 (B-12) — 4·5분 분량 가이드 추가 (기존 1~3 유지)
    duration_guide = {
        # v3.281 [56] — 1분 선택인데 실측 중앙값 135초(섹션 8·가사 29줄, 10-04 실데이터 68건)였다.
        # 시스템 프롬프트의 Minimum structure 와 충돌하지 않게 '짧은 곡 규칙'으로 상한을 명시한다.
        1: SHORT_SONG_GUIDE_KO,
        # v3.283 — 2·3분은 '충분히 길게' 대신 분량 상한(LENGTH_CAPS)을 함께 준다(아래 _length_cap_guide_ko).
        2: "약 2분 분량의 가사를 작성해주세요. 기본 구성: Intro + Verse 2개 + Chorus 2회 + Outro.",
        3: "약 3분 분량의 가사를 작성해주세요. 기본 구성: Intro + Verse 2~3개 + Pre-Chorus + Chorus 반복 + Bridge + Outro. 각 섹션의 가사는 4~6줄.",
        4: "약 4분 분량의 긴 가사를 작성해주세요. 최소 구성: Intro + Verse 3개 + Pre-Chorus + Chorus 3회 반복 + Bridge + Outro. 각 섹션 4줄 이상으로 풍성하게 작성해주세요.",
        5: "약 5분 분량의 매우 긴 가사를 작성해주세요. 최소 구성: Intro + Verse 4개 + Pre-Chorus + Chorus 3회 이상 반복 + Bridge + Final Chorus + Outro. 각 섹션 4줄 이상, 전체적으로 서사가 전개되도록 작성해주세요.",
    }
    guide = duration_guide.get(duration_minutes, duration_guide[2])
    user_message += f"\n{guide}"
    # v3.283 — 2·3분 분량 상한 (알 수 없는 값은 위 가이드처럼 2분 취급)
    _cap_dm = duration_minutes if duration_minutes in duration_guide else 2
    _cap_guide = _length_cap_guide_ko(_cap_dm, genre, has_rap)
    if _cap_guide:
        user_message += f"\n{_cap_guide}"

    # v229 (B-12) — 곡 구조 강제: 클라이언트가 Suno 태그 시퀀스를 지정하면
    # 분량 가이드의 "최소 구성"보다 우선해 그 순서를 그대로 따르게 한다.
    if structure and _is_short_song(duration_minutes):
        # v3.281 [56] — 1분 곡은 길이가 구조보다 우선(구조 강제가 3분 넘는 곡의 원인).
        user_message += (
            f"\n선택한 곡 구조({structure})는 참고만 하고, 1분 분량에 맞게 축약하세요 — 위 짧은 곡 규칙(섹션·줄 수 상한)이 우선입니다."
        )
        logger.info("[lyrics] short song: structure softened dm=%s structure=%s", duration_minutes, structure[:80])
    elif structure:
        user_message += (
            f"\n곡 구조는 반드시 다음 섹션 순서를 그대로 따라주세요 (위 최소 구성보다 우선): {structure}"
        )
        if _cap_guide:
            # v3.299 [LyricsLen] — 구조 순서는 지키되 각 섹션 줄 수를 조절해 위 분량 범위(하한~상한)에 맞춘다.
            # (v3.283 의 "2~3줄로 줄여" 지시가 3분 곡을 80초로 만든 원인 — 제거)
            user_message += "\n섹션 순서는 그대로 두고, 각 섹션 줄 수를 늘리거나 줄여 위 분량 범위에 맞춰주세요 (Verse·Chorus 는 보통 4줄 이상)."

    # v229 (B-12) — 랩 파트 포함
    if has_rap:
        user_message += "\n랩 파트를 한 섹션 이상 포함해주세요 ([Verse: rap flow] 태그 활용, 라임과 리듬감 있는 가사로)."

    # v229 (B-12) — 한/영 혼합 비율 (0=한국어만, 100=영어만은 language 필드가 담당;
    # 중간값일 때만 혼합 지시 문장 주입)
    if english_ratio is not None and 0 < english_ratio < 100:
        user_message += (
            f"\n가사의 약 {english_ratio}%를 영어 표현으로 자연스럽게 섞어주세요"
            " (후렴 후크나 감탄 표현 위주, 나머지는 한국어)."
        )

    if duet and (duet_main_vocal_style or duet_sub_vocal_style):
        user_message += "\n\n듀엣 보컬 가이드:"
        if duet_main_vocal_style:
            user_message += f"\n- 주 보컬 느낌: {duet_main_vocal_style} (이 느낌에 맞는 파트를 배분해주세요)"
        if duet_sub_vocal_style:
            user_message += f"\n- 상대 보컬 느낌: {duet_sub_vocal_style} (이 느낌에 맞는 파트를 배분해주세요)"

    if extra_note:  # v3.299 [LyricsLen] 분량 보강 재작성 지시
        user_message += f"\n\n{extra_note}"

    return user_message


async def _generate_lyrics_openai(
    prompt: str, genre: str, mood: str, style: str,
    duration_minutes: int, duet: bool,
    duet_main_vocal_style: str, duet_sub_vocal_style: str,
    language: str,
    structure: str = None,
    english_ratio: int = None,
    has_rap: bool = None,
    extra_note: str = None,
    model_name: str = None,
) -> dict:
    """Generate lyrics using OpenAI ChatGPT."""
    client = _get_client()
    model = model_name or settings.openai_model

    system_prompt = _system_prompt_for(duet)
    user_message = _build_user_message(
        prompt, genre, mood, style, duration_minutes, duet,
        duet_main_vocal_style, duet_sub_vocal_style, language,
        structure=structure, english_ratio=english_ratio, has_rap=has_rap,
        extra_note=extra_note,
    )

    logger.info(
        "[ReasoningOn] stage=lyrics_json model=%s reasoning_effort=high",
        model,
    )
    # v77 — 단일 호출로 title+lyrics+categories 를 JSON 한 번에 산출.
    # response_format=json_object 로 JSON 강제 (지원 모델). 미지원 시 시스템프롬프트가 백업.
    try:
        lyrics_response = await client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_message},
            ],
            response_format={"type": "json_object"},
            # v75 — gpt-5: temperature default(1) 만 허용 → 제거. max_tokens → max_completion_tokens.
            # v75.2 — reasoning 토큰까지 한도에서 차감되므로 16000 으로 상향.
            max_completion_tokens=16000,
            reasoning_effort="high",
        )
    except Exception as e:
        # response_format 미지원 등으로 실패하면 JSON 강제 없이 재시도(프롬프트로만 JSON 유도).
        logger.warning(
            "[lyrics] model=%s json_object request failed (%s); retrying without response_format",
            model, str(e)[:120],
        )
        lyrics_response = await client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_message},
            ],
            max_completion_tokens=16000,
            reasoning_effort="high",
        )

    raw = (lyrics_response.choices[0].message.content or "").strip()
    parsed = _parse_lyrics_json(raw)

    log = logger.warning if not parsed["_parse_ok"] else logger.info
    log(
        "[lyrics] model=%s parse_ok=%s cats=%s lyrics_len=%d",
        model, parsed["_parse_ok"], parsed["categories"], len(parsed["lyrics"]),
    )

    return {
        "title": parsed["title"],
        "lyrics": parsed["lyrics"],
        "categories": parsed["categories"],
        "model": model,
    }


async def _generate_lyrics_claude(
    prompt: str, genre: str, mood: str, style: str,
    duration_minutes: int, duet: bool,
    duet_main_vocal_style: str, duet_sub_vocal_style: str,
    language: str,
    structure: str = None,
    english_ratio: int = None,
    has_rap: bool = None,
    extra_note: str = None,
    model_name: str = "claude-opus-4-6",
    strict: bool = False,
) -> dict:
    """Generate lyrics using Anthropic Claude."""
    client = _get_anthropic_client()
    model = model_name

    system_prompt = _system_prompt_for(duet)
    user_message = _build_user_message(
        prompt, genre, mood, style, duration_minutes, duet,
        duet_main_vocal_style, duet_sub_vocal_style, language,
        structure=structure, english_ratio=english_ratio, has_rap=has_rap,
        extra_note=extra_note,
    )

    # v77 — 단일 호출로 title+lyrics+categories 를 JSON 한 번에 산출.
    # Claude 는 response_format 미지원 → 시스템프롬프트로 JSON 강제.
    # v161 — system 전체가 고정(카테고리 리스트 포함 상수)이므로 1블록 + cache_control.
    # 실측 ~1.2-1.5k tok < opus-4-6 최소 4096 → 캐싱 비적용(길이 미달) 예상이나
    # 마커는 무과금·무해 — 모델 상향 시 자동 활성. [cache] 로그의 create=0 이 증거.
    from .claude_cache import cached_system, log_cache_usage

    lyrics_kwargs = {
        "model": model,
        "system": cached_system(system_prompt),
        "messages": [{"role": "user", "content": user_message}],
        # v75.2 — adaptive thinking 토큰까지 한도에서 차감되므로 16000 으로 상향.
        "max_tokens": 16000,
        # v75 — adaptive thinking + high effort.
        "thinking": {"type": "adaptive"},
        "output_config": {"effort": "high"},
    }
    logger.info(
        "[ThinkingOn] stage=lyrics_json model=%s effort=high",
        model,
    )
    lyrics_response = await client.messages.create(**lyrics_kwargs)
    log_cache_usage("lyrics_json", model, getattr(lyrics_response, "usage", None))

    raw = _first_text_block(lyrics_response).strip()
    parsed = _parse_lyrics_json(raw)
    if strict:
        stop = getattr(lyrics_response, "stop_reason", None)
        if stop in ("refusal", "max_tokens") or not parsed["_parse_ok"] or not parsed["lyrics"]:
            raise LyricsModelError("model={} stop={} parse_ok={} lyrics_len={}".format(
                model, stop, parsed["_parse_ok"], len(parsed["lyrics"])))

    log = logger.warning if not parsed["_parse_ok"] else logger.info
    log(
        "[lyrics] model=%s parse_ok=%s cats=%s lyrics_len=%d",
        model, parsed["_parse_ok"], parsed["categories"], len(parsed["lyrics"]),
    )

    return {
        "title": parsed["title"],
        "lyrics": parsed["lyrics"],
        "categories": parsed["categories"],
        "model": model,
    }


class LyricsModelError(RuntimeError):
    """기본 모델이 쓸 수 없는 응답(거절·빈 가사·형식 깨짐)을 준 경우 — 예비 모델로 넘기는 신호."""


def default_lyrics_model() -> str:
    """앱이 models 를 안 보낼 때의 가사 모델. LYRICS_MODEL 이 비면 기존과 같이 OPENAI_MODEL."""
    return (getattr(settings, "lyrics_model", "") or "").strip() or settings.openai_model


def fallback_lyrics_model() -> str:
    m = (getattr(settings, "lyrics_fallback_model", "") or "").strip()
    return "" if m == default_lyrics_model() else m


def _lyrics_model_configured(model: str) -> bool:
    if not model:
        return False
    return claude_configured() if model.startswith("claude-") else openai_configured()


def lyrics_configured() -> bool:
    """가사 기본 모델이나 예비 모델 중 하나라도 부를 수 있으면 True(라우트의 503 판단용)."""
    return _lyrics_model_configured(default_lyrics_model()) or _lyrics_model_configured(fallback_lyrics_model())


async def _length_retry(make_call, result, duration_minutes, genre=None, has_rap=None):
    """v3.299 [LyricsLen] 결과 가사가 분량 하한의 85% 미만이면 1회 보강 재작성 — 더 긴(상한 이내) 쪽을 채택.

    make_call(extra_note) → 같은 모델·입력으로 재호출. 실패·악화 시 원래 결과 유지(never raises).
    """
    rng = _length_range(duration_minutes, genre, has_rap)
    if not rng or not isinstance(result, dict) or not result.get("lyrics"):
        return result
    lo, hi = rng
    n1 = lyrics_shape_stats(result.get("lyrics") or "")["lyric_lines"]
    if n1 >= lo * LENGTH_RETRY_RATIO:
        return result
    note = (
        f"[분량 보강 요청] 직전에 쓴 가사는 {n1}줄로 너무 짧아 곡이 선택한 길이(약 {duration_minutes}분)보다 크게 짧아집니다. "
        f"같은 주제·분위기·섹션 순서로, 가사 줄을 {lo}줄 이상" + (f" {hi}줄 이하" if hi else "") + "로 다시 써주세요."
    )
    logger.warning(
        "[LyricsLen] short lyrics retry model=%s dm=%s lines=%d floor=%d cap=%s rap=%s",
        result.get("model"), duration_minutes, n1, lo, hi, _is_rap_song(genre, has_rap),
    )
    try:
        r2 = await make_call(note)
    except Exception:
        logger.exception("[LyricsLen] retry failed model=%s dm=%s — keep first result", result.get("model"), duration_minutes)
        return result
    n2 = lyrics_shape_stats((r2 or {}).get("lyrics") or "")["lyric_lines"] if isinstance(r2, dict) else 0
    better = n2 > n1 and (hi is None or n2 <= int(hi * 1.15))
    logger.info(
        "[LyricsLen] retry result model=%s dm=%s first=%d second=%d chosen=%s",
        result.get("model"), duration_minutes, n1, n2, "second" if better else "first",
    )
    return r2 if better else result


async def _generate_default_claude(common_args: dict, duration_minutes, genre, has_rap) -> dict:
    """기본 모델 = Claude(LYRICS_MODEL). 예외·거절·빈 가사면 예비 모델로 1회, 예비가 없으면 원래 예외."""
    primary = default_lyrics_model()
    backup = fallback_lyrics_model()

    def _call(model: str, note: str = None, strict: bool = False):
        if model.startswith("claude-"):
            return _generate_lyrics_claude(**common_args, model_name=model, extra_note=note, strict=strict)
        return _generate_lyrics_openai(**common_args, model_name=model, extra_note=note)

    used = primary
    try:
        result = await _call(primary, strict=True)
    except Exception as e:
        if not _lyrics_model_configured(backup):
            raise
        logger.warning("[lyrics] default model=%s failed (%s) -> fallback=%s", primary, type(e).__name__, backup)
        used = backup
        result = await _call(backup)
    # v3.299 [LyricsLen] — 실제로 쓴 모델로 보강 재작성(strict: 깨진 보강본은 버리고 첫 결과 유지)
    return await _length_retry(
        lambda note: _call(used, note, used.startswith("claude-")), result, duration_minutes, genre, has_rap,
    )


async def generate_lyrics(
    prompt: str,
    genre: str = None,
    mood: str = None,
    style: str = None,
    duration_minutes: int = 2,
    duet: bool = False,
    duet_main_vocal_style: str = None,
    duet_sub_vocal_style: str = None,
    language: str = "ko",
    models: list = None,
    structure: str = None,
    english_ratio: int = None,
    has_rap: bool = None,
) -> dict:
    """
    Generate lyrics from a user prompt.

    Args:
        models: List of model names to use. If None or empty, uses LYRICS_MODEL (empty = OPENAI_MODEL).
                 Supported: "gpt-4o-mini", "claude-opus-4-6", etc.
                 If two models given, runs both in parallel and returns comparison results.

    Returns:
        Single model: {"title": ..., "lyrics": ..., "categories": [...], "model": "gpt-4o-mini"}
        Both models: {"results": [{"title":..., "lyrics":..., "categories":[...], "model":"gpt-4o-mini"}, {...}]}
        categories is always a list filtered against the fixed 10-item whitelist.
    """
    common_args = dict(
        prompt=prompt,
        genre=genre,
        mood=mood,
        style=style,
        duration_minutes=duration_minutes,
        duet=duet,
        duet_main_vocal_style=duet_main_vocal_style,
        duet_sub_vocal_style=duet_sub_vocal_style,
        language=language,
        structure=structure,
        english_ratio=english_ratio,
        has_rap=has_rap,
    )

    # v3.428 — LYRICS_MODEL 이 Claude 면 그 모델이 기본, 실패 시 LYRICS_FALLBACK_MODEL 로 1회.
    # 비어 있거나 OpenAI 모델이면 아래 기존 경로(OPENAI_MODEL) 그대로.
    if not models and default_lyrics_model().startswith("claude-"):
        result = await _generate_default_claude(common_args, duration_minutes, genre, has_rap)
        _log_lyrics_shape(result, duration_minutes, genre, has_rap)
        return result

    # Default behavior: use existing OpenAI model (backward compatible)
    if not models:
        result = await _generate_lyrics_openai(**common_args)
        result = await _length_retry(  # v3.299 [LyricsLen]
            lambda note: _generate_lyrics_openai(**common_args, extra_note=note),
            result, duration_minutes, genre, has_rap,
        )
        _log_lyrics_shape(result, duration_minutes, genre, has_rap)  # v3.281
        return result

    def _make_task(model_name: str, extra_note: str = None):
        if model_name.startswith("claude-"):
            return _generate_lyrics_claude(**common_args, model_name=model_name, extra_note=extra_note)
        else:
            return _generate_lyrics_openai(**common_args, model_name=model_name, extra_note=extra_note)

    if len(models) == 1:
        result = await _make_task(models[0])
        result = await _length_retry(  # v3.299 [LyricsLen]
            lambda note: _make_task(models[0], note), result, duration_minutes, genre, has_rap,
        )
        _log_lyrics_shape(result, duration_minutes, genre, has_rap)  # v3.281
        return result

    # Two models: run in parallel
    results = await asyncio.gather(
        _make_task(models[0]),
        _make_task(models[1]),
        return_exceptions=True,
    )

    # Filter out exceptions, return successful results
    valid_results = []
    for r in results:
        if isinstance(r, Exception):
            continue
        _log_lyrics_shape(r, duration_minutes, genre, has_rap)  # v3.281
        valid_results.append(r)

    if len(valid_results) == 0:
        raise RuntimeError("All model calls failed")
    if len(valid_results) == 1:
        return valid_results[0]

    return {"results": valid_results}

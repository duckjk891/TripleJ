"""v3.396 [SnsV9] SNS(9:16) 공유영상 새 디자인 — 대표 확정 시안(2026-10-22, downloads/SNS영상_시안).

배치(1080×1920 기준, 숏폼 앱 UI 가림 회피):
  - 위쪽 줄(y≈196~260): 왼쪽 '♪ 제목 · 아티스트'(에스코어 드림, 기울임 없음) · 오른쪽 MAIDOL 로고
    (앱 상단바 로고 재현 — Roboto Bold, letterSpacing 1@24px 비례, 'AI' #A855F7, 옅은 그림자).
    맨 위 약 9%는 틱톡·릴스·쇼츠 상단 탭/검색 아이콘이 덮어 피한다. 위쪽 340px 은 옅은 어두운 그라데이션.
  - 'AI 생성': (v3.405) 오른쪽 위 MAIDOL 로고 바로 아래 작은 글씨 — 칩·띠·그라데이션 없음.
  - 가사 자막 뒤 옅은 어두운 띠(가사 밴드 중심 기준) — 어떤 글자색이어도 읽히게.
  - 시작 타이틀(0~2.5초): 큰 제목(에스코어 드림 기울임)·아티스트(연보라). 이때 위쪽 '♪' 줄은 숨김.
  - 끝 장면(마지막 3초): 흐린 커버 + '내 이야기로 / 노래 만들기' + app.maidol.ai.kr + MAIDOL 로고.
글꼴: 에스코어 드림 5 Medium(원본 OTF, 수정 금지 라이선스 — SCDream_LICENSE.png), Roboto(OFL — OFL-Roboto.txt).
"""
from __future__ import annotations

import logging
import os

logger = logging.getLogger(__name__)

FONTS_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "assets", "fonts")
_SC = os.path.join(FONTS_DIR, "SCDream5.otf")
_ROBOTO = os.path.join(FONTS_DIR, "Roboto-VF.ttf")
# v3.405(대표 "로고가 상단바와 달라 보인다" → 앱·영상 모두 Inter Bold 로 통일): Inter(OFL) wght700·opsz24 정적 인스턴스
_INTER_BOLD = os.path.join(FONTS_DIR, "Inter-Bold.ttf")
AI_LABEL = "Made with AI"  # v3.405(대표 선택): 'AI 생성' 대신
# v3.405(대표 10-23 "하단에 너무 붙어 있어 공유 때 안 보일 수도"): 한 줄 자막 '아래'(margin_v 480 →
#   자막 아래 끝 y=1440) 바로 밑. 숏폼 하단 UI(설명·아이디, 아래 20% = y≥1536)보다 위.
#   → 대표 "너무 올렸다, 조금 내려" — 맨 아래(1860)와 1470 사이, 자막과 넉넉히 떨어진 1580(82%).
AI_LABEL_TOP = 1580         # 글자 위쪽 y(px, 1920 기준)
AI_LABEL_SIZE = 26
# 끝 장면 행동 유도(대표 10-23): 영상 속 그림은 못 누르고, 쇼츠·릴스·틱톡은 게시글 설명 링크도 대부분
#   눌리지 않는다(사용자 본인 계정이라 프로필 링크도 우리 것이 아님) → 'MAIDOL 검색' 유도 + 스토어 한 줄.
END_CTA = "MAIDOL 검색하고 나도 만들기"
STORE_LINE = "App Store · Google Play에서 다운로드"
_FALLBACK = os.path.join(FONTS_DIR, "NanumGothic-Regular.ttf")

W, H = 1080, 1920
INTRO_SECONDS = 2.5          # 시작 타이틀 표시 시간
OUTRO_SECONDS = 3.0          # 끝 장면 표시 시간
OUTRO_MIN_VIDEO = 10.0       # 이보다 짧으면 끝 장면을 영상 길이의 30%(최소 1.5초)로 줄인다
# v3.397(대표 10-22 "우리 링크로 들어올 수 있는 창구는 무조건 있어야"): 끝 장면(app.maidol.ai.kr)은 항상 넣는다.
#   cards="0" 은 이제 '시작 타이틀만 빼기'(이름 `_nc` 는 그대로).
SNS_MAX_SECONDS = 180.0      # 유튜브 쇼츠 3분 상한 — 넘으면 3분에서 페이드아웃
FADE_SECONDS = 3.0
# v3.405(대표 "이미지와 텍스트 가운데 정렬이 안 맞는다"): 좌우 대칭 여백 → 자막 중심 = 화면 중심(이미지와 일치).
#   오른쪽 좋아요 버튼 줄(약 150px)은 양쪽을 같이 넓혀서 피한다.
SAFE_MARGIN_L = 150          # 자막 좌우 여백(대칭)
SAFE_MARGIN_R = 150
TOP_ROW_Y = 178              # 위쪽 줄 y (상단 탭·검색 아이콘 영역 9%=173 아래) — v3.405: 가운데 커버(위 끝 247) 와 안 닿게
LOGO_SIZE = 66               # 앱 상단바 24px 로고를 1080 폭 기준으로 환산한 크기
CHIP_Y = int(H * 0.80) - 70  # 'AI 생성' 칩 y (하단 설명·계정명 영역 위)
CHIP_RIGHT = W - 170
PURPLE = (168, 85, 247, 255)
LAVENDER = (201, 167, 251, 255)
SKEW = 0.21                  # skewX −11.9° (앱 MV 자막과 동일)


def _font(path: str, size: int):
    from PIL import ImageFont
    try:
        return ImageFont.truetype(path, size)
    except Exception:  # noqa: BLE001
        logger.warning("[SnsV9] font load failed path=%s — fallback", os.path.basename(path))
        return ImageFont.truetype(_FALLBACK, size)


def _has_glyph(font, ch: str) -> bool:
    """글꼴에 글자가 있는지 — 없는 글자는 빈 마스크(에스코어 드림은 한글 2,350자만, 예: '캪')."""
    if ch.isspace():
        return True
    try:
        return font.getmask(ch).getbbox() is not None
    except Exception:  # noqa: BLE001
        return False


def _runs(text: str, font, fallback):
    """글자별로 기본 글꼴에 없으면 대체 글꼴(나눔고딕)로 — [(조각, 글꼴)]."""
    out = []
    for ch in text:
        f = font if _has_glyph(font, ch) else fallback
        if out and out[-1][1] is f:
            out[-1] = (out[-1][0] + ch, f)
        else:
            out.append((ch, f))
    return out


def text_width(draw, text: str, font) -> float:
    fb = _font(_FALLBACK, font.size)
    return sum(draw.textlength(t, font=f) for t, f in _runs(text, font, fb))


def draw_text(draw, xy, text: str, font, fill) -> None:
    """대체 글꼴 포함 그리기 — 왼쪽 위 기준."""
    fb = _font(_FALLBACK, font.size)
    x, y = xy
    for t, f in _runs(text, font, fb):
        draw.text((x, y), t, font=f, fill=fill)
        x += draw.textlength(t, font=f)


def _soft_text(img, xy, text: str, font, fill=(255, 255, 255, 255), glow_alpha: int = 110) -> None:
    """옅게 번진 그림자(글씨가 배경에 묻히지 않을 만큼만) + 글자. 테 없는 요즘 SNS 자막 느낌."""
    from PIL import Image, ImageDraw, ImageFilter
    w = int(text_width(ImageDraw.Draw(img), text, font)) + 40
    h = font.size + 30
    sh = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw_text(ImageDraw.Draw(sh), (20, 12), text, font, (0, 0, 0, glow_alpha))
    sh = sh.filter(ImageFilter.GaussianBlur(5))
    img.alpha_composite(sh, (int(xy[0]) - 20, int(xy[1]) - 12))
    draw_text(ImageDraw.Draw(img), xy, text, font, fill)


def _roboto_bold(size: int):
    """v3.405: 로고 글꼴 = Inter Bold(정적). 파일이 없으면 기존 Roboto 가변 글꼴 Bold 로 폴백."""
    if os.path.exists(_INTER_BOLD):
        return _font(_INTER_BOLD, size)
    f = _font(_ROBOTO, size)
    try:
        axes = f.get_variation_axes()
        f.set_variation_by_axes([700 if a.get("name") in (b"Weight", "Weight") else 100 for a in axes])
    except Exception:  # noqa: BLE001 — 정적 폰트/미지원이면 그대로
        pass
    return f


def _fit(draw, text: str, path: str, size: int, max_w: int, min_size: int):
    """max_w 안에 들어가도록 글자 크기를 줄이고, 최소 크기에서도 넘치면 말줄임."""
    while size > min_size and text_width(draw, text, _font(path, size)) > max_w:
        size -= 4
    f = _font(path, size)
    if text_width(draw, text, f) <= max_w:
        return text, f
    t = text
    while t and text_width(draw, t + "…", f) > max_w:
        t = t[:-1]
    return (t.rstrip() + "…") if t else "…", f


def lockup(img, x_right: float, y: float, size: int, shadow: bool = False) -> int:
    """MAIDOL 로고(앱 상단바 재현) — 오른쪽 끝 x_right 정렬. 반환: 로고 폭."""
    from PIL import ImageDraw
    d = ImageDraw.Draw(img)
    f = _roboto_bold(size)
    sp = size / 24.0
    w = sum(d.textlength(c, font=f) for c in "MAIDOL") + sp * 5
    x = x_right - w
    off = max(2, round(size * 0.05))
    for ch in "MAIDOL":
        if shadow:  # v3.405(대표 "그림자 처리 왜?") — 기본 없음
            d.text((x + off, y + off), ch, font=f, fill=(0, 0, 0, 170))
        d.text((x, y), ch, font=f, fill=PURPLE if ch in "AI" else (255, 255, 255, 255))
        x += d.textlength(ch, font=f) + sp
    return int(round(w))


def _italic_text(img, cx: float, cy: float, text: str, font, fill=(255, 255, 255, 255), shadow: int = 5):
    """에스코어 드림 기울임(합성 skew) + 그림자 — 가운데 정렬."""
    from PIL import Image, ImageDraw
    probe = ImageDraw.Draw(img)
    tw = int(text_width(probe, text, font)) + 80
    th = font.size + 60
    layer = Image.new("RGBA", (tw, th), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    draw_text(d, (40 + shadow, 25 + shadow), text, font, (0, 0, 0, 230))
    draw_text(d, (40, 25), text, font, fill)
    layer = layer.transform(layer.size, Image.AFFINE, (1, SKEW, -SKEW * th / 2, 0, 1, 0), Image.BICUBIC)
    img.alpha_composite(layer, (int(cx - tw / 2), int(cy - th / 2)))


def _band(img, y0: int, y1: int, alpha: int, colour=(10, 6, 25)):
    """가운데가 가장 진한 세로 그라데이션 띠."""
    from PIL import Image, ImageDraw
    y0, y1 = max(0, y0), min(img.height, y1)
    if y1 - y0 < 2:
        return
    g = Image.new("RGBA", (img.width, y1 - y0), (0, 0, 0, 0))
    d = ImageDraw.Draw(g)
    n = y1 - y0
    for i in range(n):
        t = i / n
        v = int(alpha * (1 - abs(t - 0.5) * 2) ** 0.6)
        d.line([(0, i), (img.width, i)], fill=colour + (v,))
    img.alpha_composite(g, (0, y0))


def decorate_background(base, lyric_band: tuple | None, cover_box: tuple | None = None) -> None:
    """정적 배경(RGBA)에 MAIDOL 로고와 'Made with AI' 표기만 얹는다(제자리).

    v3.405(대표 10-23 "자막 뒤 까만 배경·그림자·AI 생성 칩이 촌스럽다"): 위쪽 어두운 그라데이션·가사 뒤 띠·
    로고 그림자·검은 칩을 모두 없앴다. 표기는 작은 글씨(옅은 번짐 그림자만).
    lyric_band·cover_box 는 호환용 인자(무시). 'Made with AI'는 한 줄 자막 '아래' 위치 바로 밑 가운데.
    """
    from PIL import ImageDraw
    lockup(base, base.width - 60, TOP_ROW_Y, LOGO_SIZE)
    # v3.405(대표 "자막·SNS UI 와 겹치지 않게 가로 가운데" → "너무 붙어 있으니 조금 위로, 한 줄 자막 '아래'
    #   바로 밑"): 자막 아래 끝(1440) 밑 y=1470, 숏폼 하단 UI(y≥1536) 위.
    f = _font(_INTER_BOLD if os.path.exists(_INTER_BOLD) else _SC, AI_LABEL_SIZE)
    w = text_width(ImageDraw.Draw(base), AI_LABEL, f)
    _soft_text(base, ((base.width - w) / 2, AI_LABEL_TOP * base.height / H), AI_LABEL, f,
               fill=(255, 255, 255, 215), glow_alpha=140)


def render_label(out_path: str, title: str, artist: str) -> None:
    """위쪽 왼쪽 '♪ 제목 · 아티스트' 투명 PNG(전체 프레임 크기)."""
    from PIL import Image, ImageDraw
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    text = "♪ " + " · ".join([t for t in ((title or "").strip(), (artist or "").strip()) if t])
    logo_w = int(round(sum(d.textlength(c, font=_roboto_bold(LOGO_SIZE)) for c in "MAIDOL") + LOGO_SIZE / 24 * 5))
    max_w = W - 60 - logo_w - 60 - 40
    text, f = _fit(d, text, _SC, 40, max_w, 30)
    _soft_text(img, (60, TOP_ROW_Y + 12), text, f)
    img.save(out_path)


def render_title_card(out_path: str, title: str, artist: str) -> None:
    """시작 타이틀 투명 PNG — 가운데 띠 + 큰 제목(기울임) + 아티스트(연보라)."""
    from PIL import Image, ImageDraw
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))  # v3.405: 뒤 띠 없음
    d = ImageDraw.Draw(img)
    t, tf = _fit(d, (title or "").strip() or "MAIDOL", _SC, 120, W - 200, 64)
    _italic_text(img, W / 2, 820, t, tf, shadow=6)
    if (artist or "").strip():
        a, af = _fit(d, artist.strip(), _SC, 60, W - 240, 40)
        _italic_text(img, W / 2, 960, a, af, fill=LAVENDER, shadow=4)
    img.save(out_path)


def render_end_card(out_path: str, cover_path: str) -> None:
    """끝 장면 불투명 PNG — 흐린 커버 + 로고 + 나도 만들기 안내 + 'MAIDOL 검색' 알약 + 스토어 한 줄."""
    from PIL import Image, ImageDraw, ImageFilter, ImageOps
    try:
        cover = Image.open(cover_path).convert("RGB")
        base = ImageOps.fit(cover, (W, H), method=Image.LANCZOS, centering=(0.5, 0.5))
        base = base.filter(ImageFilter.GaussianBlur(18)).convert("RGBA")
    except Exception:  # noqa: BLE001
        base = Image.new("RGBA", (W, H), (20, 12, 40, 255))
    base.alpha_composite(Image.new("RGBA", (W, H), (14, 9, 32, 170)))
    d = ImageDraw.Draw(base)
    big = _font(_SC, 96)
    # v3.405(대표 "끝 장면 MAIDOL 로고는 '내 이야기로 노래 만들기' 바로 위, 가운데 정렬"): 로고·안내·알약을
    #   한 묶음으로 화면 세로 가운데 근처에.
    _ls = 88
    _lw = sum(d.textlength(c, font=_roboto_bold(_ls)) for c in "MAIDOL") + _ls / 24.0 * 5
    lockup(base, (W + _lw) / 2, 575, _ls)
    _italic_text(base, W / 2, 800, "내 이야기로", big, shadow=5)
    _italic_text(base, W / 2, 920, "노래 만들기", big, shadow=5)
    d.text((W / 2, 1060), "작사·작곡·커버까지 AI 디렉터와 대화로", font=_font(_FALLBACK, 38),
           fill=(220, 210, 240, 255), anchor="mm")
    # v3.405: 보라 알약('MAIDOL 검색하고 나도 만들기') + 스토어 한 줄. 화살표는 뺌(가리킬 눌리는 링크가 없음).
    cf = _font(_SC, 50)
    cw = d.textlength(END_CTA, font=cf)
    d.rounded_rectangle([W / 2 - cw / 2 - 64, 1160, W / 2 + cw / 2 + 64, 1270], 55, fill=PURPLE)
    d.text((W / 2, 1215), END_CTA, font=cf, fill=(255, 255, 255, 255), anchor="mm")
    d.text((W / 2, 1335), STORE_LINE, font=_font(_FALLBACK, 36), fill=(215, 205, 238, 255), anchor="mm")
    base.convert("RGB").save(out_path)


def outro_seconds(dur: float) -> float:
    """끝 장면 길이 — 10초 이상 영상은 3초, 짧은 구간은 30%(최소 1.5초)."""
    if dur >= OUTRO_MIN_VIDEO:
        return OUTRO_SECONDS
    return max(1.5, round(dur * 0.3, 2))


def output_duration(audio_duration: float, clip_len: float | None) -> tuple:
    """(영상 길이, 페이드 시작 초 또는 None). 구간 지정이면 구간 길이, 아니면 음원 길이(3분 상한)."""
    if clip_len:
        return float(clip_len), None
    if audio_duration and audio_duration > SNS_MAX_SECONDS:
        return SNS_MAX_SECONDS, SNS_MAX_SECONDS - FADE_SECONDS
    return float(audio_duration or 0), None


def overlay_chain(start_label: str, dur: float, cards: bool, idx_label: int, idx_title: int | None,
                  idx_end: int | None) -> str:
    """filter_complex 꼬리 — start_label 에 ♪ 줄·시작 타이틀(cards)·끝 장면(항상)을 시간 조건으로 덮어 [v] 로."""
    parts = []
    cur = start_label
    if cards and idx_title is not None:
        parts.append(f"{cur}[{idx_label}:v]overlay=0:0:enable='gte(t,{INTRO_SECONDS})'[l9]")
        parts.append(f"[l9][{idx_title}:v]overlay=0:0:enable='lt(t,{INTRO_SECONDS})'[t9]")
        cur = "[t9]"
    else:
        parts.append(f"{cur}[{idx_label}:v]overlay=0:0[l9]")
        cur = "[l9]"
    if idx_end is not None:
        parts.append(f"{cur}[{idx_end}:v]overlay=0:0:enable='gte(t,{max(0.0, dur - outro_seconds(dur)):.2f})'[v]")
        return ";".join(parts)
    parts.append(f"{cur}null[v]")
    return ";".join(parts)

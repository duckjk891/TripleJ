"""v3.227 (D) — 꾸미기 카탈로그 파생 분류: 세부 분류(sub_category)·색상 계열(color_family).

순수 함수 모듈 (I/O·DB 없음 — 단위 테스트 대상). `/api/business/ads/catalog` 가 응답을
만들 때마다 계산하며 DB 에는 쓰지 않는다(프로덕션 DB 쓰기 0 — 규칙 개선은 재배포로 반영).

- classify_sub_category(category, name, product_name=None) -> str
    상품명 키워드 규칙. **규칙 순서가 의미를 가진다**(첫 매칭 채택):
      * 티셔츠(티셔츠/t-shirt/tee)를 셔츠보다 먼저 — "티셔츠" 는 "셔츠" 를 부분 문자열로 포함
      * 맨투맨(스웨트셔츠/sweatshirt)을 셔츠보다 먼저
      * 원피스는 소재·형태 수식어(니트/셔츠/나시/후드 원피스)보다 먼저
    영문 토큰은 ASCII 단어 경계로만 매칭("top"≠"laptop", "cap"≠"escape", "hat"≠"that").
    매칭 실패 시 "기타" (모자는 PLAN 표기대로 "베레모/기타" 로 합류).
- clean_color(color) -> str
    파싱 잔재·무의미 값('기본'·'단일색상'·'색상미표기_NNNN'·'Women'·'Men'·'Long' 등)은 "".
- color_family(color, name=None, product_name=None) -> Optional[str]
    13계열(COLOR_FAMILIES) 중 하나, 판정 불가면 None('색상 정보 없음').
    color 가 비었거나 잔재면 상품명에서 추출한다.
"""

from __future__ import annotations

import re
from typing import Iterable, List, Optional, Sequence, Tuple

# ── 세부 분류 ───────────────────────────────────────────────────────────────

OTHER = "기타"
HAT_OTHER = "베레모/기타"

# 카테고리별 노출 순서(앱 대분류 칩 순서 — 응답 메타로도 내려감).
SUB_CATEGORIES = {
    "상의": ["아우터", "가디건", "후드", "맨투맨", "니트", "원피스", "나시", "티셔츠", "셔츠/블라우스", OTHER],
    "하의": ["스커트", "반바지", "데님", "슬랙스", "트레이닝/조거", "카고/와이드", "팬츠", OTHER],
    "신발": ["스니커즈", "부츠", "로퍼/구두", "샌들/슬리퍼", OTHER],
    "모자": ["볼캡", "버킷햇", "비니", HAT_OTHER],
    "가방": ["백팩", "크로스백", "토트백", "숄더백", "미니/파우치", OTHER],
}


def _rx(ko: Sequence[str] = (), en: Sequence[str] = (), raw: Sequence[str] = ()) -> "re.Pattern[str]":
    """한글 토큰은 부분 문자열, 영문 토큰은 ASCII 단어 경계(+복수형 s/es 허용)로 매칭."""
    alts: List[str] = []
    if ko:
        alts.append("(?:" + "|".join(ko) + ")")
    if en:
        alts.append("(?<![a-z])(?:" + "|".join(en) + ")(?:e?s)?(?![a-z])")
    alts.extend(raw)
    return re.compile("|".join(alts), re.IGNORECASE)


# (label, pattern) — 위에서부터 첫 매칭 채택.
_RULES = {
    "상의": [
        ("원피스", _rx(ko=["원피스", "드레스"], en=["dress", "one-?piece"])),
        ("아우터", _rx(
            ko=["자켓", "재킷", "점퍼", "블루종", "코트", "패딩", "파카", "바람막이", "윈드브레이커",
                "아노락", "야상", "베스트", "조끼", "트러커", "블레이저", "무스탕", "플리스", "집업",
                "사파리", "바시티", "봄버", "레더 ?자켓", "숏패딩", "롱패딩", "아우터"],
            en=["jacket", "jumper", "blouson", "coat", "padding", "parka", "windbreaker", "anorak",
                "vest", "gilet", "trucker", "blazer", "fleece", "zip-?up", "zip up", "bomber",
                "varsity", "outer", "puffer"],
        )),
        ("가디건", _rx(ko=["가디건"], en=["cardigan"])),
        ("후드", _rx(ko=["후드", "후디"], en=["hood", "hooded", "hoodie", "hoody"])),
        ("맨투맨", _rx(ko=["맨투맨", "스웨트 ?셔츠", "크루넥", "스웻 ?셔츠"],
                      en=["sweat ?shirt", "sweatshirt", "crew ?neck", "crewneck", "mtm"])),
        ("니트", _rx(ko=["니트", "스웨터", "풀오버", "폴라", "터틀넥", "케이블", "골지 ?니트"],
                    en=["knit", "knitted", "sweater", "pullover", "turtle ?neck", "turtleneck", "cable", "fisherman", "cashmere"])),
        ("나시", _rx(ko=["나시", "슬리브리스", "탱크", "뷔스티에", "캐미솔", "홀터", "민소매"],
                    en=["sleeveless", "tank", "bustier", "cami", "camisole", "halter"])),
        # 티셔츠(강한 토큰) — 셔츠보다 반드시 먼저.
        ("티셔츠", _rx(ko=["티셔츠", "티 셔츠"], en=["t-?shirt", "t shirt", "tee", "tshirt"])),
        ("셔츠/블라우스", _rx(ko=["셔츠", "블라우스", "남방"], en=["shirt", "blouse", "overshirt"])),
        # 티셔츠(약한 토큰) — "반팔 셔츠" 는 위에서 셔츠로 먼저 확정된다.
        ("티셔츠", _rx(
            ko=["반팔", "긴팔", "롱슬리브", "반소매", "긴소매", "탑", "폴로", "카라", "헨리넥", "저지", "져지",
                "슬리브", "크롭", "[가-힣]티(?![가-힣])", "(?<![가-힣])티(?![가-힣])"],
            en=["long ?sleeve", "short ?sleeve", "top", "polo", "pk", "henley", "crop", "ss", "ls", "s/s", "l/s", "jersey"],
        )),
    ],
    "하의": [
        ("스커트", _rx(ko=["스커트", "치마", "(?<![a-zA-Z가-힣])SK(?![a-zA-Z])", "[가-힣]SK(?![a-zA-Z])"], en=["skirt", "skort"])),
        ("반바지", _rx(ko=["반바지", "쇼츠", "숏팬츠", "숏 팬츠", "하프 ?팬츠", "버뮤다", "5부", "3부"],
                      en=["shorts", "short", "half ?pants", "bermuda"])),
        ("데님", _rx(ko=["데님", "청바지", "진청", "연청", "중청", "흑청", "진스", "(?<![가-힣])진(?![가-힣])"],
                    en=["denim", "jeans?", "jean"])),
        ("슬랙스", _rx(ko=["슬랙스", "트라우저", "트라우져", "수트 ?팬츠", "정장 ?바지"], en=["slacks", "trousers?", "suit ?pants"])),
        ("트레이닝/조거", _rx(ko=["트레이닝", "트랙", "조거", "스웨트 ?팬츠", "레깅스", "져지", "저지", "스웻 ?팬츠"],
                           en=["training", "track", "jogger", "sweat ?pants", "sweatpants", "leggings?", "jersey"])),
        ("카고/와이드", _rx(ko=["카고", "와이드", "파라슈트", "벌룬", "부츠컷", "플레어"],
                         en=["cargo", "wide", "parachute", "balloon", "boot ?cut", "flare", "baggy"])),
        ("팬츠", _rx(ko=["팬츠", "바지", "치노", "코튼", "스트레이트", "슬림핏", "밴딩", "[가-힣]PT(?![a-zA-Z])", "(?<![a-zA-Z가-힣])PT(?![a-zA-Z])"],
                    en=["pants", "pant", "chino", "cotton", "straight", "trouser", "capri"])),
    ],
    "신발": [
        ("부츠", _rx(ko=["부츠", "워커", "첼시", "앵클 ?부츠"], en=["boots?", "walker", "chelsea"])),
        # 스니커즈(강한 토큰) — "메리제인 스니커즈" 가 로퍼로 가지 않게 로퍼보다 먼저.
        ("스니커즈", _rx(ko=["스니커", "운동화"], en=["sneakers?"])),
        ("샌들/슬리퍼", _rx(ko=["샌들", "슬리퍼", "슬라이드", "쪼리", "플립", "뮬", "클로그", "크록스", "아쿠아 ?슈즈",
                             "하바이아나스", "보스턴"],
                        en=["sandals?", "slippers?", "slides?", "flip-?flops?", "flip ?flops?", "mules?", "clogs?",
                            "crocs"])),
        ("로퍼/구두", _rx(ko=["로퍼", "구두", "더비", "옥스포드", "메리제인", "플랫(?!폼)", "펌프스", "힐", "모카신",
                           "보트슈즈", "슬링백", "블로퍼", "정장화", "발레", "왈라비", "1461"],
                       en=["loafers?", "derby", "oxfords?", "mary ?janes?", "flats?", "pumps?", "heels?",
                           "moccasins?", "boat ?shoes?", "sling ?back", "ballet", "wallabee"])),
        # 스니커즈(약한 토큰·대표 모델명 — 상품명에 신발 종류가 안 붙는 경우).
        ("스니커즈", _rx(ko=["러닝", "트레이너", "캔버스", "하이탑", "로우탑", "코트화", "슬립온", "스케이트", "런닝",
                          "조깅", "에어 ?포스", "에어 ?맥스", "에어 ?조던", "덩크", "코르테즈", "삼바", "가젤",
                          "슈퍼스타", "스탠 ?스미스", "척 ?70", "척 ?테일러", "올스타", "클럽 ?C", "SL ?72", "스피드캣",
                          "페가수스", "젤-", "GT-", "수페르가", "뉴발란스", "하이커", "트레킹"],
                      en=["running", "runner", "trainers?", "canvas", "high ?top", "low ?top", "slip-?on", "skate",
                          "court", "hiker", "trekking", "samba", "gazelle", "dunk"])),
    ],
    "모자": [
        ("버킷햇", _rx(ko=["버킷", "벙거지"], en=["bucket"])),
        ("비니", _rx(ko=["비니", "니트 ?모자", "워치 ?캡", "와치 ?캡"], en=["beanie", "watch ?cap"])),
        ("볼캡", _rx(ko=["볼캡", "캡", "야구 ?모자", "스냅백", "트러커"], en=["cap", "ball ?cap", "snapback", "trucker"])),
        (HAT_OTHER, _rx(
            ko=["베레", "페도라", "헌팅", "바라클라바", "귀도리", "이어", "햇", "썬캡", "바이저", "모자"],
            en=["beret", "fedora", "newsboy", "balaclava", "hat", "visor"],
        )),
    ],
    "가방": [
        ("백팩", _rx(ko=["백팩", "배낭", "럭색", "데이팩", "짐색", "스트링 ?백"], en=["backpack", "rucksack", "daypack", "day ?pack", "gym ?sack", "string ?bag"])),
        ("미니/파우치", _rx(ko=["파우치", "클러치", "미니백", "미니 ?백", "지갑", "키링", "카드 ?지갑", "폰 ?백", "동전", "카드"],
                        en=["pouch", "clutch", "mini ?bag", "wallet", "key ?ring", "card ?holder", "card ?bag", "card", "phone ?bag"])),
        ("크로스백", _rx(ko=["크로스", "메신저", "슬링", "힙색", "웨이스트", "벨트백", "카메라백", "사코슈"],
                      en=["cross", "crossbody", "messenger", "sling", "hip ?sack", "waist", "belt ?bag", "sacoche"])),
        ("토트백", _rx(ko=["토트", "쇼퍼", "에코백", "캔버스백", "캔버스 ?백", "장바구니", "볼링"],
                    en=["tote", "shopper", "eco ?bag", "canvas ?bag", "bowling"])),
        ("숄더백", _rx(ko=["숄더", "호보", "바게트", "언더암", "보스턴", "더플", "버킷백"],
                    en=["shoulder", "hobo", "baguette", "underarm", "boston", "duffle", "bucket ?bag"])),
    ],
}


def _norm_text(s: Optional[str]) -> str:
    return (s or "").strip()


def classify_sub_category(category: Optional[str], name: Optional[str], product_name: Optional[str] = None) -> str:
    """상품명 규칙으로 세부 분류를 반환. 알 수 없는 category 면 "기타".

    product_name(가공된 상품명) 을 우선 보고, 실패하면 name(원본 표기) 을 본다.
    """
    rules = _RULES.get(_norm_text(category))
    fallback = HAT_OTHER if _norm_text(category) == "모자" else OTHER
    if not rules:
        return OTHER
    seen = set()
    for text in (_norm_text(product_name), _norm_text(name)):
        if not text or text in seen:
            continue
        seen.add(text)
        for label, rx in rules:
            if rx.search(text):
                return label
    return fallback


# ── 색상 ────────────────────────────────────────────────────────────────────

COLOR_FAMILIES = [
    "블랙", "화이트", "아이보리/크림", "그레이", "네이비", "블루", "베이지/브라운",
    "그린", "레드/버건디", "핑크", "퍼플", "옐로/오렌지", "멀티",
]
MULTI = "멀티"

# color 필드의 파싱 잔재·무의미 값 → "" (표시 숨김).
_COLOR_RESIDUE_RE = re.compile(
    r"^(?:기본|단일\s*색상|단일|색상\s*없음|없음|none|n/?a|-|free|one\s*size|onesize|women|men|woman|man|"
    r"unisex|long|short|regular|small|medium|large|xs|s|m|l|xl|xxl|os|default|색상미표기_?\d*)$",
    re.IGNORECASE,
)

# 계열별 토큰 — (ko 부분문자열, en 단어경계). weak=True 는 다른 강한 토큰이 없을 때만 채택.
_COLOR_TOKENS: List[Tuple[str, List[str], List[str], bool]] = [
    ("블랙", ["블랙", "검정", "검은", "먹색"], ["black", "ink", "caviar", "jet", "onyx", "noir"], False),
    ("화이트", ["화이트", "흰색", "하얀", "백색", "오프화이트", "오프 화이트", "화이트멜란지", "화이트 멜란지"],
     ["white", "off ?white", "salt", "snow"], False),
    ("아이보리/크림", ["아이보리", "크림(?!치즈)", "에크루", "오트밀", "내추럴", "내츄럴", "바닐라", "밀크", "소다"],
     ["ivory", "cream", "ecru", "oatmeal", "natural", "vanilla", "milk", "bone", "eggshell"], False),
    ("그레이", ["그레이", "회색", "차콜", "챠콜", "실버", "애쉬", "그라파이트", "그레이쉬", "그레이지", "멜란지그레이"],
     ["gr[ae]y", "charcoal", "silver", "ash", "ashgr[ae]y", "graphite", "pewter", "dove", "greige", "heather",
      "darkgr[ae]y", "lightgr[ae]y", "drakgr[ae]y", "slate", "smoke"], False),
    ("그레이", ["멜란지"], ["melange"], True),
    ("네이비", ["네이비", "곤색", "남색"], ["navy", "darknavy", "lightnavy", "midnight"], False),
    ("블루", ["블루(?!종)", "스카이", "인디고", "진청", "연청", "중청", "코발트", "하늘색", "파랑", "라이트블루", "스카이블루"],
     ["blue", "sky", "skyblue", "lightblue", "indigo", "cobalt", "royal", "ocean", "pacific", "aqua", "turquoise",
      "cyan", "smurf"], False),
    ("블루", ["데님", "청(?![가-힣])"], ["denim", "raw"], True),
    ("베이지/브라운", ["베이지", "브라운", "카멜", "탄(?![가-힣])", "토프", "모카(?!신)", "초코", "초콜릿", "에스프레소",
                    "커피", "샌드", "마론", "카라멜", "캐러멜", "코코아", "갈색", "밤색", "스톤", "피칸", "월넛", "라떼"],
     ["beige", "brown", "camel", "tan", "taupe", "etope", "mocha", "choco", "chocolate", "espresso", "coffee",
      "sand", "khaki ?brown", "mahogany", "pecan", "caramel", "cocoa", "stone", "walnut", "latte", "tortoise",
      "cognac", "chestnut", "toffee", "biscuit", "lightbeige", "darkbeige"], False),
    ("그린", ["그린", "올리브", "카키", "민트", "세이지", "바질", "청록", "초록", "녹색", "라임", "포레스트"],
     ["green", "olive", "khaki", "mint", "sage", "basil", "teal", "lime", "forest", "pine", "emerald",
      "bluegreen", "army", "camo"], False),
    ("레드/버건디", ["레드", "버건디", "와인", "빨강", "빨간", "체리", "자주", "마룬"],
     ["red", "burgundy", "wine", "cherry", "maroon", "crimson", "scarlet", "brick", "oxblood", "bordeaux"], False),
    ("핑크", ["핑크", "로즈", "피치", "코랄", "딸기", "살몬", "연분홍", "분홍"],
     ["pink", "rose", "peach", "coral", "strawberry", "salmon", "blush", "fuchsia", "magenta"], False),
    ("퍼플", ["퍼플", "바이올렛", "라벤더", "라일락", "보라", "퍼플리쉬"],
     ["purple", "violet", "lavender", "lilac", "plum", "mauve"], False),
    ("옐로/오렌지", ["옐로", "옐로우", "노랑", "레몬", "버터", "오렌지", "머스타드", "골드", "주황", "귤"],
     ["yellow", "lemon", "butter", "orange", "mustard", "gold", "amber", "tangerine", "apricot"], False),
    (MULTI, ["멀티", "배색", "레오파드", "호피", "카모플라쥬"], ["multi", "multicolou?r", "leopard", "rainbow"], False),
]


def _compile_color_tokens():
    out = []
    for fam, ko, en, weak in _COLOR_TOKENS:
        parts = []
        if ko:
            parts.append("(?:" + "|".join(ko) + ")")
        if en:
            parts.append("(?<![a-z])(?:" + "|".join(en) + ")(?![a-z])")
        out.append((fam, re.compile("|".join(parts), re.IGNORECASE), weak))
    return out


_COLOR_RX = _compile_color_tokens()
_MULTI_SEP_RE = re.compile(r"\+|&|(?<![a-z])and(?![a-z])|,|/", re.IGNORECASE)


def clean_color(color: Optional[str]) -> str:
    """표시용 color: 잔재·무의미 값은 빈 문자열, 그 외는 trim 한 원문."""
    c = _norm_text(color)
    if not c:
        return ""
    if _COLOR_RESIDUE_RE.match(c):
        return ""
    return c


def _families_in(text: str) -> Tuple[List[Tuple[int, str]], List[Tuple[int, str]]]:
    """(강한 매칭 [(end_pos, fam)], 약한 매칭 [(end_pos, fam)]) — 겹치는 구간은 긴 매칭 우선."""
    hits = []  # (start, end, fam, weak)
    for fam, rx, weak in _COLOR_RX:
        for m in rx.finditer(text):
            if m.end() > m.start():
                hits.append((m.start(), m.end(), fam, weak))
    # 겹침 제거: 길이 내림차순으로 채택, 이미 채택된 구간과 겹치면 버림.
    hits.sort(key=lambda h: (-(h[1] - h[0]), h[0]))
    taken: List[Tuple[int, int, str, bool]] = []
    for h in hits:
        if any(not (h[1] <= t[0] or h[0] >= t[1]) for t in taken):
            continue
        taken.append(h)
    strong = sorted(((t[1], t[2]) for t in taken if not t[3]))
    weak = sorted(((t[1], t[2]) for t in taken if t[3]))
    return strong, weak


def _family_from_text(text: str, allow_multi_by_count: bool = True) -> Optional[str]:
    if not text:
        return None
    strong, weak = _families_in(text)
    fams_strong = [f for _, f in strong]
    if MULTI in fams_strong:
        return MULTI
    distinct = []
    for f in fams_strong:
        if f not in distinct:
            distinct.append(f)
    if allow_multi_by_count:
        if len(distinct) >= 3:
            return MULTI
        if len(distinct) >= 2 and _MULTI_SEP_RE.search(text):
            return MULTI
    if fams_strong:
        # 머리명사 규칙: 색 이름의 마지막 색 토큰이 기본 계열("Sky Blue"→블루, "카키브라운"→브라운).
        return strong[-1][1]
    if weak:
        return weak[-1][1]
    return None


def color_family(color: Optional[str], name: Optional[str] = None, product_name: Optional[str] = None) -> Optional[str]:
    """13계열 색상 계열. color 가 비었거나 잔재면 상품명에서 추출(단일 계열일 때만)."""
    c = clean_color(color)
    if c:
        fam = _family_from_text(c)
        if fam:
            return fam
    # 상품명 추출 — 여러 색이 이름에 섞이면(예: "블랙/화이트 2color") 판정하지 않는다.
    for text in (_norm_text(product_name), _norm_text(name)):
        if not text:
            continue
        # 괄호 안 옵션 색(예: "(O-WHITE)")도 포함해 본다.
        strong, weak = _families_in(text)
        fams = []
        for _, f in strong:
            if f not in fams:
                fams.append(f)
        if len(fams) == 1:
            return fams[0]
        if len(fams) > 1:
            return None
        if weak and len({f for _, f in weak}) == 1:
            return weak[-1][1]
    return None


def classify_item(doc: dict) -> Tuple[str, str, Optional[str]]:
    """(sub_category, display_color, color_family) — catalog 직렬화 헬퍼."""
    name = doc.get("name")
    pname = doc.get("product_name")
    return (
        classify_sub_category(doc.get("category"), name, pname),
        clean_color(doc.get("color")),
        color_family(doc.get("color"), name, pname),
    )


def summarize(docs: Iterable[dict]) -> dict:
    """진단용 집계(테스트·스테이징 스크립트에서 사용)."""
    from collections import Counter, defaultdict

    tot = Counter()
    cov = Counter()
    dist = defaultdict(Counter)
    colored = 0
    n = 0
    fam_dist = Counter()
    for d in docs:
        n += 1
        cat = d.get("category")
        sub, _c, fam = classify_item(d)
        tot[cat] += 1
        dist[cat][sub] += 1
        if sub not in (OTHER, HAT_OTHER) or (cat == "모자" and sub == HAT_OTHER and
                                            _RULES["모자"][-1][1].search((d.get("product_name") or "") + " " + (d.get("name") or ""))):
            cov[cat] += 1
        if fam:
            colored += 1
        fam_dist[fam or "(없음)"] += 1
    return {
        "n": n,
        "by_category": {c: {"total": tot[c], "classified": cov[c], "dist": dict(dist[c])} for c in tot},
        "classified_total": sum(cov.values()),
        "colored": colored,
        "color_dist": dict(fam_dist),
    }

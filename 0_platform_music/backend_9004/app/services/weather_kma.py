"""v3.410 [StoryWeather] 기상청 단기예보 조회서비스(공공데이터포털 15084084) — '날씨 붙이기'.

대표 결정(10-23): 위치 권한 없이 도시 선택 → 서버가 기상청 5km 격자(nx, ny)로 바꿔 지금 날씨 한 줄("비 · 12°").
- 이용 조건: 무료 · 공공누리 제1유형(출처표시 '기상청', 상업 이용 가능) · 개발계정 하루 10,000건.
- 초단기실황(getUltraSrtNcst: 기온 T1H·강수형태 PTY) + 초단기예보(getUltraSrtFcst: 하늘상태 SKY).
- 캐시: Redis weather:kma:{nx}:{ny}:{YYYYMMDDHH}(KST) 1시간 — 도시 20곳 × 24 = 하루 최대 약 960건(실사용은 훨씬 적음).
- 키 없음·기상청 오류·시간 초과 → WeatherUnavailable(앱은 '직접 고르기'로 바꿈). Never blocks 다른 기능.
"""

import asyncio
import json
import logging
import math
import os
from datetime import datetime, timedelta, timezone
from typing import Optional

import httpx

logger = logging.getLogger(__name__)

KST = timezone(timedelta(hours=9))
KMA_BASE = "https://apis.data.go.kr/1360000/VilageFcstInfoService_2.0"
TIMEOUT_SEC = 6.0
CACHE_TTL_SEC = 3600

# 도시 목록(시·도청 소재지 + 주요 도시). 격자는 기상청 LCC 공식으로 위경도 → (nx, ny).
CITIES = [
    ("seoul", "서울", 37.5665, 126.9780),
    ("incheon", "인천", 37.4563, 126.7052),
    ("suwon", "수원", 37.2636, 127.0286),
    ("chuncheon", "춘천", 37.8813, 127.7298),
    ("gangneung", "강릉", 37.7519, 128.8761),
    ("cheongju", "청주", 36.6424, 127.4890),
    ("cheonan", "천안", 36.8151, 127.1139),
    ("daejeon", "대전", 36.3504, 127.3845),
    ("sejong", "세종", 36.4800, 127.2890),
    ("jeonju", "전주", 35.8242, 127.1480),
    ("gwangju", "광주", 35.1595, 126.8526),
    ("mokpo", "목포", 34.8118, 126.3922),
    ("daegu", "대구", 35.8714, 128.6014),
    ("andong", "안동", 36.5684, 128.7294),
    ("pohang", "포항", 36.0190, 129.3435),
    ("ulsan", "울산", 35.5384, 129.3114),
    ("busan", "부산", 35.1796, 129.0756),
    ("changwon", "창원", 35.2280, 128.6811),
    ("jeju", "제주", 33.4996, 126.5312),
    ("seogwipo", "서귀포", 33.2541, 126.5600),
]

# 직접 고르기(앱 선택지와 같은 키) — 기상청 실패·해외·지난 날짜 낙서용.
MANUAL_WEATHER = {
    "clear": "맑음",
    "cloudy": "구름 많음",
    "overcast": "흐림",
    "rain": "비",
    "snow": "눈",
    "wind": "바람 부는 날",
    "hot": "무더운 날",
    "cold": "추운 날",
}

_PTY = {"1": "비", "2": "비와 눈", "3": "눈", "4": "소나기", "5": "빗방울", "6": "빗방울·눈날림", "7": "눈날림"}
_SKY = {"1": "맑음", "3": "구름 많음", "4": "흐림"}


class WeatherUnavailable(Exception):
    pass


def latlon_to_grid(lat: float, lon: float) -> tuple:
    """기상청 동네예보 격자 변환(LCC DFS). 서울시청 (37.5665, 126.978) → (60, 127)."""
    RE, GRID = 6371.00877, 5.0
    SLAT1, SLAT2, OLON, OLAT, XO, YO = 30.0, 60.0, 126.0, 38.0, 43, 136
    d = math.pi / 180.0
    re = RE / GRID
    slat1, slat2, olon, olat = SLAT1 * d, SLAT2 * d, OLON * d, OLAT * d
    sn = math.tan(math.pi * 0.25 + slat2 * 0.5) / math.tan(math.pi * 0.25 + slat1 * 0.5)
    sn = math.log(math.cos(slat1) / math.cos(slat2)) / math.log(sn)
    sf = math.tan(math.pi * 0.25 + slat1 * 0.5)
    sf = math.pow(sf, sn) * math.cos(slat1) / sn
    ro = math.tan(math.pi * 0.25 + olat * 0.5)
    ro = re * sf / math.pow(ro, sn)
    ra = math.tan(math.pi * 0.25 + lat * d * 0.5)
    ra = re * sf / math.pow(ra, sn)
    theta = lon * d - olon
    if theta > math.pi:
        theta -= 2.0 * math.pi
    if theta < -math.pi:
        theta += 2.0 * math.pi
    theta *= sn
    return int(math.floor(ra * math.sin(theta) + XO + 0.5)), int(math.floor(ro - ra * math.cos(theta) + YO + 0.5))


_CITY_INDEX = {cid: (name, *latlon_to_grid(lat, lon)) for cid, name, lat, lon in CITIES}


def city_list() -> list:
    return [{"id": cid, "name": _CITY_INDEX[cid][0]} for cid, *_ in CITIES]


def city_info(city_id: str) -> Optional[tuple]:
    """(name, nx, ny) 또는 None."""
    return _CITY_INDEX.get((city_id or "").strip().lower())


def manual_label(key: str) -> Optional[str]:
    return MANUAL_WEATHER.get((key or "").strip().lower())


def service_key() -> str:
    return (os.getenv("KMA_SERVICE_KEY") or "").strip()


def _base_times(now_kst: datetime) -> tuple:
    """(실황 base_date, base_time, 예보 base_date, base_time). 실황은 매시 정각 자료가 약 40분 뒤,
    초단기예보는 매시 30분 자료가 약 45분 뒤 나오므로 여유를 두고 한 단계 이전 시각을 쓴다."""
    n = now_kst - timedelta(minutes=45)
    ncst = n.replace(minute=0, second=0, microsecond=0)
    f = now_kst - timedelta(minutes=50)
    fcst = f.replace(minute=30 if f.minute >= 30 else 0, second=0, microsecond=0)
    if fcst.minute == 0:
        fcst = (fcst - timedelta(hours=1)).replace(minute=30)
    return ncst.strftime("%Y%m%d"), ncst.strftime("%H%M"), fcst.strftime("%Y%m%d"), fcst.strftime("%H%M")


async def _call(client: httpx.AsyncClient, op: str, key: str, base_date: str, base_time: str, nx: int, ny: int) -> list:
    r = await client.get(f"{KMA_BASE}/{op}", params={
        "serviceKey": key, "pageNo": 1, "numOfRows": 100, "dataType": "JSON",
        "base_date": base_date, "base_time": base_time, "nx": nx, "ny": ny,
    })
    r.raise_for_status()
    data = r.json()
    header = ((data.get("response") or {}).get("header") or {})
    if header.get("resultCode") != "00":
        raise WeatherUnavailable(f"kma {op} resultCode={header.get('resultCode')}")
    return (((data["response"].get("body") or {}).get("items") or {}).get("item")) or []


def _label(sky: Optional[str], precip: Optional[str], temp: Optional[float]) -> str:
    head = precip or sky or "날씨"
    return f"{head} · {round(temp)}°" if temp is not None else head


async def current_weather(city_id: str, redis=None) -> dict:
    """{city, name, sky, precip, temp_c, label, observed_at, source}. 실패 시 WeatherUnavailable."""
    info = city_info(city_id)
    if not info:
        raise ValueError("unknown city")
    name, nx, ny = info
    key = service_key()
    if not key:
        logger.info("[StoryWeather] unavailable city=%s reason=no_key", city_id)
        raise WeatherUnavailable("no key")
    now = datetime.now(KST)
    cache_key = f"weather:kma:{nx}:{ny}:{now.strftime('%Y%m%d%H')}"
    if redis is not None:
        try:
            hit = await redis.get(cache_key)
            if hit:
                out = json.loads(hit)
                out["city"], out["name"] = city_id, name
                logger.info("[StoryWeather] cache hit city=%s grid=%d,%d", city_id, nx, ny)
                return out
        except Exception as e:  # noqa: BLE001 — 캐시 실패는 조회로 진행
            logger.warning("[StoryWeather] cache read failed %s", type(e).__name__)
    bd1, bt1, bd2, bt2 = _base_times(now)
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT_SEC) as client:
            ncst, fcst = await asyncio.gather(
                _call(client, "getUltraSrtNcst", key, bd1, bt1, nx, ny),
                _call(client, "getUltraSrtFcst", key, bd2, bt2, nx, ny),
            )
    except WeatherUnavailable:
        logger.warning("[StoryWeather] kma error city=%s", city_id)
        raise
    except Exception as e:  # noqa: BLE001
        logger.warning("[StoryWeather] kma failed city=%s err=%s", city_id, type(e).__name__)
        raise WeatherUnavailable(type(e).__name__)

    temp = None
    pty = None
    for it in ncst:
        if it.get("category") == "T1H":
            try:
                temp = float(it.get("obsrValue"))
            except (TypeError, ValueError):
                pass
        elif it.get("category") == "PTY":
            pty = str(it.get("obsrValue") or "0").strip()
    sky = None
    sky_items = sorted((it for it in fcst if it.get("category") == "SKY"),
                       key=lambda it: (it.get("fcstDate") or "", it.get("fcstTime") or ""))
    if sky_items:
        sky = _SKY.get(str(sky_items[0].get("fcstValue") or "").strip())
    precip = _PTY.get(pty) if pty and pty != "0" else None
    out = {
        "city": city_id, "name": name, "sky": sky, "precip": precip, "temp_c": temp,
        "label": _label(sky, precip, temp), "observed_at": f"{bd1} {bt1}", "source": "기상청",
    }
    logger.info("[StoryWeather] fetched city=%s grid=%d,%d label=%s", city_id, nx, ny, out["label"])
    if redis is not None:
        try:
            await redis.set(cache_key, json.dumps(out, ensure_ascii=False), ex=CACHE_TTL_SEC)
        except Exception as e:  # noqa: BLE001
            logger.warning("[StoryWeather] cache write failed %s", type(e).__name__)
    return out

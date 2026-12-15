// v3.475 [WebInstall] 휴대폰 웹(app.maidol.ai.kr)에 직접·유튜브 채널 프로필 링크로 들어온 분께 앱 설치 팝업(대표 12-15).
//  · 곡 링크(명함 QR·유튜브 곡 링크)는 PlayerScreen 의 설치 팝업이 따로 맡는다 — 여기는 '링크 목적지가 없는' 진입만.
//  · 차트가 3초 보인 뒤, 다른 자동 팝업·첫 방문 안내가 모두 끝나고 나서(ModalTurn 맨 뒤) 한 번.
//  · [웹으로 계속하기]·바깥 누름·[앱 설치하기] = 7일 동안 안 띄움. '무료로 한 곡 만들어보기'를 누르면 그날은 안 띄움.
//  · 웹은 앱이 이미 깔렸는지 알 수 없다(안드로이드는 깔려 있으면 버튼이 앱을 바로 연다).
import AsyncStorage from '@react-native-async-storage/async-storage';
import { Platform } from 'react-native';
import { navigationRef, whenPastSplash } from '../services/navigationRef';
import { useAuthStore } from '../stores/authStore';
import { showAlert } from './appAlert';
import { whenBootAuthSettled } from './bootAuth';
import { isChildNow } from './kidsMode';
import { waitModalTurn } from './modalTurn';
import { trackEvent } from './screenAnalytics';
import { openAppStoreFromWeb, webMobileOs } from './storeLinks';
import { parseYoutubeChannelFromSearch } from './trackLink';

/** false = 직접 접속 설치 팝업 끔 */
export const WEB_DIRECT_INSTALL_POPUP = true;
const QUIET_UNTIL_KEY = 'maidol_web_install_quiet_until_v1';
const DAY_MS = 24 * 60 * 60 * 1000;
export const QUIET_DAYS = 7;
const CHART_STAY_MS = 3000;

/** 목적지가 있는 진입(곡·크루·본인확인 복귀·메시지함·캐롤·추천코드·소셜 로그인 복귀) = 직접 접속이 아님(순수) */
const TARGET_PARAMS = ['track', 'club', 'identity', 'open', 'carol', 'ref'];
export function isDirectEntry(search: string, hash: string): boolean {
  if (/[#&](token|access_token|error)=/i.test(hash || '')) return false;
  try {
    const q = new URLSearchParams(search || '');
    return !TARGET_PARAMS.some((k) => q.has(k));
  } catch {
    return false;
  }
}

/** 그날(기기 시각) 자정 */
export function endOfDay(now: number): number {
  const d = new Date(now);
  d.setHours(24, 0, 0, 0);
  return d.getTime();
}

let quietUntil = 0; // 저장소가 막힌 브라우저에서도 이번 접속 동안은 지킨다

async function readQuietUntil(): Promise<number> {
  try {
    const v = Number(await AsyncStorage.getItem(QUIET_UNTIL_KEY));
    // 기기 시계가 뒤로 바뀌어도 영영 막히지 않게 최대 7일까지만 믿는다
    if (Number.isFinite(v) && v <= Date.now() + QUIET_DAYS * DAY_MS) quietUntil = Math.max(quietUntil, v);
  } catch { /* 이번 접속 값만 */ }
  return quietUntil;
}

/** 설치 팝업을 한동안 안 띄운다 — today: 오늘만, week: 7일 */
export function quietWebInstall(span: 'today' | 'week'): void {
  if (Platform.OS !== 'web') return;
  const now = Date.now();
  quietUntil = Math.max(quietUntil, span === 'week' ? now + QUIET_DAYS * DAY_MS : endOfDay(now));
  void readQuietUntil().then((until) => AsyncStorage.setItem(QUIET_UNTIL_KEY, String(until))).catch(() => {});
}

const onChart = () => navigationRef.isReady() && navigationRef.getCurrentRoute()?.name === 'Chart';
const sleep = (ms: number) => new Promise<void>((r) => { setTimeout(r, ms); });

/** 차트가 CHART_STAY_MS 동안 이어서 보일 때까지 */
async function whenChartSettled(): Promise<void> {
  let stayed = 0;
  while (stayed < CHART_STAY_MS) {
    await sleep(500);
    stayed = onChart() && document.visibilityState === 'visible' ? stayed + 500 : 0;
  }
}

let started = false;

/** 웹 앱 모듈 로드 시 1회 — 다른 링크 캡처가 주소를 지우기 전에 부른다 */
export function startWebInstallPopup(): void {
  if (started || !WEB_DIRECT_INSTALL_POPUP || !webMobileOs() || typeof window === 'undefined') return;
  started = true;
  const { search, hash } = window.location;
  if (!isDirectEntry(search, hash)) return;
  void run(parseYoutubeChannelFromSearch(search)).catch((err: any) => {
    console.warn('[WebInstall] 팝업 실패', { message: err?.message });
  });
}

async function run(youtube: boolean): Promise<void> {
  await whenBootAuthSettled();
  await whenPastSplash();
  for (;;) {
    if ((await readQuietUntil()) > Date.now()) return;
    await whenChartSettled();
    await waitModalTurn('web-install', -2).promise;
    if (isChildNow() || quietUntil > Date.now()) return;
    if (onChart()) break; // 차례를 기다리는 사이 다른 화면으로 갔으면 차트로 돌아왔을 때 다시
  }
  show(youtube);
}

function show(youtube: boolean): void {
  // 측정: card·youtube 표시가 없는 install_popup·share_cta_tap(store_*) = 직접 접속. 채널 프로필 링크는 youtube(관리자 '채널 프로필 링크' 줄)
  const base = () => ({ logged_in: !!useAuthStore.getState().user, ...(youtube ? { youtube: true } : {}) });
  console.info('[WebInstall] 설치 팝업', { youtube });
  trackEvent('install_popup', { ...base(), reason: 'auto' }, { flush: true });
  showAlert('MAIDOL 앱으로 더 편하게 즐겨요', '앱에서는 화면을 꺼도 음악이 이어지고, 내 노래가 완성되면 알림으로 알려드려요. 무료예요.', [
    { text: '웹으로 계속하기', style: 'cancel', onPress: () => quietWebInstall('week') },
    {
      text: '앱 설치하기',
      onPress: () => {
        quietWebInstall('week');
        trackEvent('share_cta_tap', { ...base(), dest: `store_${webMobileOs()}` }, { flush: true });
        openAppStoreFromWeb({ source: youtube ? 'youtube' : 'direct' });
      },
    },
  ]);
}

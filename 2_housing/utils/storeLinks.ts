// v3.418 [StoreLinks] 앱 스토어 주소 — 명함 QR 로 웹 재생 화면에 온 휴대폰 방문자를 앱 설치로 보낸다(대표 10-29).
import { Platform } from 'react-native';

export const PLAY_STORE_URL = 'https://play.google.com/store/apps/details?id=com.maidol.app';
export const APP_STORE_URL = 'https://apps.apple.com/kr/app/id6820885751';
/**
 * v3.424 명함 QR 휴대폰 방문자를 앱 설치(스토어)로 보낼지. false = 웹앱 안에서 그대로 이어서 만들기(PC 와 같은 흐름).
 * 대표 11-02: 안드로이드 1.3.3 업데이트가 아직 안 나가서 우선 웹앱으로. 앱 업데이트가 다 나가면 true 로 되돌린다.
 * v3.467 대표 12-10: 다시 켬 — 유튜브 링크와 같이 5초 들은 뒤 설치 팝업.
 */
export const CARD_QR_APP_INSTALL = true;
/** 안드로이드 크롬 — 앱이 있으면 앱 실행, 없으면 Play(browser_fallback_url) */
export const ANDROID_APP_INTENT_URL =
  `intent://#Intent;scheme=aidol;package=com.maidol.app;S.browser_fallback_url=${encodeURIComponent(PLAY_STORE_URL)};end`;

/** 웹에서 접속한 휴대폰 종류(순수 판정은 UA·터치 수). 네이티브·PC = null */
export function webMobileOs(): 'android' | 'ios' | null {
  if (Platform.OS !== 'web' || typeof navigator === 'undefined') return null;
  const ua = navigator.userAgent || '';
  if (/Android/i.test(ua)) return 'android';
  if (/iPhone|iPad|iPod/.test(ua) || (/Macintosh/.test(ua) && (navigator as any).maxTouchPoints > 1)) return 'ios';
  return null;
}

/**
 * v3.468 어디서 와서 설치했는지 Play 에 남기는 표시(UTM). Play Console > 획득 보고서에서 utm_source·utm_campaign 별 설치 수로 보임.
 *   utm_campaign = 곡 ID. 아이폰 App Store 는 공급자 토큰(pt) 없이는 캠페인 표시가 안 돼서 종전 주소 그대로.
 */
export type StoreCampaign = { source: 'youtube' | 'card' | 'direct'; trackId?: string };
export function playStoreUrlFor(c?: StoreCampaign): string {
  if (!c) return PLAY_STORE_URL;
  const medium = { youtube: 'video_link', card: 'qr', direct: 'web_popup' }[c.source]; // v3.475 direct = 웹앱 직접 접속 팝업
  const ref = `utm_source=${c.source}&utm_medium=${medium}`
    + (c.trackId ? `&utm_campaign=${encodeURIComponent(c.trackId)}` : '');
  return `${PLAY_STORE_URL}&referrer=${encodeURIComponent(ref)}`;
}
export function androidIntentUrlFor(c?: StoreCampaign): string {
  return `intent://#Intent;scheme=aidol;package=com.maidol.app;S.browser_fallback_url=${encodeURIComponent(playStoreUrlFor(c))};end`;
}

/** 웹 휴대폰이면 스토어(안드로이드는 앱 실행 우선)로 보내고 true. 그 외 false(호출측이 종전 동작) */
export function openAppStoreFromWeb(campaign?: StoreCampaign): boolean {
  const os = webMobileOs();
  if (!os || typeof window === 'undefined') return false;
  window.location.href = os === 'android' ? androidIntentUrlFor(campaign) : APP_STORE_URL;
  return true;
}

// [playback] 공용 재생 서비스 — v3.61
// MiniPlayer 안에 갇혀 있던 사운드 로드 로직을 승격: 피드 등 어느 화면에서든
// 플레이어 화면을 열지 않고 즉시 재생(큐 세팅 → 로드 → 미니플레이어 등장)할 수 있다.
// v3.197: 다음 곡 프리로드 + 전환/재생버튼 견고화 — BT/화면꺼짐(차량) 상태에서
//   곡 종료 시점의 "unload → 네트워크 재로드" 의존을 제거하고, 실패 시 죽은 참조를
//   정리해 재생버튼 1탭 복구가 가능하게 한다.
//   [BTDebug] 로그는 원격 계측용 — remoteLogger가 프로덕션에서 warn/error만 후킹하므로
//   반드시 console.warn 레벨 고정(민감정보 금지 — trackId·상태만).
// v3.205: 프리로드를 원격 스트림 → 로컬 파일 풀 다운로드로 교체(다운로드·수명 관리는
//   아래 "프리로드 로컬 파일화" 블록 참조). 실패 시 원격 스트림 폴백 경로는 불변.
import { NativeShimSound, stopAllNativeShims, syncNativeLockScreen } from './nativeAudioShim';
// v3.392 [NativePlayer]: 안드로이드 네이티브 큐 엔진(포그라운드 서비스·플레이어 1개·차/잠금화면 다음·이전) — 아이폰·웹 미사용
import {
  NATIVE_QUEUE_ENGINE,
  engineExternalCallback,
  engineGetState,
  engineLastState,
  enginePlayNow,
  engineServiceAlive,
  engineSetRepeatOne,
  engineSetResumeEnabled,
  engineSetUpcoming,
  engineShowsPlaying,
  engineSound,
  engineStop,
  engineToAvStatus,
  initNativeEngine,
  isBackwardKey,
  isEngineSound,
  keyTrack,
  trackIdOfKey,
} from './nativePlayer';
import { whenBootAuthSettled } from '../utils/bootAuth';
import { AppState, Platform } from 'react-native';
import { Audio } from 'expo-av';
// v3.205: 다음 곡 로컬 프리다운로드 — expo-file-system v19+는 신 API에서
// cacheDirectory/downloadAsync가 빠져 legacy를 사용(ArtistLoadingScreen.tsx:15 관행)
import * as FileSystem from 'expo-file-system/legacy';
import { usePlayerStore, radioNext, notePlayedForPrev } from '../stores/playerStore';
import { useArtistStore } from '../stores/artistStore';
import api, { streamProxyUrl } from './api';
import { trackCoverUri } from '../utils/coverUri';
// v3.229 [PlayRecord]: 재생 기록(70%·재생 세션당 1회) — 아래 store 구독 단일 지점에서 판정(대표 결정:
// 피드·미니플레이어만으로 재생해도 포함, 플레이어 화면 열림/닫힘 무관). 곡 끝은 endPlaySession으로 세션 종료.
import { notePlayProgress, endPlaySession } from './playRecord';
import {
  applyPlaybackAudioMode,
  setMediaSessionPlaybackState,
  setMediaSessionPositionState,
  updateMediaSession,
} from './audioMode';
// v3.217 ①(a): 웹 전용 단일 HTMLAudioElement 재사용 계층 — 네이티브는 import만 되고 미사용
import {
  createWebTrackSound,
  getWebStatusCbOwner,
  setWebEndedHandler,
  setWebErrorRecoveryProvider,
  webCancelErrorRetry,
  webResumeIfStalled,
  setWebStatusCb,
  webSwapSrcAndPlay,
  webCurrentSrc,
} from './webAudioElement';
import { prebufferTrack, releaseStalePlaying, takePrebuffered } from './webPrebuffer';

// v3.70: 로드 세대 토큰 — 로딩 도중 사용자가 플레이어를 닫거나 다른 곡으로 전환하면
// 늦게 완료된 createAsync 결과(유령 사운드)를 즉시 폐기한다.
let loadGen = 0;
/** v3.402: 플레이어 화면 자체 로드도 같은 세대를 쓴다 — 더 새 로드(미니 '다음' 등)가 시작되면 늦게 끝난 로드는 폐기 */
export function beginPlaybackLoad(): number {
  return ++loadGen;
}
export function isCurrentPlaybackLoad(gen: number): boolean {
  return gen === loadGen;
}

// ─────────────────────────────────────────────────────────────────────────────
// v3.216b F10: 웹 미디어 세션 단일 지점 — 안드로이드 크롬 상단 미디어 알림 위젯.
// 원인 실측: metadata는 PlayerScreen 경로에서만 설정됐고 playbackState는 앱 어디서도
// 설정하지 않아 'none' 고정 → 위젯 미노출. 여기(공용 재생 서비스)로 이관해
// 차트 바로재생·큐 전환·미니플레이어 등 전 재생 경로에서 메타/핸들러/상태가 선다.
// 참고(스펙 4): v3.205 blob/로컬 프리다운로드는 네이티브 한정(maybePreloadNext가 웹 조기
// return) — 웹 재생 소스는 항상 원격 URL(stream-proxy/presigned)이라 blob: 원인 아님.
// ─────────────────────────────────────────────────────────────────────────────

/** 곡 로드/전환 시 호출 — 메타데이터 + play/pause/next/prev 핸들러 등록(웹 외 no-op) */
export function syncMediaSessionForTrack(track: any): void {
  if (Platform.OS !== 'web') return;
  updateMediaSession(
    {
      title: track?.title || 'MAIDOL',
      artist: track?.artist_name || track?.uploader_nickname,
      // v3.360: 잠금화면 아트워크는 640px 서버 썸네일 — 원본(6~8MB PNG)을 곡 경계마다 받아 다음 곡 로드와 대역폭을 다투던 것 제거
      artworkUrl: trackCoverUri(track, 640),
    },
    {
      play: () => {
        usePlayerStore.getState().sound?.playAsync().catch(() => {});
      },
      pause: () => {
        usePlayerStore.getState().sound?.pauseAsync().catch(() => {});
      },
      next: () => {
        // v3.275: 잠금화면·이어폰 '다음'도 Inst 건너뛰기 — 건너뛸 곡 없으면 관련곡
        const s = usePlayerStore.getState();
        const idx = s.getNextManualIndex();
        if (idx >= 0 && s.queue[idx]) {
          // v3.286 [BGWeb]: 웹은 동기 src 교체(백그라운드에서도 재생 유지), 실패 시 종전 경로
          if (Platform.OS === 'web' && webSyncAdvance(idx, 'remote-next')) return;
          s.playTrackAtIndex(idx);
          loadAndPlayTrack(s.queue[idx]);
        } else {
          void autoContinueWithRelated();
        }
      },
      prev: () => {
        const s = usePlayerStore.getState();
        const idx = s.getPrevIndex();
        if (idx >= 0 && s.queue[idx]) {
          s.playTrackAtIndex(idx);
          loadAndPlayTrack(s.queue[idx]);
        }
      },
    }
  );
}

/**
 * v3.229 N4: 아티스트 개명 직후 호출 — 앱에 저장된 재생 큐·계정 보관함·현재 곡의 가수명을 새 이름으로
 * 일괄 치환하고, 현재 곡이 대상이면 미디어세션(잠금화면·블루투스 메타)도 즉시 갱신한다.
 * (웹 mediaSession 구독은 곡 id 변경에만 반응하므로 같은 곡의 이름 변경은 여기서 직접 sync)
 * best-effort — 실패해도 개명 흐름을 막지 않는다. 반환: 치환된 항목 수.
 */
export function applyArtistRenameToPlayback(characterId: string, name: string): number {
  try {
    const store = usePlayerStore.getState();
    const before = store.track;
    const n = store.renameArtistInQueue(characterId, name);
    const after = usePlayerStore.getState().track;
    if (after && after !== before) {
      syncMediaSessionForTrack(after);
      console.info('[ArtistRename] media session 갱신(현재 곡)', { trackId: after.id });
    }
    return n;
  } catch (err: any) {
    console.warn('[ArtistRename] 재생 큐 반영 실패(무시)', { message: err?.message });
    return 0;
  }
}

// playbackState/positionState — 재생 경로가 여럿(playback.ts·PlayerScreen 자체 로더)이라
// store 구독 단일 지점에서 동기화한다(양쪽 모두 isPlaying/position/duration을 store에 쓴다).
// positionState는 과도 호출 금지: 상태 변화·duration 변경·시크(예상 위치와 3s+ 점프)·5s 주기만.
// ─────────────────────────────────────────────────────────────────────────────
// v3.275 [BGWeb-Net E]: 큐 끝 관련곡 선적재 — "2곡 듣다 끊김" 대책.
// 종전: 마지막 곡이 끝난 **뒤** 관련곡을 네트워크로 받아 재생 → 백그라운드에서 그 fetch 가
// Network Error 면 그대로 정지(10-02 실측). 이제 "자동으로 넘어갈 다음 곡이 없는 곡"이 **시작될 때**
// 관련곡 1곡을 미리 큐 뒤에 붙여 둔다 → 곡 종료 시 ended 동기 스왑이 네트워크 fetch 없이 잇는다.
// (v3.217 URL 프리페치는 v3.272 부터 결과를 쓰지 않아 제거 — 스왑마다 나가던 헛 요청 1건 절감)
// ─────────────────────────────────────────────────────────────────────────────
// v3.286 [RelatedVariety] (조사 10-06): 큐 전체를 exclude 로 보내 카탈로그(112곡)를 다 덮어 추천이 빈손 →
// 자동재생 종료·저장 큐 같은 순서 반복(exclude≥95 의 83% 빈 응답). 최근 30곡 + 현재 위치 ±5곡만 제외하고,
// 최근 재생 순(앞=최근)으로 보낸다 — 서버는 후보 소진 시 앞쪽 15곡만 유지하고 완화(v3.286 서버).
// v3.359 [RelatedVariety3] (대표 지적 10-12 "같은 곡이 계속 반복"): 기억을 카탈로그(공개 149곡)의 절반 수준인
// 70곡으로 — 고갈은 서버 완화 단계가 막는다. 서버는 hub 곡 감쇠·탐색·같은 제작자 3연속 차단을 함께 적용.
export function buildRelatedExclude(): string[] {
  const s = usePlayerStore.getState();
  const recent = (((s as any).recentlyPlayedIds as string[]) || []).slice(0, 70);
  const ci = Math.max(0, s.currentIndex);
  const win = s.queue.slice(Math.max(0, ci - 5), ci + 6).map((t: any) => t?.id).filter(Boolean).map(String);
  return Array.from(new Set([...recent, ...win]));
}

// v3.286 [BGWeb]: 웹 동기 전환 공용 — ended 와 잠금화면/이어폰 '다음'이 같은 경로(동기 src 교체 + play()).
// 종전 잠금화면 '다음'은 loadAndPlayTrack(await 후 재생)이라 백그라운드에서 재생이 거부·지연될 수 있었다.
function webSyncAdvance(idx: number, reason: 'ended' | 'remote-next'): boolean {
  const s = usePlayerStore.getState();
  const next = idx >= 0 ? s.queue[idx] : null;
  if (!next?.id) return false;
  const nid = String(next.id);
  // v3.272 [BGWeb-Android]: 자동 스왑은 **항상 결정적 proxy** — presigned 간헐 code 4 노출면 제거.
  // v3.360 [Prebuffer]: 미리 받아 둔 곡이면 blob 주소 — 곡 경계에서 네트워크가 필요 없다(화면 꺼짐 끊김 대책)
  const pre = takePrebuffered(nid);
  const same = nid === String(s.track?.id ?? '') ? webCurrentSrc() : ''; // 한 곡 반복 — 지금 src 재사용(blob 포함)
  const url = pre || same || streamProxyUrl(next); // v3.345 미발매곡만 ?token=
  if (!webSwapSrcAndPlay(url)) return false;
  s.playTrackAtIndex(idx); // track 갱신 → 구독이 mediaSession 메타 동기화
  // v3.225: 자동 진행 표식 — 404 등 MediaError 시 skipUnplayableOnAutoAdvance 가 건너뜀
  markAutoAdvance(next);
  s.setPosition(0);
  s.setIsPlaying(true);
  if (reason === 'ended') {
    try { useArtistStore.getState().addExp(1, 'play'); } catch {} // 재생 완료 EXP(PlayerScreen 경로 동등)
  }
  // 미니 경로(makeStatusCallback) 콜백은 이전 곡 클로저 — 새 곡 기준으로 재설치(PlayerScreen 콜백은 유지)
  if (getWebStatusCbOwner() === 'playback') setWebStatusCb(makeStatusCallback(next), 'playback');
  console.warn('[WebAudio] 동기 src 교체 이어재생', { trackId: nid, idx, reason, pre: !!pre });
  preQueueRelatedIfLast(); // v3.275: 이 곡이 마지막이면 관련곡 선적재
  return true;
}

// v3.360 [Prebuffer]: 자동으로 넘어갈 다음 곡(웹) 미리 받기 — 한 곡 반복은 같은 src 라 불필요
function prebufferNextWeb(): void {
  if (Platform.OS !== 'web') return;
  const s = usePlayerStore.getState();
  if (!s.track?.id || s.repeat === 'one') return;
  const idx = s.getNextAutoIndex();
  const next = idx >= 0 ? s.queue[idx] : null;
  if (next?.id && String(next.id) !== String(s.track.id)) prebufferTrack(next);
}

let preQueueFor: string | null = null;
let preQueueTimer: any = null;
function preQueueRelatedIfLast(attempt = 0): void {
  // v3.392 [NativePlayer]: 안드로이드 엔진도 같은 선적재 — 곡 시작 때 추천곡을 붙여 두면 네이티브가 곡 끝에서 바로 잇는다
  if (Platform.OS !== 'web' && !NATIVE_QUEUE_ENGINE) return;
  const s = usePlayerStore.getState();
  const cur = s.track;
  if (!cur?.id || s.repeat === 'one') return;
  if (s.repeat === 'all' && radioNext(s as any) === null) return; // v3.360 [TapRadio] 누른 곡 흐름이면 전체 반복이어도 추천
  if (s.getNextAutoIndex() >= 0) return; // 다음 곡 있음
  const cid = String(cur.id);
  if (preQueueFor === cid && attempt === 0) return; // 이 곡에 대해 진행 중/완료
  preQueueFor = cid;
  clearTimeout(preQueueTimer);
  const excludeIds = buildRelatedExclude(); // v3.286
  (async () => {
    try {
      const res = await api.get(`/tracks/${cid}/related`, {
        params: { limit: 1, ...(excludeIds.length > 0 ? { exclude: excludeIds.join(',') } : {}) },
      });
      const t = (res.data?.tracks || [])[0];
      const st = usePlayerStore.getState();
      if (!t?.id || String(st.track?.id) !== cid) {
        // v3.360: 종전엔 무로그 — 빈 응답이면 곡 끝난 뒤 조회(경계 네트워크)로 밀리므로 원인 추적용 기록
        if (!t?.id) console.warn('[BGWeb] 관련곡 선적재 빈 응답', { for: cid, source: res.data?.source ?? null });
        return; // 관련곡 없음 / 그 사이 곡 전환
      }
      // v3.286: 이미 큐 앞쪽에 있던 곡이면 현재 곡 뒤로 옮긴다(옛 순서로 되감기 방지)
      const added = st.placeNextAfterCurrent({
        ...t, id: t.id, title: t.title,
        artist_name: t.artist_name || t.uploader_nickname || 'AI',
        cover_image: t.cover_image || t.cover_image_url,
        __reco: true, // v3.338 [Reco]: 추천곡 표식 — 재생목록(내 곡)에 쌓이지 않고 듣고 지나가면 빠진다
      }) >= 0;
      console.warn('[BGWeb] 관련곡 선적재', { for: cid, next: t.id, added, source: res.data?.source });
      if (added) prebufferNextWeb(); // v3.360 [Prebuffer]: 추천곡도 곡이 끝나기 전에 미리 받는다
    } catch (err: any) {
      // 실패 — 곡이 끝나기 전에 백오프 재시도(5·15·30s, 최대 3회). 그래도 실패면 종전 경로(곡 종료 후 조회)
      console.warn('[BGWeb] 관련곡 선적재 실패', { for: cid, attempt, status: err?.response?.status ?? null, message: err?.message });
      if (attempt < 3) {
        preQueueTimer = setTimeout(() => {
          if (String(usePlayerStore.getState().track?.id) === cid) preQueueRelatedIfLast(attempt + 1);
        }, [5000, 15000, 30000][attempt]);
      }
    }
  })();
}

// ─────────────────────────────────────────────────────────────────────────────
// v3.229 [PlayRecord]: 재생 기록 단일 지점 — 전역 store 구독.
// 모든 재생 경로(엔진 콜백 makeStatusCallback·웹 ended 스왑·프리로드 스왑·PlayerScreen 자체 콜백·
// 웹 HTMLAudio/네이티브 expo-av 공통)는 재생 위치를 store.position/duration에 쓴다. 이 구독이 그 값을
// playRecord 트래커로 넘기므로 플레이어 화면이 열려 있든 닫혀 있든(미니·피드 바로 재생 포함) 같은
// 트래커로 들어가고, 콜백이 몇 개든 기록은 재생 세션당 1회다(PlayerScreen은 기록 호출을 하지 않는다).
// 곡 귀속: 엔진 콜백이 쓰는 동안은 그 콜백에 묶인 곡 id(정확), 그 외(PlayerScreen 콜백)는 store.track.
// ─────────────────────────────────────────────────────────────────────────────
// v3.271 [RelatedVariety]: 최근 재생 이력 기록 — 현재 곡 변경 전역 구독(웹·네이티브 공용)
let rpLastTrackId: string | null = null;
usePlayerStore.subscribe((s: any) => {
  const tid = s.track?.id != null ? String(s.track.id) : null;
  if (tid && tid !== rpLastTrackId) {
    rpLastTrackId = tid;
    s.noteRecentlyPlayed?.(tid);
    // v3.392 [NativePlayer]: 네이티브도 '이전 = 실제로 들은 순서'(v3.360) — 종전엔 웹 구독에서만 기록돼 앱의 이전이 목록 순서였다
    if (Platform.OS !== 'web') notePlayedForPrev(s.track);
  }
});

let prEngineTrackId: string | null = null;
let prLastKey = '';
usePlayerStore.subscribe((s: any) => {
  const tid = prEngineTrackId ?? (s.track?.id != null ? String(s.track.id) : null);
  if (!tid) return;
  const pos = s.position || 0;
  const dur = s.duration || 0;
  const key = `${tid}|${pos}|${dur}`;
  if (key === prLastKey) return; // 위치·길이 변화 없음(재생상태·큐 편집 등) — 무시
  prLastKey = key;
  const src = `${Platform.OS === 'web' ? 'web' : 'native'}:${prEngineTrackId ? 'engine' : 'player-cb'}:${s.isPlayerScreenOpen ? 'player-open' : 'player-closed'}`;
  notePlayProgress(tid, pos, dur, src);
});

if (Platform.OS !== 'web' && !NATIVE_QUEUE_ENGINE) {
  // v1.3.1 [BGAudio]: 잠금화면 Now Playing sync (v3.392: 네이티브 엔진은 곡 정보를 항목에 실어 보내므로 불필요) — 웹 mediaSession 구독과 동형(단일 지점)
  let nsTrackId: string | null = null;
  usePlayerStore.subscribe((s: any) => {
    const t = s.track;
    const tid = t?.id != null ? String(t.id) : null;
    if (tid && tid !== nsTrackId) {
      nsTrackId = tid;
      syncNativeLockScreen(t);
    }
  });
}

if (Platform.OS === 'web') {
  // v3.272 [BGWeb-Android]: 미디어 에러 동기 복구 URL 공급자 — 현재 곡의 결정적 proxy
  setWebErrorRecoveryProvider(() => {
    const t = usePlayerStore.getState().track;
    return t?.id ? streamProxyUrl(t) : null; // v3.345
  });

  // v3.275 [BGWeb-Net] 계측: 네트워크·페이지 수명주기 — iOS 폐기/동결(패턴 B)·단절 구간 판별용(warn=원격 수집)
  if (typeof window !== 'undefined') {
    const life = (ev: string) => {
      const st = usePlayerStore.getState();
      if (!st.track) return; // 재생 맥락 없으면 기록하지 않음(노이즈 방지)
      console.warn('[BGWeb] lifecycle', { ev, vis: typeof document !== 'undefined' ? document.visibilityState : null, playing: !!st.isPlaying, trackId: st.track?.id ?? null });
    };
    window.addEventListener('offline', () => life('offline'));
    window.addEventListener('online', () => life('online'));
    if (typeof document !== 'undefined') {
      document.addEventListener('freeze', () => life('freeze'));
      document.addEventListener('resume', () => life('resume'));
    }
  }

  // v3.271 [BGWeb]: 탭 복귀 시 멈춘 재생 복구 — 얼림 중 놓친 곡 종료(다음 곡 체인)·일시정지 재개
  if (typeof document !== 'undefined') {
    document.addEventListener('visibilitychange', () => {
      if (document.visibilityState !== 'visible') return;
      const st = usePlayerStore.getState();
      if (!st.track) return;
      const r = webResumeIfStalled(!!st.isPlaying);
      if (r !== 'noop') console.warn('[playback] [BGWeb] visibility 복구', { result: r });
    });
  }

  // v3.217 ①(a): mediaSession 트랙 sync 일원화 — store.track 변경 구독 단일 지점.
  // PlayerScreen 전환 경로 5곳(자동 다음곡·프리로드 스왑·관련곡·수동 스킵·routeTrack 교체)의
  // 개별 호출 누락으로 잠금화면 메타가 이전 곡에 잔존하던 결함(F1)을 구독으로 일괄 해소한다.
  let msTrackId: string | null = null;
  usePlayerStore.subscribe((s: any) => {
    const t = s.track;
    const tid = t?.id != null ? String(t.id) : null;
    if (tid && tid !== msTrackId) {
      msTrackId = tid;
      notePlayedForPrev(t); // v3.360 [PrevHistory] 실제로 들은 순서
      syncMediaSessionForTrack(t);
      // v3.275: 어느 경로(PlayerScreen 자체 로더 포함)로 곡이 바뀌어도 "마지막 곡이면 관련곡 선적재"
      setTimeout(() => preQueueRelatedIfLast(), 1500);
      // v3.360 [Prebuffer]: 현재 곡이 자리 잡은 뒤(8초) 다음 곡 전체를 미리 받는다(재생 중 = 네트워크 허용 구간)
      setTimeout(() => prebufferNextWeb(), 8000);
      releaseStalePlaying();
    }
  });
  // v3.360 [Prebuffer]: 재생목록이 바뀌면(담기·순서 변경·추천 배치) 다음 곡이 달라질 수 있어 다시 판단
  let pbQueueRef: any = null;
  let pbTimer: any = null;
  usePlayerStore.subscribe((s: any) => {
    if (s.queue === pbQueueRef) return;
    pbQueueRef = s.queue;
    clearTimeout(pbTimer);
    pbTimer = setTimeout(() => prebufferNextWeb(), 3000);
  });

  // v3.217 ①(a): ended 연속재생 — 프리페치해 둔 URL로 동기 src 교체+play().
  // true 반환 = 처리됨(didJustFinish 미전파 — 기존 비동기 전환 경로와 이중 전진 방지).
  // 큐 소진(next 없음)만 false → didJustFinish 전파 → 기존 관련곡 이어듣기 경로.
  setWebEndedHandler(() => {
    const s = usePlayerStore.getState();
    const idx = s.getNextAutoIndex(); // v3.271 [InstSkip]
    return webSyncAdvance(idx, 'ended');
  });

  const msLast = { playing: null as boolean | null, duration: 0, position: 0, at: 0 };
  usePlayerStore.subscribe((s: any) => {
    const playing = !!s.isPlaying;
    const stateChanged = playing !== msLast.playing;
    if (stateChanged) {
      msLast.playing = playing;
      setMediaSessionPlaybackState(playing ? 'playing' : 'paused');
      if (__DEV__) console.info('[playback] mediaSession playbackState', { playing });
    }
    const dur = s.duration || 0;
    const pos = s.position || 0;
    const now = Date.now();
    const expected = msLast.position + (msLast.playing ? now - msLast.at : 0);
    const seeked = Math.abs(pos - expected) > 3000;
    if (dur > 0 && (stateChanged || dur !== msLast.duration || seeked || now - msLast.at >= 5000)) {
      msLast.duration = dur;
      msLast.position = pos;
      msLast.at = now;
      setMediaSessionPositionState(pos, dur);
    }
  });
}

/** 진행 중인 로드를 무효화(닫기·정지 시 호출) — 이후 완료되는 로드는 재생되지 않고 폐기됨 */
export function invalidatePlayback(): void {
  loadGen++;
  // v3.392 [NativePlayer]: 미니플레이어 닫기 = 재생 정지·목록 비움·알림 정리(store.sound 유무와 무관하게 — 증상 ③)
  if (NATIVE_QUEUE_ENGINE) void engineStop('invalidate');
  else if (Platform.OS !== 'web') stopAllNativeShims('invalidate'); // 아이폰: store 가 모르는 사운드까지 정리(증상 ③)
  discardPreloaded('invalidate'); // v3.197: 미니 닫기 등 — 핀된 프리로드도 함께 폐기
  releaseActiveLocalFile(); // v3.205: 재생 종료 — 소비된 프리로드 로컬 파일도 삭제
  clearAutoAdvance(); // v3.225: 닫기 — 진행 중 자동 건너뛰기 표식 폐기
  if (__DEV__) console.info('[playback] invalidate', { gen: loadGen });
}

// v3.91: 관련곡 자동 이어듣기 중복 조회 가드 (MAIDOL PlayerContext fetchingRelatedRef 관행)
let fetchingRelated = false;

// v3.192: duration 괴리 경고 1회 가드(트랙당) — Xing 헤더 없는 VBR MP3 진단용
let durationWarnedTrackId: string | null = null;

// ─────────────────────────────────────────────────────────────────────────────
// v3.197: 다음 곡 프리로드 공용 모듈
// 종료 20초 전(또는 85% 지점)에 다음 곡을 shouldPlay:false로 미리 로드해 두고,
// didJustFinish에서 사운드 스왑으로 즉시 이어재생(네트워크 폴백은 기존 경로 유지).
// shuffle은 getNextIndex() 호출마다 랜덤이므로 프리로드 시점에 인덱스를 핀(pinnedIdx)하고
// didJustFinish에서는 재호출하지 않는다. 수동 스킵·큐 편집·셔플/반복 토글·미니 닫기 시
// 폐기: loadGen 세대 + 핀 시점 스냅샷(fromIndex/shuffle/repeat/트랙 id 매치) 검증으로 처리.
// 웹은 PlayerScreen presigned 경로(진짜 seek) 유지를 위해 네이티브 한정.
// ─────────────────────────────────────────────────────────────────────────────
const PRELOAD_LEAD_MS = 20_000;
const PRELOAD_RATIO = 0.85;
// v3.202(A-lite, U-2 보강): 조기 트리거 실패 시 재시도 창 — 종료 60초 전부터.
// 백오프 가드가 시간 창 게이트 뒤에 있어, 창이 20초면 eager 실패 후 재시도가
// 종곡 20초 전까지 지연된다(그 시점엔 이미 Doze 가능성이 높음). 창을 합집합으로 넓혀
// 화면이 아직 살아 있을 확률이 높은 구간에서 재시도 기회를 확보한다.
const PRELOAD_EARLY_LEAD_MS = 60_000;
// v3.202(A-lite): 실패 백오프 — 곡당 최대 3회·10초 간격.
// 기존에는 실패 시 상태 콜백(~500ms)마다 무제한 재시도(초당 ~8회 폭주 — 원격 실측).
// Doze로 네트워크가 죽은 상태에서 재시도 폭주는 성공 가능성 없이 배터리/로그만 태운다.
const PRELOAD_RETRY_MAX = 3;
const PRELOAD_RETRY_INTERVAL_MS = 10_000;
/** 현재 곡 기준 프리로드 실패 이력 — forTrackId가 바뀌면 자연 무효(가드 미매치) */
let preloadFail: { forTrackId: string; count: number; lastAt: number } | null = null;

// ─────────────────────────────────────────────────────────────────────────────
// v3.205: 프리로드 로컬 파일화 — 원격 createAsync(shouldPlay:false)는 네이티브가
// 버퍼 창만 미리 받아 "ready"여도, 스왑 후 미버퍼 구간 재생 시 Doze 네트워크 차단으로
// 죽는다(잔존 실패의 유력 원인). 다음 곡을 파일로 풀 다운로드해 두면 스왑 후 재생에
// 네트워크가 전혀 불필요 — "화면 꺼진 뒤 첫 전환"을 구조적으로 해결한다.
// 다운로드는 화면이 살아 있는(Doze 전) eager/60s 창 시점에 수행된다.
// 한계(정직 기재): N+2곡 연쇄(두 번째 전환)는 스왑 직후 eager 재트리거가 그 시점에
// 이미 Doze면 다운로드가 막혀 여전히 실패할 수 있다(기기별 오디오 재생 중 Doze 완화
// 여부에 따라 연쇄 성립). 근본 해결은 차기 expo-audio/RNTP 이관(포그라운드 서비스).
// ─────────────────────────────────────────────────────────────────────────────
const PRELOAD_DIR = `${FileSystem.cacheDirectory ?? ''}preload/`;

// v3.205: 파일명에 단조 증가 시퀀스를 붙인다 — repeat:'one'(getNextIndex가 currentIndex 반환)
// 이나 큐 중복곡에서 "다음 곡 = 현재 곡"이 되면 trackId만으로 만든 경로가 재생 중인 파일과
// 같아져, downloadAsync가 활성 사운드가 물고 있는 파일을 덮어쓴다. 시퀀스로 경로를 분리한다.
let preloadFileSeq = 0;

/**
 * 스왑으로 소비되어 현재 재생 사운드가 물고 있는 로컬 파일.
 * trackId를 함께 들고 있어야 "현재 곡이 바뀌었는데 남아 있는 구 파일"을 회수할 수 있다
 * (PlayerScreen은 자체 로더로 재생해 loadAndPlayTrack의 해제 훅을 타지 않는다 — 무수정 제약).
 */
let activeLocalFile: { trackId: string; uri: string } | null = null;

/** preload 파일 삭제 — idempotent. active로 등록된 파일이면 등록도 함께 해제(누수/유령 참조 0) */
function deleteLocalFile(uri: string | null | undefined): void {
  if (!uri) return;
  if (activeLocalFile?.uri === uri) activeLocalFile = null;
  FileSystem.deleteAsync(uri, { idempotent: true }).catch(() => {});
}

/**
 * 스왑 확정 — 직전 곡의 로컬 파일을 삭제하고 이번 파일을 active로 등록.
 * 직전 파일은 이미 재생이 끝난(didJustFinish) 파일이며, POSIX상 열린 fd는 unlink 후에도
 * 유효하므로 oldSound.unloadAsync가 뒤따라도 안전하다.
 */
function adoptActiveLocalFile(trackId: string, uri: string): void {
  const prev = activeLocalFile;
  activeLocalFile = { trackId, uri };
  if (prev && prev.uri !== uri) {
    FileSystem.deleteAsync(prev.uri, { idempotent: true }).catch(() => {});
  }
}

/** 재생 종료/무효화 — 보유 중이던 active 파일 해제 + 삭제 */
function releaseActiveLocalFile(): void {
  const prev = activeLocalFile;
  activeLocalFile = null;
  if (prev) FileSystem.deleteAsync(prev.uri, { idempotent: true }).catch(() => {});
}

/**
 * 프로세스당 1회 — preload/ 디렉터리 고아 파일 purge(저장 공간 누수 0).
 * 프라미스를 보관해 프리로드가 purge 완료를 await 한다 — fire&forget이면 기동 직후
 * 시작된 다운로드의 디렉터리를 purge가 뒤늦게 지워버리는 경합이 생긴다.
 */
let preloadPurge: Promise<void> | null = null;
function purgePreloadDir(): Promise<void> {
  if (!preloadPurge) {
    preloadPurge =
      Platform.OS === 'web' || !FileSystem.cacheDirectory
        ? Promise.resolve()
        : FileSystem.deleteAsync(PRELOAD_DIR, { idempotent: true }).then(
            () => {},
            () => {},
          );
  }
  return preloadPurge;
}

interface NextPreload {
  /** 프리로드를 건 시점의 "현재 재생 곡" id — 곡당 1회 트리거 가드 */
  forTrackId: string;
  /** 프리로드된 다음 곡 id */
  trackId: string;
  sound: Audio.Sound;
  /** v3.205: 풀 다운로드된 로컬 파일(file://) — 스왑 후 재생에 네트워크 불필요 */
  fileUri: string;
  /** 핀된 다음 인덱스 — didJustFinish에서 getNextIndex() 재호출 금지(셔플 재추첨 방지) */
  pinnedIdx: number;
  /** 핀 시점 스냅샷 — 수동 스킵/큐 편집/셔플·반복 토글 감지용 */
  fromIndex: number;
  shuffle: boolean;
  repeat: string;
  gen: number;
}
let nextPreload: NextPreload | null = null;
let preloadInFlight = false;
// v3.205: 프리로드 전용 세대 토큰 — 진행 중 다운로드의 경합 방어.
// loadGen만으로는 부족하다: PlayerScreen은 자체 soundRef 로더로 재생하므로 스킵/새 로드
// 시에도 loadGen이 오르지 않고 discardPreloaded만 호출한다. 그 사이 완료된 스테일
// 다운로드가 새 대상 자리(nextPreload)를 덮어쓰지 못하게 별도 세대로 막는다.
let preloadGen = 0;

/** 핀된 프리로드 폐기(unload 포함) — invalidate·수동 스킵·새 로드 시 호출 */
export function discardPreloaded(reason?: string): void {
  // v3.205: 핀이 없어도 세대를 올린다 — 진행 중(다운로드 중) 프리로드의 취소 신호.
  preloadGen++;
  const p = nextPreload;
  if (!p) return;
  nextPreload = null;
  try { p.sound.unloadAsync().catch(() => {}); } catch {}
  deleteLocalFile(p.fileUri); // v3.205: 미소비 폐기 = 로컬 파일도 즉시 삭제(누수 0)
  if (__DEV__) console.info('[playback] preload 폐기', { reason, trackId: p.trackId });
}

/**
 * 종료 임박 시 다음 곡 프리로드 트리거 — 양쪽 상태 콜백(playback.ts·PlayerScreen)에서 호출.
 * durationMillis는 v3.192 effectiveDuration(보정값)을 넘길 것.
 * v3.202(A-lite): opts.eager=true — 현재 곡 로드 성공 직후 조기 트리거(시간 게이트 무시).
 * Doze 진입 전(화면 켜짐·네트워크 생존 구간)에 프리로드를 끝내 두는 것이 목적.
 * 기존 20s/85% 트리거는 유지(조기 트리거 실패 시 2차 기회) — 이중 트리거.
 */
export function maybePreloadNext(
  currentTrack: any,
  positionMillis: number,
  durationMillis: number,
  opts?: { eager?: boolean },
): void {
  if (Platform.OS === 'web') return; // 웹은 presigned 경로 유지 — 네이티브 한정
  if (NATIVE_QUEUE_ENGINE) return; // v3.392: 네이티브 엔진은 다음 곡을 목록에 미리 넣어 두고 ExoPlayer 가 미리 받는다
  if (!currentTrack?.id) return;
  // v3.205: 소비된 로컬 파일 회수 — 스토어의 현재 곡이 active 파일의 곡과 다르면 그 파일은
  // 이미 끝난 곡의 잔존물이다. PlayerScreen은 무수정 제약으로 해제 훅을 부를 수 없으므로,
  // 상태 콜백마다 도는 이 지점이 두 경로 공통의 회수 지점이 된다(스토어가 단일 진실).
  {
    const cur = usePlayerStore.getState().track?.id;
    if (activeLocalFile && cur && activeLocalFile.trackId !== String(cur)) {
      releaseActiveLocalFile();
    }
  }
  if (!opts?.eager) {
    if (!durationMillis || durationMillis <= 0) return;
    const remaining = durationMillis - positionMillis;
    const leadMs = Math.max(PRELOAD_LEAD_MS, PRELOAD_EARLY_LEAD_MS); // 창 합집합(20s ∪ 60s)
    if (remaining > leadMs && positionMillis / durationMillis < PRELOAD_RATIO) return;
  }
  if (preloadInFlight) return;
  if (nextPreload && nextPreload.forTrackId === String(currentTrack.id)) return; // 곡당 1회 가드
  // v3.202(A-lite): 실패 백오프 — 같은 곡에서 3회 실패했으면 중단, 10초 안 지났으면 대기
  const curId = String(currentTrack.id);
  if (preloadFail && preloadFail.forTrackId === curId) {
    if (preloadFail.count >= PRELOAD_RETRY_MAX) return;
    if (Date.now() - preloadFail.lastAt < PRELOAD_RETRY_INTERVAL_MS) return;
  }
  const s = usePlayerStore.getState();
  const pinnedIdx = s.getNextAutoIndex(); // v3.271 [InstSkip] — 지금 핀, didJustFinish에서 재호출 금지
  const next = pinnedIdx >= 0 ? s.queue[pinnedIdx] : null;
  if (!next?.id) return; // 큐 소진 — related 프리페치는 v3.197 보류(계획서 판정)
  discardPreloaded('re-pin'); // 이전 곡 기준의 잔존 프리로드 정리(+ 진행 중 다운로드 취소)
  preloadInFlight = true;
  const gen = loadGen;
  const pGen = preloadGen; // re-pin 직후의 세대 — 이 값이 바뀌면 이 다운로드는 스테일
  const pin = { fromIndex: s.currentIndex, shuffle: s.shuffle, repeat: s.repeat as string };
  (async () => {
    // 파일명은 trackId + 시퀀스 — 재생 중 파일(repeat:'one'·중복곡)과 절대 겹치지 않는다
    const safeId = String(next.id).replace(/[^A-Za-z0-9_-]/g, '');
    const fileUri = `${PRELOAD_DIR}${safeId}-${++preloadFileSeq}.mp3`;
    /** 세대 불일치 = 스킵/큐 변경/셔플 토글/닫힘으로 대상이 바뀜 */
    const stale = () => gen !== loadGen || pGen !== preloadGen;
    const t0 = Date.now();
    try {
      console.warn('[BTDebug] preload start', { trackId: next.id, pinnedIdx, eager: !!opts?.eager });
      // v3.205: 원격 createAsync(버퍼 창만 확보) → 풀 다운로드 후 로컬 file:// 로드로 교체.
      // 다운로드 성공(+로컬 로드 성공) 후에만 preloaded 등록 — "완결된 자산"만 인정한다.
      await purgePreloadDir(); // 기동 purge와의 경합 방지 — 완료 후에 디렉터리를 만든다
      await FileSystem.makeDirectoryAsync(PRELOAD_DIR, { intermediates: true }).catch(() => {});
      console.warn('[BTDebug] preload download start', { trackId: next.id });
      const dl = await FileSystem.downloadAsync(
        streamProxyUrl(next), // v3.345 미발매곡만 ?token=
        fileUri,
      );
      if (dl.status < 200 || dl.status >= 300) throw new Error(`HTTP ${dl.status}`);
      const info: any = await FileSystem.getInfoAsync(fileUri).catch(() => null);
      console.warn('[BTDebug] preload download done', { trackId: next.id, bytes: info?.size, ms: Date.now() - t0 });
      if (stale()) {
        // 다운로드 도중 닫힘/전환 — 파일 삭제 후 중단 (실패 아님 — 백오프 카운트 비대상)
        deleteLocalFile(fileUri);
        console.warn('[BTDebug] preload stale discard', { trackId: next.id });
        return;
      }
      // v1.3.1 [BGAudio]: 프리로드 사운드도 동일 엔진(expo-audio 심)으로 — 스왑 후 세션 일관
      const { sound: _shim } = await NativeShimSound.createAsync({ uri: fileUri }, { shouldPlay: false });
      const sound = _shim as unknown as Audio.Sound;
      if (stale()) {
        // 로컬 로드 도중 닫힘/전환 — 폐기 (실패 아님 — 백오프 카운트 비대상)
        try { await sound.unloadAsync(); } catch {}
        deleteLocalFile(fileUri);
        console.warn('[BTDebug] preload stale discard', { trackId: next.id });
        return;
      }
      nextPreload = { forTrackId: curId, trackId: String(next.id), sound, fileUri, pinnedIdx, gen, ...pin };
      preloadFail = null; // v3.202(A-lite): 성공 — 실패 이력 리셋
      console.warn('[BTDebug] preload ready', { trackId: next.id, pinnedIdx, local: true });
    } catch (err: any) {
      deleteLocalFile(fileUri); // v3.205: 부분 다운로드 잔존물 즉시 정리
      console.warn('[BTDebug] preload download fail', { trackId: next?.id, message: err?.message, ms: Date.now() - t0, retry: (preloadFail?.forTrackId === curId ? preloadFail.count : 0) + 1, max: PRELOAD_RETRY_MAX });
      if (stale()) return; // 대상이 이미 바뀜 — 실패로 치지 않는다(백오프 오염 방지)
      // v3.202(A-lite): 실패 기록 — 곡당 3회·10s 간격 백오프의 근거(폭주 제거).
      // 프리로드 실패 시 재생은 didJustFinish의 원격 스트림 폴백이 그대로 받는다.
      preloadFail = {
        forTrackId: curId,
        count: preloadFail?.forTrackId === curId ? preloadFail.count + 1 : 1,
        lastAt: Date.now(),
      };
    } finally {
      preloadInFlight = false;
    }
  })();
}

/**
 * didJustFinish에서 호출 — 핀이 여전히 유효하면(세대·인덱스·셔플/반복·트랙 id 매치)
 * 프리로드된 sound를 반환(호출자가 콜백 부착 + playAsync). 무효/부재면 null → 네트워크 폴백.
 */
export function consumePreloaded(): { index: number; track: any; sound: Audio.Sound; fileUri: string } | null {
  const p = nextPreload;
  if (!p) return null;
  nextPreload = null;
  const s = usePlayerStore.getState();
  const track = s.queue[p.pinnedIdx];
  const valid =
    p.gen === loadGen &&
    s.currentIndex === p.fromIndex &&
    s.shuffle === p.shuffle &&
    s.repeat === p.repeat &&
    !!track?.id && String(track.id) === p.trackId;
  if (!valid) {
    try { p.sound.unloadAsync().catch(() => {}); } catch {}
    deleteLocalFile(p.fileUri); // v3.205: 무효 폐기 = 로컬 파일도 삭제
    console.warn('[BTDebug] preload invalid discard', { trackId: p.trackId, pinnedIdx: p.pinnedIdx });
    return null;
  }
  // v3.205: 소비 시점에 active 등록(직전 곡 파일은 여기서 삭제) — 스왑 성공 지점이 아니라
  // 소비 지점에 두는 이유: PlayerScreen도 이 함수로 소비하지만 무수정 제약상 해제 훅을
  // 부를 수 없다. 여기서 등록해야 두 경로 모두 파일 수명이 추적된다(누수 0).
  adoptActiveLocalFile(p.trackId, p.fileUri);
  console.warn('[BTDebug] preload swap', { trackId: p.trackId, pinnedIdx: p.pinnedIdx, local: true });
  return { index: p.pinnedIdx, track, sound: p.sound, fileUri: p.fileUri };
}

/**
 * v3.91: 관련곡 자동 이어듣기 — 큐 마지막 곡이 끝나면(getNextIndex()<0, 수동 큐 우선)
 * GET /tracks/{id}/related?exclude=...&limit=1 로 1곡을 받아 큐 뒤에 붙이고 이어 재생.
 * (MAIDOL PlayerContext.jsx onEnded 관행 — 설정 토글 없이 기본 동작, YouTube Music 스타일)
 * 무한 반복 방지: 이미 큐에 있는 트랙 id 전부를 exclude로 전달(이어들은 곡도 큐에 누적되므로
 * 재생 이력 제외 세트 역할). related 응답: { tracks: [...], source: "vector"|"genre"|"popular"|"mixed" } — 무인증.
 */
// loadFn 주입: PlayerScreen처럼 자체 사운드/콜백을 관리하는 호출자는 자기 로더로 재생을 잇는다
// (미주입 시 기본 loadAndPlayTrack — 미니/인라인 재생 경로)
export async function autoContinueWithRelated(
  loadFn?: (track: any) => Promise<void>
): Promise<void> {
  const s = usePlayerStore.getState();
  const endedTrack = s.queue[s.currentIndex] || s.track;
  if (!endedTrack?.id || fetchingRelated) {
    s.setIsPlaying(false);
    return;
  }
  fetchingRelated = true;
  // v3.271 [RelatedVariety]: 큐 + 최근 재생 이력(40캡) 합산 — "방금 들은 곡 재추천" 차단
  // v3.286 [RelatedVariety]: 최근 30곡 + 현재 위치 ±5곡(큐 전체 제외 → 추천 고갈의 주원인이었음)
  const excludeIds = buildRelatedExclude();
  console.info('[playerStore] 관련곡 이어듣기 조회', { track_id: endedTrack.id, exclude_count: excludeIds.length });
  try {
    const res = await api.get(`/tracks/${endedTrack.id}/related`, {
      params: {
        limit: 1,
        ...(excludeIds.length > 0 ? { exclude: excludeIds.join(',') } : {}),
      },
    });
    const tracks = res.data?.tracks || [];
    if (tracks.length === 0) {
      console.warn('[playerStore] 관련곡 없음 — 재생 종료');
      usePlayerStore.getState().setIsPlaying(false);
      return;
    }
    const t = tracks[0];
    // 백엔드 _serialize_track이 artist_name/cover_image 별칭까지 실어주지만 원본 필드도 방어적으로 수용
    const nextTrack = {
      ...t,
      id: t.id,
      title: t.title,
      artist_name: t.artist_name || t.uploader_nickname || 'AI',
      cover_image: t.cover_image || t.cover_image_url,
      __reco: true, // v3.338 [Reco]: 추천곡 표식(재생목록 비누적)
    };
    // v3.286: 큐에 이미 있던 곡이면 현재 곡 바로 뒤로 옮겨 재생(종전: 앞쪽 옛 위치로 되감겨 같은 순서 반복)
    const idx = usePlayerStore.getState().placeNextAfterCurrent(nextTrack);
    if (idx < 0) {
      console.warn('[playerStore] 관련곡 배치 불가 — 이어듣기 중단', { id: nextTrack.id });
      usePlayerStore.getState().setIsPlaying(false);
      return;
    }
    console.info('[playerStore] 관련곡 이어재생', { id: nextTrack.id, queue_size: usePlayerStore.getState().queue.length, source: res.data?.source });
    usePlayerStore.getState().playTrackAtIndex(idx);
    // v3.225: 기본 로더도 자동 진행으로 표시(관련곡 로드 실패 시 건너뛰기 대상)
    await (loadFn ? loadFn(nextTrack) : loadAndPlayTrack(nextTrack, { auto: true }));
  } catch (err: any) {
    // v3.197: [BTDebug] 계측 — 백그라운드 related 왕복 실패(H1 취약 지점) 확진용
    console.warn('[BTDebug] related fail', { trackId: endedTrack.id, status: err?.response?.status, message: err?.message, appState: AppState.currentState });
    usePlayerStore.getState().setIsPlaying(false);
  } finally {
    fetchingRelated = false;
  }
}

// ─────────────────────────────────────────────────────────────────────────────
// v3.225: 자동 진행 중 재생 불가 곡 건너뛰기 — 곡 종료 후 다음 곡(자동 진행)이 삭제된 트랙이면
// 서버 404 → 로드 실패(네이티브 throw / 웹 MediaError) → 정지로 자동재생이 끊기던 결함.
// 자동 진행 로드에만 표식(autoAdvance)을 달고, 그 곡이 재생 진척(position>0) 전에 실패하면
// 곡 결함을 GET /tracks/{id}로 확인해 삭제 곡은 큐(=계정 보관함)에서 제거 후 다음 곡으로 잇는다.
//  · 사용자 직접 재생 실패 = 표식 없음 → 현행 유지(정지, 재생버튼 1탭 복구 관행)
//  · 서버 미도달(네트워크 단절·Doze) = 곡 결함 아님 → 큐 보존·현행 정지
//  · 연속 건너뛰기 상한 AUTO_SKIP_MAX — 도달 시 현행처럼 정지(무한 루프 방지)
// ─────────────────────────────────────────────────────────────────────────────
const AUTO_SKIP_MAX = 3;
let autoAdvance: { trackId: string } | null = null;
let autoSkipCount = 0;

/** 자동 진행 로드 표식 — 곡 종료 후 다음 곡/관련곡/건너뛰기 로드 직전에 호출 */
export function markAutoAdvance(track: any): void {
  autoAdvance = track?.id != null ? { trackId: String(track.id) } : null;
}

/** 사용자 직접 재생 — 표식·연속 건너뛰기 카운트 해제(직접 누른 곡 실패는 건너뛰지 않음) */
export function clearAutoAdvance(): void {
  autoAdvance = null;
  autoSkipCount = 0;
}

/** 상태 콜백(isLoaded)에서 호출 — 새 곡 재생이 실제로 진척되면 표식·카운트 해제 */
export function noteAutoAdvanceProgress(status: any): void {
  if (autoAdvance && (status?.positionMillis ?? 0) > 0) clearAutoAdvance();
}

/**
 * 로드/재생 실패 지점에서 호출(fire & forget). 자동 진행 중인 그 곡의 실패일 때만 건너뛰고 true.
 * loadFn은 호출자의 자동 진행 로더(스스로 markAutoAdvance 해야 함) — 큐 소진 시 관련곡 경로에도 주입.
 */
export async function skipUnplayableOnAutoAdvance(
  failedTrack: any,
  loadFn: (track: any) => Promise<void>,
  opts?: { retrying?: boolean },
): Promise<boolean> {
  const fid = failedTrack?.id != null ? String(failedTrack.id) : '';
  if (fid && autoAdvance?.trackId !== fid && opts?.retrying) {
    // v3.286 (조사: 삭제곡 404 를 직접 재생 시 10분간 18회 재시도) — 직접 재생도 곡 소멸 확정이면 재시도 중단
    try {
      await api.get(`/tracks/${fid}`);
    } catch (err: any) {
      const st = err?.response?.status;
      if (st === 400 || st === 403 || st === 404 || st === 410) {
        console.warn('[BTDebug] direct play — track gone, stop retry', { trackId: fid, status: st });
        webCancelErrorRetry('track-gone-direct');
        usePlayerStore.getState().setIsPlaying(false);
      }
    }
    return false;
  }
  if (!fid || autoAdvance?.trackId !== fid) return false; // 직접 재생 실패 — 현행 유지
  const marked = autoAdvance;
  autoAdvance = null; // 같은 실패의 중복 전파(에러 이벤트·catch)는 1회만 처리
  if (autoSkipCount >= AUTO_SKIP_MAX) {
    console.warn('[BTDebug] auto-skip limit → stop', { trackId: fid, count: autoSkipCount });
    autoSkipCount = 0;
    return false;
  }
  if (usePlayerStore.getState().repeat === 'one') return false; // 한 곡 반복 — 건너뛸 다음 곡 없음(현행 정지)
  let httpStatus: number | undefined;
  try {
    await api.get(`/tracks/${fid}`);
    httpStatus = 200;
  } catch (err: any) {
    httpStatus = err?.response?.status;
  }
  // v3.275 [BGWeb-Net]: 웹 재시도 중(retrying) 판정 — 곡이 사라진 게 확정(4xx)일 때만 건너뛴다.
  // 네트워크 미도달·5xx·200(곡 멀쩡)은 "순간 단절" — 아무것도 하지 않고 element 재시도 루프에 맡긴다
  // (종전: 미도달=정지, 200=멀쩡한 곡 건너뜀 — 10-03 실측 2건).
  const goneNow = httpStatus === 400 || httpStatus === 403 || httpStatus === 404 || httpStatus === 410;
  if (opts?.retrying && !goneNow) {
    console.warn('[BTDebug] auto-skip hold (retrying)', { trackId: fid, status: httpStatus ?? null, online: typeof navigator !== 'undefined' ? (navigator as any).onLine : null });
    autoAdvance = marked; // 표식 복원 — 재시도 소진 시 최종 에러가 다시 판정받도록
    return false;
  }
  if (opts?.retrying && goneNow) webCancelErrorRetry('track-gone');
  if (!httpStatus || httpStatus >= 500) {
    // 서버 미도달/장애 — 곡 결함 근거 없음: 큐 보존·현행 정지(재생버튼 1탭 복구)
    console.warn('[BTDebug] auto-skip abort (no track verdict)', { trackId: fid, status: httpStatus });
    autoSkipCount = 0;
    return false;
  }
  const s = usePlayerStore.getState();
  if (s.track?.id == null || String(s.track.id) !== fid) return false; // 확인 중 사용자가 전환/닫음
  autoSkipCount++;
  const gone = httpStatus === 400 || httpStatus === 403 || httpStatus === 404 || httpStatus === 410;
  const qi = s.queue.findIndex((t: any) => String(t?.id) === fid);
  if (gone && qi >= 0) {
    s.removeFromQueue(qi); // 보관함(saveOwnerQueue)까지 갱신 — 재시작 후 반복 실패 방지
    // removeFromQueue는 현재곡 제거 시 인덱스를 "다음 곡" 자리로 보정한다 — getNextIndex가
    // 그 곡을 건너뛰지 않게 직전 자리로 되돌림(순차=다음 곡, 끝이면 repeat/관련곡 규칙 그대로)
    if (qi === s.currentIndex) usePlayerStore.getState().setCurrentIndex(qi - 1);
  }
  const cur = usePlayerStore.getState();
  const nextIdx = cur.getNextAutoIndex(); // v3.271 [InstSkip]
  const next = nextIdx >= 0 ? cur.queue[nextIdx] : null;
  console.warn('[BTDebug] auto-skip unplayable', { trackId: fid, status: httpStatus, removed: gone && qi >= 0, nextId: next?.id ?? null, count: autoSkipCount });
  if (next?.id) {
    cur.playTrackAtIndex(nextIdx);
    await loadFn(next);
  } else {
    await autoContinueWithRelated(loadFn); // 큐 소진 — 기존 관련곡 이어듣기 경로
  }
  return true;
}

/** playback.ts 경로의 자동 진행 로더 */
function loadAndPlayTrackAuto(track: any): Promise<void> {
  return loadAndPlayTrack(track, { auto: true });
}

/**
 * v3.197: 상태 콜백 팩토리 — createAsync 인라인 콜백을 승격해 프리로드 스왑 사운드에도
 * 동일 콜백(v3.192 effectiveDuration 보정 포함)을 부착할 수 있게 한다.
 */
function makeStatusCallback(newTrack: any): (status: any) => void {
  return (status: any) => {
    if (status.isLoaded) {
      noteAutoAdvanceProgress(status); // v3.225: 새 곡 재생 진척 — 자동 건너뛰기 표식 해제
      const s = usePlayerStore.getState();
      // v3.229 [PlayRecord]: 이 콜백의 store 쓰기(위치·길이) 동안 곡 귀속을 콜백에 묶인 곡으로 고정
      // (setDuration 직후 해제 — 아래 didJustFinish의 곡 전환 쓰기는 store.track 귀속)
      prEngineTrackId = newTrack?.id != null ? String(newTrack.id) : null;
      // v3.463 [CarResume] 아이폰: 차 블루투스가 끊기면 expo-audio 가 멈추고(oldDeviceUnavailable), 다시 타면 차의 재생 신호
      // (잠금화면 원격 명령)로 같은 플레이어가 그 위치부터 이어 재생한다 — 앱이 뒤에 살아 있을 때. 실차 확인용 기록만 남긴다.
      if (Platform.OS === 'ios' && AppState.currentState !== 'active' && s.isPlaying !== !!status.isPlaying) {
        console.warn(status.isPlaying ? '[CarResume] ios resumed in background' : '[CarResume] ios paused in background', {
          trackId: newTrack?.id ?? null,
          positionMs: Math.round(status.positionMillis || 0),
        });
      }
      s.setIsPlaying(status.isPlaying);
      s.setPosition(status.positionMillis || 0);
      // v3.192: duration 방어 보정 — Xing 헤더 없는 VBR MP3는 엔진이 duration을 짧게 오판.
      // 실측 우선: 엔진값·현재 위치·API duration_sec 중 최대값(진행바 조기 고정 방지).
      const apiDurationMs = (newTrack?.duration_sec ?? 0) * 1000;
      const engineDurationMs = status.durationMillis || 0;
      const effectiveDuration = Math.max(engineDurationMs, status.positionMillis || 0, apiDurationMs);
      if (__DEV__ && effectiveDuration - engineDurationMs >= 5000 && newTrack?.id && durationWarnedTrackId !== newTrack.id) {
        durationWarnedTrackId = newTrack.id;
        console.warn('[playback] duration mismatch', {
          trackId: newTrack.id,
          apiSec: newTrack?.duration_sec ?? 0,
          engineMs: engineDurationMs,
          positionMs: status.positionMillis || 0,
        });
      }
      s.setDuration(effectiveDuration);
      prEngineTrackId = null;
      // v3.197: 종료 임박 — 다음 곡 프리로드(셔플 인덱스 핀 포함)
      maybePreloadNext(newTrack, status.positionMillis || 0, effectiveDuration);
      if (status.didJustFinish) {
        // v3.229 [PlayRecord]: 곡 끝 — 재생 세션 종료(다음 곡 전환 전, 이 콜백의 곡 기준)
        endPlaySession(newTrack?.id, 'playback');
        // v3.197: 프리로드 스왑 우선 — 종료 시점 네트워크 의존 제거. 미스면 기존 경로 폴백.
        const pre = consumePreloaded();
        if (pre) {
          console.warn('[BTDebug] didJustFinish', { src: 'playback', trackId: newTrack?.id, nextIdx: pre.index, appState: AppState.currentState, preloadHit: true });
          s.playTrackAtIndex(pre.index);
          playPreloadedSound(pre);
        } else {
          const nextIdx = s.getNextAutoIndex(); // v3.271 [InstSkip]
          console.warn('[BTDebug] didJustFinish', { src: 'playback', trackId: newTrack?.id, nextIdx, appState: AppState.currentState, preloadHit: false });
          if (nextIdx >= 0 && s.queue[nextIdx]) {
            s.playTrackAtIndex(nextIdx);
            loadAndPlayTrack(s.queue[nextIdx], { auto: true }); // v3.225: 자동 진행 표식
          } else {
            // v3.91: 큐 소진(반복 off) — 관련곡을 받아 자동 이어듣기(수동 큐 우선)
            autoContinueWithRelated();
          }
        }
      }
    } else if (status.error) {
      // v3.197: 미디어 에러 — 무음 방치 제거(UI를 일시정지로 정합화) + 원격 계측.
      // 자동 재재생은 하지 않음 — 견고화된 재생버튼 1탭이 복구 경로.
      console.warn('[BTDebug] sound error', { src: 'playback', trackId: newTrack?.id, error: String(status.error), retrying: !!status.retrying });
      // v3.275: 웹 재시도 중이면 정지 표시 금지(순간 단절 — element 가 스스로 복구). 최종 에러만 정지.
      if (!status.retrying) usePlayerStore.getState().setIsPlaying(false);
      // v3.225: 자동 진행 중 곡의 실패(웹 ended-swap/관련곡 404 등)만 건너뛰기 — 그 외는 위 정지 그대로
      void skipUnplayableOnAutoAdvance(usePlayerStore.getState().track || newTrack, loadAndPlayTrackAuto, { retrying: !!status.retrying });
    }
  };
}

/** v3.197: didJustFinish 프리로드 스왑 재생(네트워크 無). 실패 시 기존 네트워크 로드 폴백.
 *  v3.205: 로컬 파일 스왑 — 소비된 파일은 해당 곡 재생 종료(다음 스왑/새 로드) 시 삭제. */
async function playPreloadedSound(pre: { index: number; track: any; sound: Audio.Sound; fileUri: string }): Promise<void> {
  const gen = ++loadGen; // 스왑도 하나의 "로드" — 유령 재생 방지 세대 갱신
  const store = usePlayerStore.getState();
  const oldSound = store.sound;
  try {
    await applyPlaybackAudioMode(); // 인터럽션 후 포커스 재획득 대비(계획서 (a) 부분 적용)
    pre.sound.setOnPlaybackStatusUpdate(makeStatusCallback(pre.track)); // v3.192 duration 보정 경로 동일
    await pre.sound.playAsync();
    if (gen !== loadGen) {
      // 스왑 도중 닫힘/전환 — 유령 재생 방지
      try { await pre.sound.unloadAsync(); } catch {}
      deleteLocalFile(pre.fileUri); // v3.205: 미확정 스왑 파일 정리(active 등록도 함께 해제)
      return;
    }
    store.setSound(pre.sound);
    store.setIsPlaying(true);
    console.warn('[BTDebug] preload swap ok', { src: 'playback', trackId: pre.track?.id, local: true });
    if (oldSound && oldSound !== pre.sound) {
      try { await oldSound.unloadAsync(); } catch {}
    }
    // v3.205: 이번 파일의 active 등록·직전 파일 삭제는 consumePreloaded에서 이미 완료
    // (PlayerScreen 스왑 경로와 공유하기 위해 소비 지점으로 올렸다).
    // v3.202(A-lite): 스왑 성공 = 새 현재 곡 확정 — 다음 곡 프리로드 조기 트리거(이중 트리거 1차).
    // 백그라운드 연쇄 전환(차량) 중 Doze 창이 열리기 전에 다음 곡까지 확보한다.
    maybePreloadNext(pre.track, 0, 0, { eager: true });
  } catch (err: any) {
    console.warn('[BTDebug] preload swap fail → network fallback', { src: 'playback', trackId: pre.track?.id, message: err?.message, local: false });
    try { await pre.sound.unloadAsync(); } catch {}
    deleteLocalFile(pre.fileUri); // v3.205: 실패 스왑 파일 정리(폴백은 원격 스트림 — 불변)
    await loadAndPlayTrack(pre.track, { auto: true }); // v3.225: 자동 진행 표식
  }
}

/**
 * v3.217 ①(a): 트랙 재생 사운드 팩토리 — 네이티브는 기존 expo-av createAsync 그대로(무변경),
 * 웹은 단일 HTMLAudioElement 재사용(webAudioElement) — 곡 전환 시 new Audio 생성 금지.
 * PlayerScreen의 전 재생 경로도 이 팩토리를 경유한다(호출 시그니처 createAsync 동일).
 */
export async function createTrackSound(
  source: { uri: string },
  initialStatus: { shouldPlay?: boolean },
  onStatus: (status: any) => void,
  opts?: { owner?: 'playback' | 'external' },
): Promise<{ sound: Audio.Sound }> {
  if (Platform.OS !== 'web') {
    // v1.3.1 [BGAudio]: expo-av → expo-audio 심 — 백그라운드 재생·잠금화면(콜백 셰이프 동일)
    const { sound } = await NativeShimSound.createAsync(source, initialStatus, onStatus);
    return { sound: sound as unknown as Audio.Sound };
  }
  const sound = createWebTrackSound(
    source.uri,
    onStatus,
    opts?.owner ?? 'external',
    initialStatus?.shouldPlay !== false,
  );
  // 로드 직후(화면 살아있는 시점) 다음 곡 URL 선확보 — ended 동기 교체용(fire & forget)
  preQueueRelatedIfLast(); // v3.275: 이 곡이 마지막이면 관련곡 선적재
  return { sound: sound as unknown as Audio.Sound };
}

/** 트랙 사운드 로드+재생. didJustFinish 시 셔플/반복 반영해 자동 다음곡. */
export async function loadAndPlayTrack(newTrack: any, opts?: { auto?: boolean }): Promise<void> {
  const gen = ++loadGen; // 이 로드의 세대 — 도중에 invalidate/새 로드가 오면 스스로 폐기
  // v3.225: 자동 진행(곡 종료 후 다음 곡)만 건너뛰기 표식 — 직접 재생(opts 없음)은 표식·카운트 해제
  if (opts?.auto) markAutoAdvance(newTrack);
  else clearAutoAdvance();
  discardPreloaded('new-load'); // v3.197: 수동 스킵/새 재생 — 이전 곡 기준 핀 프리로드 폐기
  if (NATIVE_QUEUE_ENGINE) {
    await engineLoadAndPlay(newTrack, gen, opts);
    return;
  }
  const store = usePlayerStore.getState();
  if (store.sound) {
    const old = store.sound;
    store.setSound(null); // v3.197: unload된 죽은 참조가 store에 남는 창 제거
    try { await old.unloadAsync(); } catch {}
  }
  releaseActiveLocalFile(); // v3.205: 새 로드 = 직전 스왑 곡 재생 종료 — 소비된 로컬 파일 삭제
  try {
    const audioUrl = streamProxyUrl(newTrack); // v3.345 미발매곡만 ?token=
    if (__DEV__) console.info('[playback] load', { id: newTrack.id, gen });
    await applyPlaybackAudioMode(); // 타 앱 오디오 중단·백그라운드 재생
    // v3.217 ①(a): 팩토리 경유 — 네이티브는 기존 createAsync 그대로, 웹은 단일 element 재사용
    const { sound: newSound } = await createTrackSound(
      { uri: audioUrl },
      { shouldPlay: true },
      makeStatusCallback(newTrack),
      { owner: 'playback' }
    );
    if (gen !== loadGen) {
      // 로딩 도중 닫힘/전환됨 — 유령 재생 방지: 방금 만든 사운드를 폐기
      if (__DEV__) console.info('[playback] 늦은 로드 폐기', { id: newTrack.id, gen, current: loadGen });
      try { await newSound.unloadAsync(); } catch {}
      return;
    }
    usePlayerStore.getState().setSound(newSound);
    usePlayerStore.getState().setIsPlaying(true);
    // v3.216b F10 → v3.217 ①(a): 웹 미디어 세션 메타 sync는 store.track 변경 구독(웹 블록)이
    // 단일 지점으로 담당 — 개별 호출 제거(전 경로에서 playTrackAtIndex/setTrack가 선행된다).
    // v3.202(A-lite): 현재 곡 로드 성공 직후 다음 곡 프리로드 조기 트리거(이중 트리거 1차).
    // 기존 20s/85% 창은 Android Doze(네트워크 차단) 진입보다 늦는 실측 — 화면/네트워크가
    // 살아있는 지금 확보한다. 실패 시 백오프(곡당 3회·10s)가 폭주를 막는다.
    maybePreloadNext(newTrack, 0, 0, { eager: true });
  } catch (err: any) {
    // v3.197: 실패 시 참조/상태 정리 — 죽은 객체 방치 금지(재생버튼 1탭 복구가 받아준다)
    usePlayerStore.getState().setSound(null);
    usePlayerStore.getState().setIsPlaying(false);
    console.warn('[BTDebug] load fail', { src: 'playback', trackId: newTrack?.id, message: err?.message, appState: AppState.currentState });
    // v3.225: 자동 진행 로드 실패(네이티브 throw)만 건너뛰기 — 이후 새 로드/닫기로 세대가 바뀌었으면 무시
    if (opts?.auto && gen === loadGen) void skipUnplayableOnAutoAdvance(newTrack, loadAndPlayTrackAuto);
  }
}

/**
 * v3.215 ⑤: 커버 필드 하이드레이션 방어 — 축약 스냅샷(피드 트랙 블록 등)으로 재생이 시작돼
 * track에 cover_image/cover_image_url이 모두 결손이면 GET /tracks/{id}로 백그라운드 보강하고
 * store의 track/queue 항목에 병합한다(실패 무시). 미니플레이어는 store 구독이라 자동 반영.
 * 필드명 확인: MiniPlayer(:93)·TrackRow·PlayerScreen 전부 `cover_image || cover_image_url` 셈법.
 * v3.248 B1(A-5):
 *  · 병합 조건 확장 — "커버 결손"만이 아니라 서버 커버 ≠ 스토어 커버(교체 후 스테일 스냅샷)도
 *    patchTrackEverywhere로 큐·현재곡·계정 보관함(영속)까지 일괄 병합.
 *  · opts.verify — 커버가 있어도 서버와 대조(곡당 세션 1회 캐시). 미니플레이어가 곡 전환 시
 *    사용해, 이전 세션에 교체된 커버가 복원 큐에 스테일로 남는 경우를 치유한다.
 *    (사진 업로드 커버의 같은 objectName 덮어쓰기 캐시버스터는 서버 몫 — 앱은 objectName 변화만 반영)
 */
const verifiedCoverIds = new Set<string>();
export function maybeHydrateCover(track: any, opts?: { verify?: boolean }): void {
  if (!track?.id) return;
  const hasCover = !!(track.cover_image || track.cover_image_url);
  const id = String(track.id);
  if (hasCover) {
    if (!opts?.verify) return;
    if (verifiedCoverIds.has(id)) return; // 세션당 1회 대조 — 곡 전환마다 중복 GET 방지
    verifiedCoverIds.add(id);
  }
  (async () => {
    try {
      const res = await api.get(`/tracks/${id}`);
      const cover = res.data?.cover_image || res.data?.cover_image_url;
      if (!cover) return; // 서버에도 커버 없음 — 플레이스홀더 유지가 정답
      // 서버 커버 ≠ 스토어 커버(결손 포함)인 항목만 실변경 — patchTrackEverywhere가 동일값은 no-op
      const n = usePlayerStore.getState().patchTrackEverywhere(id, {
        cover_image: cover,
        cover_image_url: res.data?.cover_image_url || cover,
      });
      if (__DEV__) console.info('[playback] cover hydrate', { id, n, verify: !!opts?.verify });
    } catch (err: any) {
      // 보강 실패는 무해(기존 플레이스홀더 유지) — 재생 흐름에 영향 금지. verify 캐시는 되돌려 재시도 허용
      if (hasCover) verifiedCoverIds.delete(id);
      if (__DEV__)
        console.info('[playback] cover hydrate 실패(무시)', { id, status: err?.response?.status });
    }
  })();
}

/**
 * 화면 이동 없이 즉시 재생(미니플레이어 등장).
 * v3.223 ①: 곡 단위 재생 = append 통일(기본) — 차트 곡 탭 관행(ChartScreen :218-224) 1:1.
 *  · 'append'(기본): 큐에 없으면 맨 뒤 추가(중복이면 기존 인덱스 재생·추가 없음) 후 그 곡 재생 —
 *    '담기'로 모은 계정 재생목록을 재생 1회가 파괴하지 않는다(암묵 큐 교체 = 보관함 덮어쓰기 제거).
 *  · 'replace': 리스트 단위 재생 정책(플레이리스트 재생=큐 교체, v3.36 불변)용 — 기존 동작 그대로.
 */
export async function playTrackNow(
  track: any,
  queue?: any[],
  mode: 'append' | 'replace' = 'append',
): Promise<void> {
  const store = usePlayerStore.getState();
  if (mode === 'replace') {
    const q = queue && queue.length ? queue : [track];
    store.setQueue(q);
    const idx = Math.max(0, q.findIndex((t: any) => t.id === track.id));
    store.playTrackAtIndex(idx);
    if (__DEV__) console.info('[playback] playTrackNow replace', { id: track.id, queue: q.length });
    maybeHydrateCover(q[idx] || track); // v3.215 ⑤: 커버 결손 스냅샷 방어(백그라운드 — 재생과 병행)
    await loadAndPlayTrack(q[idx] || track);
    return;
  }
  // append — 차트 관행: addToQueue(중복 방지 내장) 후 해당 곡 인덱스에서 재생
  store.addToQueue(track);
  const q = usePlayerStore.getState().queue;
  let idx = q.findIndex((t: any) => String(t?.id) === String(track.id));
  if (idx < 0) idx = q.length - 1; // 방어(정상 경로 도달 불가)
  usePlayerStore.getState().playTrackAtIndex(idx);
  usePlayerStore.getState().startRadio(String(track.id)); // v3.360 [TapRadio] 누른 곡 다음은 추천
  if (__DEV__) console.info('[playback] playTrackNow append', { id: track.id, idx, queue: q.length });
  maybeHydrateCover(q[idx] || track); // v3.215 ⑤: 커버 결손 스냅샷 방어(백그라운드 — 재생과 병행)
  await loadAndPlayTrack(q[idx] || track);
}

// ─────────────────────────────────────────────────────────────────────────────
// v3.392 [NativePlayer]: 앱 안의 다른 소리(보상형 광고·녹음·짧은 미리듣기)와 전역 재생 정합.
// 오디오 포커스에 맡기지 않고 명시적으로 멈춘다 — 포커스 '잠깐 상실'이면 ExoPlayer 가 광고가 끝날 때 스스로 다시
// 틀어(사용자가 멈춰 둔 곡이어도) 버리거나, 포커스를 안 잡는 녹음·미리듣기와는 그대로 겹친다.
// resume 은 '원래 재생 중이었고, 그 사이 같은 곡·같은 재생기 그대로이며, 지금 멈춰 있을 때'만 다시 튼다.
// 웹은 종전 그대로(no-op).
// ─────────────────────────────────────────────────────────────────────────────
export type GlobalPlaybackHold = { wasPlaying: boolean; resume: (why: string) => Promise<void> };

export async function pauseGlobalPlaybackFor(reason: string): Promise<GlobalPlaybackHold> {
  const noop: GlobalPlaybackHold = { wasPlaying: false, resume: async () => {} };
  if (Platform.OS === 'web') return noop;
  const s = usePlayerStore.getState();
  const snd: any = s.sound;
  if (!snd || !s.track?.id) return noop;
  const trackId = String(s.track.id);
  const wasPlaying = !!s.isPlaying; // 엔진은 버퍼링 중(재생 의도 있음)도 재생 중으로 본다
  if (wasPlaying) {
    try {
      await snd.pauseAsync();
      usePlayerStore.getState().setIsPlaying(false);
    } catch (err: any) {
      console.warn('[NativePlayer] 일시정지 실패', { reason, message: err?.message });
    }
  }
  console.warn('[NativePlayer] 다른 소리 때문에 전역 재생 일시정지', { reason, wasPlaying, trackId });
  return {
    wasPlaying,
    resume: async (why: string) => {
      const cur = usePlayerStore.getState();
      const same = cur.sound === snd && String(cur.track?.id ?? '') === trackId;
      if (!wasPlaying || !same || cur.isPlaying) {
        console.warn('[NativePlayer] 이어 재생 안 함', { reason, why, wasPlaying, same, nowPlaying: !!cur.isPlaying });
        return;
      }
      try {
        await snd.playAsync();
        usePlayerStore.getState().setIsPlaying(true);
        console.warn('[NativePlayer] 원래 듣던 곡 이어 재생', { reason, why, trackId });
      } catch (err: any) {
        console.warn('[NativePlayer] 이어 재생 실패', { reason, why, message: err?.message });
      }
    },
  };
}

// ─────────────────────────────────────────────────────────────────────────────
// v3.392 [NativePlayer]: 안드로이드 네이티브 큐 엔진 정책 구역.
// 네이티브는 [들은 곡…, 현재 곡, 다음 곡] 목록을 들고 곡 끝·차/잠금화면 다음·이전을 스스로 처리한다.
// JS 는 ① 다음 곡을 정해(재생목록·셔플·Inst 건너뛰기·누른 곡 다음 추천 — getNextAutoIndex) 미리 붙여 두고
// ② 네이티브가 곡을 옮기면 store(현재 곡·인덱스)를 맞추며 ③ 재생 기록(70%)·EXP·추천 이어붙이기를 종전 규칙대로 한다.
// 플레이어가 하나뿐이고 곡 교체가 그 안에서 일어나므로 '겹침'이 구조적으로 없다(증상 ①).
// ─────────────────────────────────────────────────────────────────────────────

/** 지금 붙여 둔 다음 곡(어느 큐 인덱스에서 골랐는지) — 네이티브가 그 곡으로 넘어가면 같은 자리로 맞춘다 */
let enginePin: { trackId: string; index: number } | null = null;

/** store 기준 '자동으로 넘어갈 다음 곡' — 한 곡 반복이면 네이티브가 반복하므로 없음 */
function computeEngineUpcoming(): any[] {
  const s = usePlayerStore.getState();
  enginePin = null;
  if (!s.track?.id || s.repeat === 'one') return [];
  const idx = s.getNextAutoIndex(); // v3.271 [InstSkip]·v3.360 [TapRadio]·[ShuffleBag] 규칙 그대로(셔플은 곡당 1회 확정)
  const next = idx >= 0 ? s.queue[idx] : null;
  if (!next?.id) return [];
  enginePin = { trackId: String(next.id), index: idx };
  return [next];
}

async function engineLoadAndPlay(newTrack: any, gen: number, opts?: { auto?: boolean }): Promise<void> {
  const s0 = usePlayerStore.getState();
  // 호출부가 playTrackAtIndex/setTrack 을 먼저 한다 — store 현재 곡이 이 곡일 때만 다음 곡을 같이 넘긴다
  const ups = String(s0.track?.id ?? '') === String(newTrack?.id ?? '') ? computeEngineUpcoming() : [];
  try {
    await enginePlayNow(newTrack, ups, s0.repeat === 'one');
    if (gen !== loadGen) {
      console.warn('[NativePlayer] load superseded', { trackId: newTrack?.id }); // 뒤에 온 재생이 같은 플레이어에서 곡을 바꿨다
      return;
    }
    const st = usePlayerStore.getState();
    st.setSound(engineSound as unknown as Audio.Sound);
    st.setIsPlaying(true);
    setTimeout(() => preQueueRelatedIfLast(), 1500); // 이 곡이 마지막이면 추천곡 선적재
  } catch (err: any) {
    console.warn('[NativePlayer] load fail', { trackId: newTrack?.id, message: err?.message, appState: AppState.currentState });
    if (gen !== loadGen) return;
    const st = usePlayerStore.getState();
    st.setSound(null);
    st.setIsPlaying(false);
    if (opts?.auto) void skipUnplayableOnAutoAdvance(newTrack, loadAndPlayTrackAuto);
  }
}

let engineSyncTimer: any = null;
function scheduleEngineSync(reason: string, delay = 400): void {
  clearTimeout(engineSyncTimer);
  engineSyncTimer = setTimeout(() => { void syncEngineUpcoming(reason); }, delay);
}

/** 다음 곡·한 곡 반복을 네이티브 목록에 맞춘다 — 이미 같으면 건드리지 않는다(미리 받아 둔 다음 곡 보존) */
async function syncEngineUpcoming(reason: string): Promise<void> {
  const s = usePlayerStore.getState();
  if (!isEngineSound(s.sound) || !s.track?.id) return;
  const st = engineLastState();
  if (!st || !st.count) return;
  if (trackIdOfKey(st.key) !== String(s.track.id)) return; // 곡 전환 중 — 전환 이벤트 뒤에 다시 맞춘다
  try {
    const wantRepeatOne = s.repeat === 'one';
    if (!!st.repeatOne !== wantRepeatOne) await engineSetRepeatOne(wantRepeatOne);
    const ups = computeEngineUpcoming();
    const want = ups[0]?.id != null ? String(ups[0].id) : '';
    if (want === trackIdOfKey(st.nextKey)) return;
    await engineSetUpcoming(ups);
    console.warn('[NativePlayer] upcoming sync', { reason, current: s.track.id, next: want || null });
  } catch (err: any) {
    console.warn('[NativePlayer] upcoming sync 실패', { reason, message: err?.message });
  }
}

function onEngineTrackChange(key: string, reason: string, prevKey: string | null): void {
  const tid = trackIdOfKey(key);
  if (!tid) return;
  const s = usePlayerStore.getState();
  if (reason === 'repeat') {
    // 한 곡 반복 한 바퀴 — 재생 세션을 닫아 다음 바퀴도 기록 대상(종전 didJustFinish 와 동일)
    endPlaySession(tid, 'native-engine');
    try { useArtistStore.getState().addExp(1, 'play'); } catch {}
    return;
  }
  if (String(s.track?.id ?? '') === tid) return; // JS 가 먼저 옮겨 둔 곡(앱 안 재생·다음·이전)
  if (!isEngineSound(s.sound)) return;
  const prevTid = trackIdOfKey(prevKey);
  // 네이티브가 스스로 옮김: 곡 끝(auto) 또는 차·잠금화면·이어폰의 다음/이전(seek)
  if (prevTid) endPlaySession(prevTid, 'native-engine');
  const track = keyTrack(key) || s.queue.find((t: any) => String(t?.id) === tid) || null;
  const back = reason !== 'auto' && isBackwardKey(prevKey, key);
  let idx = -1;
  if (back) {
    const pi = s.getPrevIndex(); // 들은 순서 기록 한 칸 뒤로(듣고 지나가 빠진 추천곡은 현재 곡 앞에 다시 넣는다)
    if (pi >= 0 && String(usePlayerStore.getState().queue[pi]?.id) === tid) idx = pi;
  } else if (enginePin && enginePin.trackId === tid && String(s.queue[enginePin.index]?.id) === tid) {
    idx = enginePin.index;
  }
  if (idx < 0) {
    const cur = usePlayerStore.getState();
    idx = cur.queue.findIndex((t: any, i: number) => i > cur.currentIndex && String(t?.id) === tid);
    if (idx < 0) idx = cur.queue.findIndex((t: any) => String(t?.id) === tid);
    if (idx < 0 && track) idx = cur.placeNextAfterCurrent(track); // 목록에서 빠진 곡 — 현재 곡 뒤에 다시 넣는다
  }
  if (idx < 0) {
    console.warn('[NativePlayer] track sync — 큐에서 곡을 못 찾음', { to: tid, reason });
    return;
  }
  const target = usePlayerStore.getState().queue[idx] || track;
  if (reason === 'auto') {
    try { useArtistStore.getState().addExp(1, 'play'); } catch {} // 재생 완료 EXP(재생 화면 경로와 동일)
    markAutoAdvance(target); // v3.225: 자동 진행 곡 — 재생 불가면 건너뛰기 대상
  } else {
    clearAutoAdvance();
  }
  usePlayerStore.getState().playTrackAtIndex(idx);
  console.warn('[NativePlayer] track sync', { from: prevTid || null, to: tid, reason, back, idx, appState: AppState.currentState });
  scheduleEngineSync('track-change', 50);
  setTimeout(() => preQueueRelatedIfLast(), 1500);
}

function onEngineState(st: any): void {
  const s = usePlayerStore.getState();
  if (!isEngineSound(s.sound)) return;
  const tid = trackIdOfKey(st?.key);
  if (!tid) return;
  const track = keyTrack(st.key) || (String(s.track?.id ?? '') === tid ? s.track : null);
  const playing = engineShowsPlaying(st);
  const pos = Math.max(0, Math.round(st.positionMs || 0));
  // v3.192 duration 보정 동일 — 엔진값·현재 위치·API duration_sec 중 최대
  const eff = Math.max(Math.round(st.durationMs || 0), pos, (track?.duration_sec ?? 0) * 1000);
  prEngineTrackId = tid; // v3.229 [PlayRecord]: 이 쓰기의 곡 귀속 = 네이티브가 재생 중인 곡
  if (s.isPlaying !== playing) s.setIsPlaying(playing);
  s.setPosition(pos);
  if (eff > 0) s.setDuration(eff);
  prEngineTrackId = null;
  if (pos > 0) noteAutoAdvanceProgress({ positionMillis: pos });
  const cb = engineExternalCallback(); // 재생 화면(PlayerScreen) 진행바
  if (cb && String(usePlayerStore.getState().track?.id ?? '') === tid) {
    try { cb(engineToAvStatus(st, eff || undefined)); } catch {}
  }
}

function onEngineEnded(key: string): void {
  const s = usePlayerStore.getState();
  if (!isEngineSound(s.sound)) return;
  const tid = trackIdOfKey(key);
  // 다음 곡이 목록에 없던 채로 끝남(추천 선적재 실패 등) — 종전 규칙으로 잇는다
  endPlaySession(tid, 'native-engine');
  try { useArtistStore.getState().addExp(1, 'play'); } catch {}
  const idx = s.getNextAutoIndex();
  console.warn('[NativePlayer] ended without queued next', { trackId: tid, nextIdx: idx, appState: AppState.currentState });
  if (idx >= 0 && s.queue[idx]) {
    s.playTrackAtIndex(idx);
    void loadAndPlayTrack(s.queue[idx], { auto: true });
  } else {
    void autoContinueWithRelated();
  }
}

function onEngineError(e: { key: string; code: string; message: string; http: number; willRetry: boolean }): void {
  console.warn('[NativePlayer] error', { trackId: trackIdOfKey(e.key), code: e.code, http: e.http || null, willRetry: e.willRetry, appState: AppState.currentState });
  const s = usePlayerStore.getState();
  if (!isEngineSound(s.sound) || e.willRetry) return; // 순간 단절은 네이티브가 다시 시도 중
  s.setIsPlaying(false);
  // v3.225: 자동 진행 곡이 사라졌으면(4xx) 건너뛰기, 직접 재생은 정지(재생 버튼 1탭 복구)
  void skipUnplayableOnAutoAdvance(keyTrack(e.key) || s.track, loadAndPlayTrackAuto);
}

function onEngineNeedNext(from: string): void {
  const s = usePlayerStore.getState();
  if (!isEngineSound(s.sound) || !s.track) return;
  // 차·잠금화면 '다음'인데 붙여 둔 다음 곡이 없음 — 미니플레이어 '다음'과 같은 규칙(끝이면 추천곡)
  const idx = s.getNextManualIndex();
  console.warn('[NativePlayer] remote next without queued item', { from, idx });
  if (idx >= 0 && s.queue[idx]) {
    s.playTrackAtIndex(idx);
    void loadAndPlayTrack(s.queue[idx]);
  } else {
    void autoContinueWithRelated();
  }
}

let engineGlueInited = false;
function initNativeEngineGlue(): void {
  if (!NATIVE_QUEUE_ENGINE || engineGlueInited) return;
  engineGlueInited = true;
  initNativeEngine({
    onTrackChange: onEngineTrackChange,
    onState: onEngineState,
    onEnded: onEngineEnded,
    onError: onEngineError,
    onNeedNext: onEngineNeedNext,
  });
  // 재생목록·셔플·반복·추천 흐름이 바뀌면 다음 곡을 다시 맞춘다
  let prev: any[] = [];
  usePlayerStore.subscribe((s: any) => {
    const cur = [s.queue, s.currentIndex, s.shuffle, s.repeat, s.radioSeedId, s.recoNextId, s.track?.id];
    if (cur.every((v, i) => v === prev[i])) return;
    prev = cur;
    scheduleEngineSync('store');
  });
  // v3.463 [CarResume] 이어 재생(차 블루투스·'최근 재생')은 로그인(재생목록 주인 있음)일 때만 — 비회원 목록 폐기 정책과 같게
  // 부팅 직후엔 로그인 복원 전이라 주인이 비어 있다 — 그때 '꺼짐'을 보내면 저장분이 지워지므로 복원이 끝난 뒤부터 맞춘다.
  // 같은 이유로 이어받기도 복원 뒤에(복원이 재생목록·현재 곡을 계정 보관함 것으로 바꾸므로 그 위에 맞춘다).
  void whenBootAuthSettled(10000).then(() => {
    engineSetResumeEnabled(!!usePlayerStore.getState().queueOwnerId);
    usePlayerStore.subscribe((s: any) => engineSetResumeEnabled(!!s.queueOwnerId));
    void adoptNativePlayback('start');
  });
}

/**
 * 서비스는 재생 중인데 JS 가 그 재생을 모르는 경우(JS 만 다시 뜸 / v3.463 앱이 꺼진 동안 차 블루투스가 이어 재생)
 * — 같은 곡이면 이어받고, 다른 곡이 '재생 중'이면 곡 정보를 받아 현재 곡으로 맞춘다(종전엔 정지 → 차에서 이어 듣던
 * 노래가 앱을 여는 순간 끊겼다). 멈춰 있는 모르는 곡만 종전대로 정리(유령 재생 방지).
 */
let adoptInFlight = false;
async function adoptNativePlayback(reason: string): Promise<void> {
  if (adoptInFlight || !engineServiceAlive()) return;
  adoptInFlight = true;
  try {
    const st = await engineGetState();
    if (!st || !st.count) return;
    const s = usePlayerStore.getState();
    if (isEngineSound(s.sound)) return; // 이미 이어받음
    const tid = trackIdOfKey(st.key);
    if (tid && String(s.track?.id ?? '') === tid) {
      s.setSound(engineSound as unknown as Audio.Sound);
      s.setIsPlaying(engineShowsPlaying(st));
      console.warn('[NativePlayer] adopted running playback', { trackId: tid, reason });
      scheduleEngineSync('adopt');
      return;
    }
    if (!tid || !engineShowsPlaying(st)) {
      console.warn('[NativePlayer] orphan playback on start → stop', { nativeTrack: tid || null, storeTrack: s.track?.id ?? null, reason });
      await engineStop('orphan-on-start');
      return;
    }
    let track: any = s.queue.find((t: any) => String(t?.id) === tid) || null;
    if (!track) {
      try {
        const res = await api.get(`/tracks/${tid}`);
        if (res.data?.id) track = res.data;
      } catch (err: any) {
        console.warn('[CarResume] 곡 정보 조회 실패 — 재생은 그대로 둠', { trackId: tid, message: err?.message });
      }
    }
    if (!track?.id) return;
    const cur = usePlayerStore.getState();
    if (isEngineSound(cur.sound)) return; // 조회 사이에 사용자가 다른 곡을 틀었다
    let idx = cur.queue.findIndex((t: any) => String(t?.id) === tid);
    if (idx < 0) idx = cur.placeNextAfterCurrent(track);
    if (idx < 0) return;
    cur.playTrackAtIndex(idx);
    cur.setSound(engineSound as unknown as Audio.Sound);
    cur.setIsPlaying(engineShowsPlaying(st));
    console.warn('[CarResume] adopted resumed playback', { trackId: tid, idx, reason, positionMs: Math.round(st.positionMs || 0) });
    scheduleEngineSync('adopt-resume');
  } catch {
  } finally {
    adoptInFlight = false;
  }
}

// ─────────────────────────────────────────────────────────────────────────────
// v3.197(T4): AppState 'active' 복귀 리컨사일 — 백그라운드에서 사운드가 죽었는데
// UI가 "재생중"으로 남는 불일치를 정리한다. 자동 재재생은 하지 않는다(운전 중 돌발
// 재생 방지 — 계획서 명시). 복구는 사용자의 재생버튼 1탭(견고화 토글)이 받아준다.
// ─────────────────────────────────────────────────────────────────────────────
let reconcilerInited = false;
let reconcilerSubscription: { remove: () => void } | null = null;
export function initPlaybackReconciler(): void {
  if (reconcilerInited) return;
  reconcilerInited = true;
  initNativeEngineGlue(); // v3.392 [NativePlayer]: 안드로이드 엔진 이벤트 연결(1회)
  purgePreloadDir(); // v3.205: 앱 기동 시 preload/ 고아 파일 일괄 purge(프로세스당 1회)
  reconcilerSubscription = AppState.addEventListener('change', async (state) => {
    if (state !== 'active') return;
    const s = usePlayerStore.getState();
    // v3.463 [CarResume] 앱이 뒤에 있는 동안 차 블루투스가 이어 재생을 시작했으면 화면으로 이어받는다
    if (NATIVE_QUEUE_ENGINE && !isEngineSound(s.sound)) void adoptNativePlayback('active');
    if (!s.sound || !s.isPlaying) return;
    try {
      const st: any = await s.sound.getStatusAsync();
      if (!st?.isLoaded) {
        console.warn('[BTDebug] reconcile dead sound → paused UI', {
          trackId: s.track?.id, error: st?.error ? String(st.error) : undefined,
        });
        s.setIsPlaying(false);
        s.setSound(null); // 죽은 참조 정리 — 재생버튼이 재로드 경로를 타게 한다
      } else if (!st.isPlaying) {
        // 로드는 살아있는데 시스템(포커스 상실 등)이 멈춘 경우 — UI만 일시정지 정합화
        console.warn('[BTDebug] reconcile paused sound → paused UI', { trackId: s.track?.id });
        s.setIsPlaying(false);
      } else if (!nextPreload && !preloadInFlight && s.track?.id) {
        // v3.205: 화면 복귀 회수 — 재생 중인데 프리로드(다운로드) 미완이면 eager 재트리거.
        // Doze 중 다운로드 실패로 백오프(곡당 3회)가 소진됐을 수 있어 이력을 리셋한다
        // (화면 켜짐 = 네트워크 재생존 — 새 시도 근거 충분).
        preloadFail = null;
        maybePreloadNext(s.track, 0, 0, { eager: true });
      }
    } catch (err: any) {
      console.warn('[BTDebug] reconcile getStatus fail → paused UI', { trackId: s.track?.id, message: err?.message });
      const cur = usePlayerStore.getState();
      cur.setIsPlaying(false);
      cur.setSound(null);
    }
  });
}

/** v3.197: 리컨사일 리스너 해제 — 등록/해제 쌍 보장(dev fast-refresh 리스너 누적 방지) */
export function teardownPlaybackReconciler(): void {
  try { reconcilerSubscription?.remove(); } catch {}
  reconcilerSubscription = null;
  reconcilerInited = false; // 재진입 가드 리셋 — 다음 init에서 재등록 가능
}

/**
 * v3.416 [RemoteCmd] 잠금화면·제어센터·이어폰·차량 '다음 곡/이전 곡'(iOS 모듈 maidol-remote-commands) —
 * 미니플레이어 수동 다음/이전과 같은 동작(다음 = Inst 건너뛰기, 큐 끝이면 관련곡 이어듣기).
 */
export async function skipFromRemote(dir: 'next' | 'prev'): Promise<void> {
  try {
    const st = usePlayerStore.getState();
    if (!st.track) return;
    if (dir === 'next') {
      const idx = st.getNextManualIndex();
      console.info('[RemoteCmd] 다음', { idx });
      if (idx >= 0 && st.queue[idx]) {
        st.playTrackAtIndex(idx);
        await loadAndPlayTrack(st.queue[idx]);
        return;
      }
      await autoContinueWithRelated();
      return;
    }
    const idx = st.getPrevIndex();
    console.info('[RemoteCmd] 이전', { idx });
    if (idx >= 0 && st.queue[idx]) {
      st.playTrackAtIndex(idx);
      await loadAndPlayTrack(st.queue[idx]);
    }
  } catch (err: any) {
    console.warn('[RemoteCmd] 처리 실패', { dir, message: err?.message });
  }
}

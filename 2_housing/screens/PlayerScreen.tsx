import { useState, useEffect, useRef } from 'react';
import { cleanLyricsForDisplay, cleanLyricLine } from '../utils/lyricsDisplay';
import {
  StyleSheet,
  View,
  Text,
  TouchableOpacity,
  Image,
  Dimensions,
  ScrollView,
  Animated,
  Linking,
  FlatList,
  Platform,
  Share,
  useWindowDimensions,
  AppState,
  Switch,
} from 'react-native';
import AppModal from '../components/AppModal'; // v3.400 iOS 창 겹침·팝업 무반응 방지
import { useSafeAreaInsets } from 'react-native-safe-area-context';
import * as Clipboard from 'expo-clipboard';
import { showAlert } from '../utils/appAlert';
import { Audio, Video, ResizeMode } from 'expo-av';
import * as Font from 'expo-font';
import Slider from '@react-native-community/slider';
import Svg, { Path } from 'react-native-svg';
import { Feather, MaterialCommunityIcons } from '@expo/vector-icons';
import api, { BACKEND_BASE_URL, streamProxyUrl } from '../services/api';
import { trackCoverUri } from '../utils/coverUri';
import { resolveTempoDisplay } from '../utils/tempoDisplay';
import { usePlayerStore } from '../stores/playerStore';
import { applyPlaybackAudioMode } from '../services/audioMode';
// v3.229 [PlayRecord]: 재생 기록 단일 지점(곡 재생 세션당 1회)
import { endPlaySession } from '../services/playRecord';
import LyricSyncView, { LyricSegment } from '../components/LyricSyncView';
// v3.157(대표): 비트뷰 토글 제거 — components/BeatTrackView·beatsService는 보존(재도입 대비, 미사용)
import DraggableQueue, { ROW_H as QUEUE_ROW_H } from '../components/DraggableQueue';

// v3.472: 재생목록 시트 — 지금 곡을 2번째 줄에 두는 스크롤 위치·아래 여백
const QUEUE_VIEW_H = 420;
function queueScrollYFor(currentIndex: number): number {
  return Math.max(0, (currentIndex - 1) * QUEUE_ROW_H);
}
function queueBottomPadFor(length: number, currentIndex: number): number {
  if (length * QUEUE_ROW_H <= QUEUE_VIEW_H) return 0; // 한 화면에 다 들어가면 그대로
  const below = (length - Math.max(0, currentIndex - 1)) * QUEUE_ROW_H; // 맞춘 위치부터 끝까지 높이
  return Math.max(0, QUEUE_VIEW_H - below);
}
import GuestQueueNoticeModal from '../components/GuestQueueNoticeModal';
import PlaylistPickerSheet from '../components/PlaylistPickerSheet';
import ReportModal from '../components/ReportModal';
import { useArtistStore } from '../stores/artistStore';
// v3.197: 프리로드 공용 모듈(consume/trigger/discard) — BT/화면꺼짐 전환 실패 완화
// v3.217 ①(a): createTrackSound — 웹 단일 audio element 재사용 팩토리(네이티브는 createAsync 그대로).
//   mediaSession 트랙 sync는 playback.ts의 store.track 구독 단일 지점으로 이관(개별 호출 제거).
// v3.235 B6: 공유 링크 진입 웹 자동재생 차단 → '탭해서 듣기' 오버레이(단일 element 동기 play)
import { isWebAutoplayBlocked, subscribeWebAutoplayBlocked, resumeWebPlaybackFromGesture, webAudioEl } from '../services/webAudioElement';
import { autoContinueWithRelated, beginPlaybackLoad, isCurrentPlaybackLoad, consumePreloaded, createTrackSound, discardPreloaded, maybePreloadNext, markAutoAdvance, clearAutoAdvance, noteAutoAdvanceProgress, skipUnplayableOnAutoAdvance, loadAndPlayTrack } from '../services/playback';
// v3.392 [NativePlayer]: 안드로이드 네이티브 큐 엔진이면 이 화면의 자체 로더 대신 공용 엔진(플레이어 1개)으로 재생
import { NATIVE_QUEUE_ENGINE, isEngineSound, engineClockMs, engineSongStalled, engineSetProgressInterval } from '../services/nativePlayer';
import KeyboardAvoid from '../components/KeyboardAvoid'; // v3.392 [KeyboardCtl] 상세 패널 키보드 피하기(v3.391 공용)
import { useAuthStore } from '../stores/authStore';
import { useLikesStore } from '../stores/likesStore';
import { useWishlistStore } from '../stores/wishlistStore';
import { colors } from '../theme/colors';
import { spacing, radius } from '../theme/spacing';
import { AppText, Tag } from '../components/ui';
import Marquee from '../components/Marquee';
import TrackComments from '../components/common/TrackComments';
import { useIsChild } from '../utils/kidsMode';
import { trackEvent } from '../utils/screenAnalytics';
import { normalizeShareId } from '../utils/trackLink';
import { CARD_QR_APP_INSTALL, openAppStoreFromWeb, webMobileOs } from '../utils/storeLinks'; // v3.418 명함 QR
import { quietWebInstall } from '../utils/webInstallPopup';
// v3.256 [MakeLike]: v3.237 공유 CTA 목적지 배선 공용화(동작 불변) — 시트 '이 곡 느낌으로 만들기'와 같은 집
import { navigateShareCtaDestination } from '../utils/makeLike';
import { resolveStylingView, STYLING_TEXT } from '../utils/playerStyling';
import TutorialOverlay, { TutorialStep } from '../components/TutorialOverlay';
// v3.207 ①: 코치마크 anchor — 담기 버튼 스포트라이트
import { measureAndRegister, unregisterAnchor } from '../utils/tutorialAnchors';
import { ensureDeclaredAgeChecked, useSocialAgeGate } from '../utils/socialAgeGate';

const { width: SCREEN_WIDTH } = Dimensions.get('window');

// v3.204 ⑥: 첫 방문 튜토리얼 스텝 (모듈 상수)
// v3.215 ⑥: 3스텝 → 1스텝 교체 — 하단 상세 토글(swipeUpButton) 스포트라이트,
// 문안은 사용자 원문 고정. placement above(토글이 하단 절대배치라 카드는 위).
const TUTORIAL_STEPS: TutorialStep[] = [
  {
    title: '가사·제작 노트·스타일링',
    desc: '토글을 열어서 가사와 제작노트 그리고 아티스트의 스타일링을 확인해보세요',
    anchorKey: 'player-detail-toggle',
    placement: 'above',
  },
];

interface AdItem {
  id: string;
  user_id?: string;
  title?: string;
  category?: string;
  image_url?: string;
  link_url?: string;
  brand?: string;
  advertiser_nickname?: string;
}

const AD_CATEGORY_ICON: Record<string, string> = {
  '상의': '👕', '하의': '👖', '신발': '👟', '장소': '📍',
};

interface UsedItem {
  id?: string;
  name?: string;
  image_object_name?: string;
  product_url?: string;
  category?: string;
}

interface CoverCharacter {
  name?: string;
  age?: string;
  personality_tags?: string[];
  personality_text?: string;
  sheet_preview_path?: string;
  used_items?: UsedItem[];
}

interface TrackData {
  id: string;
  title: string;
  artist_name?: string;
  /** v3.156: 기획사명(=업로더 닉네임). artist_name은 곡에 기록된 가수명(없으면 서버가 기획사명 폴백) */
  agency_name?: string;
  album_id?: string | null;
  album_title?: string | null;
  uploader_id?: string;
  uploader_nickname?: string;
  cover_image?: string;
  cover_image_url?: string;
  play_count?: number;
  like_count?: number;
  genre?: string | string[];
  mood?: string | string[];
  tags?: string[];
  bpm?: number | string;
  key?: string;
  audio_url?: string;
  duration_sec?: number;
  lyrics?: string;
  prompt?: string;
  ai_model?: string;
  created_at?: string;
  // 9004: 곡 만들 때 아티스트가 착용한 의상 스냅샷
  cover_character?: CoverCharacter | null;
  // v3.238 A1: 스타일링 노출 판정(additive — 커버 이미지에 곡 아티스트가 있을 때만 true). 구서버 = 키 없음
  styling_visible?: boolean;
  styling_reason?: string;
  has_music_video?: boolean;
  music_video_url?: string | null;
  // v3.102(B-4): v216 출처 메타 — 값 있는 키만 온다(null·키부재 생략 규약)
  source_meta?: {
    artist_name?: string | null;
    persona_name?: string | null;
    lyrics_title?: string | null;
    lyrics_is_mine?: boolean | null;
  } | null;
}

// v3.157(대표): 출처 메타 한 줄(buildSourceMetaLine) 제거 — NowPlaying은 제목/가수/기획사만.

function formatTime(millis: number): string {
  const totalSec = Math.floor(millis / 1000);
  const min = Math.floor(totalSec / 60);
  const sec = totalSec % 60;
  return `${min}:${sec.toString().padStart(2, '0')}`;
}

// 셔플 아이콘 (Material Design 표준 path)
function ShuffleIcon({ active }: { active: boolean }) {
  const color = active ? colors.accent.primary : colors.text.muted;
  return (
    <Svg width={24} height={24} viewBox="0 0 24 24">
      <Path
        d="M10.59 9.17 5.41 4 4 5.41l5.17 5.17 1.42-1.41zM14.5 4l2.04 2.04L4 18.59 5.41 20 17.96 7.46 20 9.5V4h-5.5zm.33 9.41-1.41 1.41 3.13 3.13L14.5 20H20v-5.5l-2.04 2.04-3.13-3.13z"
        fill={color}
      />
    </Svg>
  );
}

// 반복 아이콘 (Material Design 표준 path)
//  off  → repeat (회색)
//  all  → repeat (보라)
//  one  → repeat_one (보라 + 가운데 "1")
function RepeatIcon({ mode }: { mode: 'off' | 'all' | 'one' }) {
  const color = mode !== 'off' ? colors.accent.primary : colors.text.muted;
  if (mode === 'one') {
    return (
      <Svg width={24} height={24} viewBox="0 0 24 24">
        <Path
          d="M7 7h10v3l4-4-4-4v3H5v6h2V7zm10 10H7v-3l-4 4 4 4v-3h12v-6h-2v4zm-4-2V9h-1l-2 1v1h1.5v4H13z"
          fill={color}
        />
      </Svg>
    );
  }
  return (
    <Svg width={24} height={24} viewBox="0 0 24 24">
      <Path
        d="M7 7h10v3l4-4-4-4v3H5v6h2V7zm10 10H7v-3l-4 4 4 4v-3h12v-6h-2v4z"
        fill={color}
      />
    </Svg>
  );
}

// v3.275 [perf]: 활성 광고 목록 캐시 — /business/ads/active 는 345KB(아이템 500건 샘플)라 곡 전환마다
// 재조회하면 체감 지연의 한 축이 된다(10-04 진단). 10분 TTL + in-flight 공유. 실패는 캐시하지 않는다.
let adsCache: { at: number; items: any[] } | null = null;
let adsInflight: Promise<any[]> | null = null;
async function getActiveAdsCached(): Promise<any[]> {
  if (adsCache && Date.now() - adsCache.at < 10 * 60 * 1000) return adsCache.items;
  if (adsInflight) return adsInflight;
  adsInflight = (async () => {
    try {
      const res = await api.get('/business/ads/active');
      const items = res.data?.items || [];
      adsCache = { at: Date.now(), items };
      return items;
    } finally {
      adsInflight = null;
    }
  })();
  return adsInflight;
}

export default function PlayerScreen({ route, navigation }: any) {
  const routeTrack: TrackData = route.params?.track;
  // v3.235 B5·B6: 공유 링크 진입(utils/trackLink) — 첫 화면 튜토리얼 생략(D9)·웹 자동재생 차단 시 탭 오버레이
  const viaShare = route.params?.via === 'share';
  const [autoplayBlocked, setAutoplayBlocked] = useState<boolean>(() => Platform.OS === 'web' && isWebAutoplayBlocked());
  const [tapOverlayDismissed, setTapOverlayDismissed] = useState(false);
  useEffect(() => {
    if (Platform.OS !== 'web') return; // 네이티브 = 오버레이 로직 미실행
    setAutoplayBlocked(isWebAutoplayBlocked());
    return subscribeWebAutoplayBlocked(setAutoplayBlocked);
  }, []);
  // RN 코어 SafeAreaView는 iOS 전용이라 Android(edge-to-edge)에서 인셋 미적용 → insets 패딩으로 대체
  const insets = useSafeAreaInsets();
  useEffect(() => {
    if (__DEV__) console.info('[PlayerScreen] safe-area insets', { top: insets.top, bottom: insets.bottom });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  const playerStore = usePlayerStore();
  const [sound, setSound] = useState<Audio.Sound | null>(null);
  const [isPlaying, setIsPlaying] = useState(false);
  const [showQueue, setShowQueue] = useState(!!route.params?.openQueue); // 미니플레이어에서 재생목록 바로열기
  // v3.472: 재생목록을 열면 지금 곡이 늘 2번째 줄에 보이게(바로 앞 곡 1줄 + 지금 곡). 열 때 1회만 맞춤.
  const queueScrollRef = useRef<ScrollView>(null);
  const queueAlignedRef = useRef(false);
  useEffect(() => { if (!showQueue) queueAlignedRef.current = false; }, [showQueue]);
  const [showGuestNotice, setShowGuestNotice] = useState(false); // 비회원 담기 안내 팝업
  const [showPlaylistPicker, setShowPlaylistPicker] = useState(false); // v3.193: 플레이리스트 담기 시트(회원)
  const [showReport, setShowReport] = useState(false);           // 신고 모달
  const user = useAuthStore((s) => s.user);
  // v3.232 K17(D2): 어린이 — 착장 구매 링크('자세히 보기') 숨김(착장 사진·이름·위시 유지). 성인·age_group 없음 = false
  const isChild = useIsChild();
  const [position, setPosition] = useState(0);
  const [duration, setDuration] = useState(0);
  const [isSeeking, setIsSeeking] = useState(false);
  const [seekValue, setSeekValue] = useState(0);       // 드래그 중 슬라이더 위치(웹 리셋 방지)
  const isSeekingRef = useRef(false);                  // 콜백 클로저 stale 방지(라이브 값)
  const durationWarnedRef = useRef<string | null>(null); // v3.192: duration 괴리 경고 1회 가드(트랙당)
  // v3.215 ⑥: 하단 상세 토글 튜토리얼 anchor ref — onLayout 시 등록, unmount 시 해제
  // (v3.207 ① player-add 등록은 스텝 교체로 제거 — 키는 registry에 주석 존치)
  const detailToggleRef = useRef<View>(null);
  useEffect(() => () => unregisterAnchor('player-detail-toggle'), []);
  const [mediaTab, setMediaTab] = useState<'song' | 'video' | 'mv'>('song');   // 노래/동영상/MV 전환
  // v3.371: MV는 소리를 끈 채 곡 재생 위치를 따라간다(곡 = 기준 시계) — 탭을 오가도 곡·가사가 끊기지 않게.
  const mvRef = useRef<any>(null);
  const songClockRef = useRef<{ ms: number; at: number }>({ ms: 0, at: 0 }); // 마지막 곡 위치와 그 시각
  const mvSeekingRef = useRef(false);
  const mvRateRef = useRef(1); // v3.392: 네이티브 MV 영상 속도(미세 따라잡기)
  const mvStalledRef = useRef(false); // v3.392: 곡 버퍼링으로 영상을 멈춰 둔 상태
  // v3.458 [MvSaver] 데이터가 느리면(곡 끊김·영상이 못 따라옴) 영상을 쉬고 커버+자막으로 — 곡이 먼저(대표 11-30 안드로이드·데이터)
  const [mvRest, setMvRest] = useState(false);
  const mvStrainRef = useRef<{ songStallAt: number; vidBufAt: number; hits: number[] }>({ songStallAt: 0, vidBufAt: 0, hits: [] });
  const mvLastSeekAtRef = useRef(0);
  const [lyricsTimeline, setLyricsTimeline] = useState<LyricSegment[]>([]);
  const [lyricsLoading, setLyricsLoading] = useState(false);
  const lyricsFetchedRef = useRef<string | null>(null);                 // timeline 조회한 트랙
  const [showDetails, setShowDetails] = useState(false);
  const [detailTab, setDetailTab] = useState<'lyrics' | 'prompt' | 'outfit' | 'comments'>('lyrics'); // v3.49: 상세정보 탭 제거 / v3.177: 댓글 탭 추가
  const [commentCount, setCommentCount] = useState<number | null>(null); // v3.177: 곡 댓글 수
  // v3.55: 착장 가로 레일 화살표 내비 — 스크롤 위치/크기를 추적해 좌우 화살표 노출 판단
  const outfitScrollRef = useRef<ScrollView>(null);
  const [outfitScroll, setOutfitScroll] = useState({ x: 0, contentW: 0, visibleW: 0 });
  const outfitScrollBy = (dir: 1 | -1) => {
    const next = Math.max(0, outfitScroll.x + dir * 190); // 카드(168)+간격 약 1장씩
    if (__DEV__) console.info('[PlayerScreen] 착장 레일 이동', { dir, next });
    outfitScrollRef.current?.scrollTo({ x: next, animated: true });
  };
  const [fullTrack, setFullTrack] = useState<TrackData | null>(null);
  const [genDetail, setGenDetail] = useState<any | null>(null); // 곡 생성 설정(내 곡만 조회 가능)
  const [ads, setAds] = useState<AdItem[]>([]);
  const impressionLoggedRef = useRef<Set<string>>(new Set());
  const soundRef = useRef<Audio.Sound | null>(null);
  // 🔑 [PlayerScreen] routeTrack 효과의 "최초 mount 실행"을 건너뛰기 위한 플래그.
  // 초기 로드는 아래 [] 효과의 loadAndPlay가 전담한다. 둘 다 createAsync({shouldPlay:true})
  // 하면 사운드가 2개 동시에 재생되어 하나가 고아가 되고, pause/미니플레이어 닫기가 안 먹힌다.
  const routeTrackInitRef = useRef(true);

  // route 전달 track은 차트/리스트의 축약 객체라 prompt/lyrics/bpm 등이 비어있을 수 있음
  // → full track을 따로 가져와 상세 화면에서 사용
  // store.track 구독 → prev/next로 곡 바뀌면 화면도 즉시 갱신 (navigation.replace 없이)
  const storeTrack = usePlayerStore((s) => s.track);
  const track: TrackData = fullTrack || storeTrack || routeTrack;

  // v3.237 B(요청 §8-7): 공유 링크로 들어온 곡(via:'share')을 재생 중일 때만 곡 정보 바로 아래 '나도 이런 곡 만들기' CTA.
  //  현재 곡 = store 곡 우선(다음/이전 곡으로 넘어가면 즉시 숨김). 일반 진입·웹 새로고침(track 파라미터 문자열) = 없음.
  const shareRouteTrackId = viaShare && routeTrack && typeof routeTrack === 'object' && routeTrack.id != null ? String(routeTrack.id) : '';
  const shareCurrentId = (storeTrack || track)?.id;
  const showShareCta = !!shareRouteTrackId && shareCurrentId != null && String(shareCurrentId) === shareRouteTrackId;
  const shareLinkId = normalizeShareId(route.params?.shareId);
  // v3.418 [CardQR] 명함 QR 진입 — CTA '내 이야기로 노래 만들기', 휴대폰 웹이면 누를 때 앱 설치(안드로이드 = 앱 있으면 실행)
  const fromCard = viaShare && route.params?.fromCard === true;
  // v3.465 [YouTubeLink] 유튜브 설명 링크(maidol.ai.kr/y/{id}) 진입 — 명함 스위치와 무관하게 휴대폰이면 설치 팝업(대표 12-09)
  const fromYoutube = viaShare && route.params?.fromYoutube === true;
  const cardStoreOs = (fromCard && CARD_QR_APP_INSTALL) || fromYoutube ? webMobileOs() : null; // v3.424: 명함 스위치 OFF = 웹앱에서 이어서
  const shareCtaLabel = fromCard || fromYoutube ? '내 이야기로 노래 만들기' : '나도 이런 곡 만들기';
  // v3.418c: 명함 QR(휴대폰 웹) — 재생 화면 15초 뒤 설치 팝업 1회. 다른 곡으로 넘어가 CTA 가 사라지면 취소
  // v3.465: 유튜브 진입 = 실제로 5초 들은 뒤(재생 중일 때만 시계가 감, 멈추면 취소·다시 재생하면 새로 5초)
  // v3.470: 유튜브 진입 = 들어오자마자 팝업(대표 12-14), [더 들을게요]·바깥 누름 = 그 손길로 바로 재생. 명함 QR = 5초 들은 뒤 그대로
  const shareListenRef = useRef<() => void>(() => {});
  const installNeedsPlaying = !fromYoutube && fromCard; // v3.467: 명함은 실제로 5초 들은 뒤
  useEffect(() => {
    if (!cardStoreOs || !showShareCta || cardInstallAutoShown) return;
    if (installNeedsPlaying && !isPlaying) return;
    const t = setTimeout(() => {
      if (cardInstallAutoShown) return;
      cardInstallAutoShown = true;
      showCardInstallPopup('auto', shareRouteTrackId, fromCard, fromYoutube, fromYoutube ? () => shareListenRef.current() : undefined);
    }, fromYoutube ? YOUTUBE_INSTALL_AUTO_MS : INSTALL_AUTO_MS);
    return () => clearTimeout(t);
  }, [cardStoreOs, showShareCta, shareRouteTrackId, installNeedsPlaying, isPlaying, fromCard, fromYoutube]);
  const handleShareCta = () => {
    if (cardStoreOs) { showCardInstallPopup('cta', shareRouteTrackId, fromCard, fromYoutube); return; } // v3.418c 명함 QR·v3.465 유튜브(휴대폰) = 설치 팝업
    const loggedIn = !!user;
    const dest = loggedIn ? 'studio' : 'signup';
    console.info(`[ShareCTA] tap dest=${dest}`, { id: shareRouteTrackId, s: shareLinkId || null });
    try {
      // 측정(개인정보 없음): 곡 id·공유 id·목적지·로그인 여부만
      const props: Record<string, string | number | boolean> = { dest, track_id: shareRouteTrackId, logged_in: loggedIn };
      if (shareLinkId) props.share_id = shareLinkId;
      if (fromCard) props.card = true;
      trackEvent('share_cta_tap', props);
    } catch (err: any) {
      console.error('[ShareCTA] share_cta_tap 기록 실패', { message: err?.message });
    }
    try {
      // v3.256 [MakeLike]: 목적지 배선을 utils/makeLike 공용으로 이동(동작 불변 — 회원 popTo Map·비회원 가입 직행)
      navigateShareCtaDestination(navigation, loggedIn);
    } catch (err: any) {
      console.error('[ShareCTA] 이동 실패', { dest, message: err?.message });
    }
  };

  // 본인 곡이면 신고 버튼을 숨긴다 (MAIDOL 규칙과 동일)
  const isMyTrack = !!user && !!track?.uploader_id && String(track.uploader_id) === String(user.id);

  // v3.473 [StoryPrivate] 제작 노트 '이야기' 나만 보기(오리쟁이 12-12 제안, 대표 12-14 — 플레이어·곡 관리 둘 다).
  // 서버가 남에게는 이야기를 빼고 보내므로, 여기서는 주인 스위치와 남에게 보일 안내만 그린다.
  const storyPrivate = !!(track as any)?.story_private;
  const [storyBusy, setStoryBusy] = useState(false);
  const toggleStoryPrivate = async (next: boolean) => {
    if (!track?.id || storyBusy) return;
    setStoryBusy(true);
    console.info('[StoryPrivate] toggle', { trackId: String(track.id), next });
    try {
      const res = await api.put(`/tracks/${track.id}`, { story_private: next });
      const saved = res?.data || {};
      setFullTrack((prev) => (prev ? ({ ...prev, story_private: next, prompt: saved.prompt ?? prev.prompt } as any) : prev));
      showAlert(next ? '이야기를 나만 보기로 했어요' : '이야기를 다시 공개했어요',
        next ? '다른 사람에게는 이야기가 보이지 않아요. 장르·스타일 같은 정보는 그대로 보여요.' : '이제 다른 사람도 이 곡의 이야기를 볼 수 있어요.');
    } catch (err: any) {
      console.warn('[StoryPrivate] toggle failed', { trackId: String(track.id), status: err?.response?.status });
      showAlert('바꾸지 못했어요', err?.response?.data?.error || '잠시 후 다시 해 주세요.');
    } finally {
      setStoryBusy(false);
    }
  };

  // v3.174: 착장 카드 위시리스트 (웹 CharacterCoverCard 패리티)
  const wished = useWishlistStore((s) => s.wished);
  const wishBusy = useWishlistStore((s) => s.busy);
  // v3.238 A3: 스타일링 탭 표시 분기(서버 styling_visible=false → 착장 목록 대신 안내). 구서버 = 현행
  const stylingView = resolveStylingView({
    loaded: fullTrack !== null,
    stylingVisible: track?.styling_visible,
    stylingReason: track?.styling_reason,
    itemCount: track?.cover_character?.used_items?.length ?? 0,
    isMyTrack,
  });
  const outfitIdsKey = stylingView.kind === 'items'
    ? (track?.cover_character?.used_items || []).map((it: any) => it?.id).filter(Boolean).join(',')
    : '';
  const stylingHiddenReason = stylingView.kind === 'hidden' ? stylingView.reason : null;
  useEffect(() => {
    if (!__DEV__ || !showDetails || detailTab !== 'outfit' || !stylingHiddenReason) return;
    console.info(`[PlayerStyling] hidden reason=${stylingHiddenReason} track=${track?.id ?? ''}`);
  }, [showDetails, detailTab, stylingHiddenReason, track?.id]);
  useEffect(() => {
    // 착장 탭 열람 + 로그인 상태에서만 일괄 조회 (sample_/미로그인은 store가 스킵·무해)
    if (!showDetails || detailTab !== 'outfit' || !user || !outfitIdsKey) return;
    if (__DEV__) console.info('[PlayerScreen] 착장 위시 sync', { count: outfitIdsKey.split(',').length });
    useWishlistStore.getState().sync(outfitIdsKey.split(','));
  }, [showDetails, detailTab, user, outfitIdsKey]);
  const handleOutfitWish = (item: { id?: string }) => {
    if (!item?.id) return;
    if (!user) {
      showAlert('알림', '로그인 후 이용할 수 있습니다.');
      return;
    }
    if (__DEV__) console.info('[PlayerScreen] 착장 위시 toggle', { id: item.id, trackId: track?.id });
    useWishlistStore.getState().toggle(item.id, track?.id ? String(track.id) : undefined);
  };

  // v3.178: 댓글 수 선조회 — 액션 버튼·탭 배지가 상세 열기 전에도 보이도록 (곡 바뀌면 재조회)
  const trackIdForComments = track?.id ? String(track.id) : '';

  // v3.193: 좋아요 = 전역 likesStore 구독(차트/검색 ⋮와 상태 공유) — 로컬 state 제거
  const isLiked = useLikesStore((s) => !!s.liked[trackIdForComments]);
  useEffect(() => {
    // 곡 진입/전환 시 서버 좋아요 여부 동기화 (착장 위시 sync와 같은 로그인 가드 패턴)
    if (!trackIdForComments || !user) return;
    useLikesStore.getState().sync([trackIdForComments]);
  }, [trackIdForComments, user]);
  const handleToggleLike = () => {
    if (!trackIdForComments) return;
    if (!user) {
      showAlert('알림', '로그인 후 이용할 수 있습니다.');
      return;
    }
    if (__DEV__) console.info('[PlayerScreen] toggle like', { trackId: trackIdForComments });
    // 낙관적 토글+실패 롤백은 store가 담당
    useLikesStore.getState().toggle(trackIdForComments).catch((err: any) => {
      console.error('[PlayerScreen] toggle like 실패', { message: err?.message });
    });
  };
  useEffect(() => {
    if (!trackIdForComments) { setCommentCount(null); return; }
    let alive = true;
    (async () => {
      try {
        const res = await api.get(`/tracks/${trackIdForComments}/comments`, { params: { page: 1, limit: 1 } });
        if (alive) setCommentCount(res.data?.pagination?.total ?? 0);
      } catch (err: any) {
        if (__DEV__) console.warn('[PlayerScreen] 댓글 수 조회 실패', { status: err?.response?.status });
      }
    })();
    return () => { alive = false; };
  }, [trackIdForComments]);

  // v3.274 [39]③: 곡 댓글 알림 경유(openComments 파라미터) — 진입 시 댓글 탭 자동 오픈.
  // 같은 Player 재사용 진입도 param 변화로 재실행되도록 값 자체를 deps 로 둔다.
  const openCommentsParam = route.params?.openComments;
  // v3.331 [SocialAgeGate]: iOS 13세 미만(어린이 계정·Apple 나이대)은 곡 댓글(소셜) 숨김 — 확인 중에도 숨김
  const socialGate = useSocialAgeGate();
  const commentsHidden = socialGate.blocked || socialGate.checking;
  useEffect(() => { void ensureDeclaredAgeChecked(); }, []);
  useEffect(() => {
    if (commentsHidden && detailTab === 'comments') setDetailTab('lyrics');
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [commentsHidden]);
  useEffect(() => {
    if (openCommentsParam && !commentsHidden) {
      setDetailTab('comments');
      setShowDetails(true);
    }
  }, [openCommentsParam, trackIdForComments, commentsHidden]);

  // v3.386: 광고주 사이트 '내 옷이 나온 곡' 링크(`?track=…&view=outfit`) → 상세를 착장 탭으로 연다
  const openOutfitParam = route.params?.openOutfit;
  useEffect(() => {
    if (!openOutfitParam) return;
    if (__DEV__) console.info('[PlayerScreen] openOutfit(링크 진입)', { trackId: trackIdForComments });
    setDetailTab('outfit');
    setShowDetails(true);
  }, [openOutfitParam, trackIdForComments]);

  // v3.178(대표): 댓글 액션 → 하단 상세토글을 댓글 탭으로 연다(미니플레이어 축소 형태)
  const openComments = () => {
    if (__DEV__) console.info('[PlayerScreen] openComments', { trackId: trackIdForComments });
    setDetailTab('comments');
    setShowDetails(true);
  };

  // 프롬프트 탭에 보여줄 파라미터 — 트랙 필드 + (내 곡이면) 생성 설정(genDetail)을 합친다.
  // 값이 없는 항목은 아예 노출하지 않는다(빈 '-' 나열 방지).
  const promptParams = (() => {
    // v193: 트랙 응답에 동봉되는 generation_params(공개) 우선, 내 곡이면 genDetail로 보강
    const gp: any = (track as any)?.generation_params || {};
    const g: any = { ...gp, ...(genDetail || {}) };
    const t: any = track || {};
    const join = (v: any) => Array.isArray(v) ? v.join(', ') : v;
    const secs = t.duration_sec ? `${Math.floor(t.duration_sec / 60)}:${String(t.duration_sec % 60).padStart(2, '0')}` : null;
    const rows: { label: string; value: any }[] = [
      { label: '장르', value: join(t.genre) },
      { label: '분위기', value: join(t.mood) },
      { label: '보컬', value: join(g.vocal) },
      { label: '스타일', value: join(g.style) },
      { label: '악기', value: join(g.instruments) },
      { label: '참조 스타일', value: g.reference_style },
      { label: '제외 스타일', value: join(g.negative_tags) },
      { label: '스타일 강도', value: g.style_weight },
      { label: '실험성', value: g.weirdness },
      { label: '오디오 영향도', value: g.audio_weight },
      { label: '페르소나', value: g.persona_model },
      { label: 'BPM', value: t.bpm ?? g.bpm },
      // v3.246 T4: v3.244 박자분석 중지로 신곡 tempo=null → 작곡 설정 BPM 폴백(CEO 지시).
      // 표시는 기존과 동일한 정수 반올림. 둘 다 없으면 null=행 숨김(기존 동작).
      { label: '템포', value: resolveTempoDisplay(t.tempo, t.bpm ?? g.bpm) },
      { label: '키', value: t.key ?? g.key },
      { label: '언어', value: t.language },
      { label: 'AI 모델', value: t.ai_model },
      { label: '길이', value: secs },
      { label: '태그', value: t.tags?.length ? t.tags.join(', ') : null },
      // v3.156(대표): 재생 수·좋아요·다운로드는 곡 "생성 파라미터"가 아니라 통계 — 프롬프트 탭에서 제외
    ];
    return rows
      .filter((r) => r.value !== null && r.value !== undefined && r.value !== '' && !(Array.isArray(r.value) && !r.value.length))
      .map((r) => ({ label: r.label, value: String(r.value) }));
  })();

  // v3.156: 프롬프트 텍스트(발매 시 저장된 "라벨: 값" 요약)에서 핵심 파라미터 칩과
  // 중복되는 줄을 제거 — 추가로 작성한 내용(칩에 없는 항목·자유 서술)만 남긴다.
  const promptExtraText = (() => {
    const p = (track?.prompt || '').trim();
    if (!p) return '';
    const LABEL_TO_CHIP: Record<string, string> = {
      '장르': '장르', '분위기': '분위기', '템포': '템포', '스타일': '스타일', '보컬': '보컬',
      'BPM': 'BPM', '키': '키', '레퍼런스 스타일': '참조 스타일', '네거티브 태그': '제외 스타일',
      'Persona Model': '페르소나',
    };
    const chipLabels = new Set(promptParams.map((x) => x.label));
    return p
      .split('\n')
      .filter((line) => {
        const m = line.match(/^\s*([^:]{1,20}):\s*(.+)$/);
        if (!m) return line.trim().length > 0; // 자유 서술은 유지
        const mapped = LABEL_TO_CHIP[m[1].trim()];
        return !(mapped && chipLabels.has(mapped)); // 칩과 중복되는 라벨 줄만 제거
      })
      .join('\n')
      .trim();
  })();

  // v3.156(대표): 가사의 [Verse]/[Chorus] 같은 섹션 마커 줄은 표시에서 숨긴다 (원본 데이터는 유지)
  // v3.306: 듀엣 파트 [Female]/[Male]/[Both]·=== 구분선까지 숨김(공용 utils/lyricsDisplay)
  const stripLyricMarkers = (s: string): string => cleanLyricsForDisplay(s);

  const getCoverUri = (): string | null => trackCoverUri(track);

  // v3.229 [PlayRecord]: 70% 재생 기록(별 +1)은 이 화면에서 호출하지 않는다 — 아래 콜백이 쓰는
  // store.position/duration을 services/playback.ts의 전역 store 구독 단일 지점이 판정(재생 세션당 1회,
  // 플레이어 열림/닫힘·미니·피드 재생 무관). 이 화면은 곡 끝(didJustFinish) 세션 종료 표식만 남긴다.

  const onPlaybackStatusUpdate = (status: any) => {
    if (status.isLoaded) {
      noteAutoAdvanceProgress(status); // v3.225: 새 곡 재생 진척 — 자동 건너뛰기 표식 해제
      // isSeekingRef(live) — 드래그 중엔 재생바를 status로 덮어쓰지 않음
      if (!isSeekingRef.current) {
        setPosition(status.positionMillis);
        playerStore.setPosition(status.positionMillis);
      }
      // v3.192: duration 방어 보정 — Xing 헤더 없는 VBR MP3는 엔진이 durationMillis를 짧게 오판
      // (냥냥냥: 실제 158s → 91s 보고). 실측 우선: 엔진값·현재 위치·API duration_sec 중 최대값 사용.
      // position이 엉터리 duration을 넘어서면 슬라이더 max·총시간 라벨이 실시간 확장(조기 고정 방지).
      // 의도적으로 래칫(단조 확장) 아님: seek 되감기 시 총시간이 원래 추정치로 수축할 수 있으나,
      // 래칫 방식은 곡 전환 시 이전 곡 duration이 새는 회귀 위험이 있어 단발 max를 택함.
      const liveTrack = usePlayerStore.getState().track as TrackData | null; // 콜백 클로저 stale 방지
      const apiDurationMs = (liveTrack?.duration_sec ?? track?.duration_sec ?? 0) * 1000;
      const engineDurationMs = status.durationMillis ?? 0;
      const effectiveDuration = Math.max(engineDurationMs, status.positionMillis ?? 0, apiDurationMs);
      if (__DEV__ && effectiveDuration - engineDurationMs >= 5000) {
        const tid = liveTrack?.id ?? track?.id;
        if (tid && durationWarnedRef.current !== tid) {
          durationWarnedRef.current = tid;
          console.warn('[PlayerScreen] duration mismatch', {
            trackId: tid,
            apiSec: liveTrack?.duration_sec ?? track?.duration_sec ?? 0,
            engineMs: engineDurationMs,
            positionMs: status.positionMillis ?? 0,
          });
        }
      }
      setDuration(effectiveDuration);
      playerStore.setDuration(effectiveDuration);
      setIsPlaying(status.isPlaying);
      playerStore.setIsPlaying(status.isPlaying);
      // v3.229 [PlayRecord]: 70% 재생 기록은 위 store.setPosition/setDuration을 전역 구독(playback.ts)이 판정
      // v3.197: 종료 임박(20초 전/85%) — 다음 곡 프리로드(셔플 인덱스 핀, 공용 모듈·네이티브 한정)
      maybePreloadNext(liveTrack ?? track, status.positionMillis ?? 0, effectiveDuration);
      if (status.didJustFinish) {
        // v3.229 [PlayRecord]: 곡 끝 — 재생 세션 종료(store.track 전환 전에 현재 곡 기준으로 닫는다)
        endPlaySession((liveTrack ?? track)?.id, 'Player');
        // 재생 완료 EXP — 내 아티스트 +1
        useArtistStore.getState().addExp(1, 'play');
        // 셔플/반복 모드 반영한 다음 인덱스
        const store = usePlayerStore.getState();
        // v3.197: 프리로드 스왑 우선 — 종료 시점 네트워크 의존 제거(BT/화면꺼짐 전환 실패 완화).
        // 셔플 인덱스는 프리로드 시점에 핀됨(consumePreloaded 내부 검증) — 여기서 getNextIndex 재호출 금지.
        const pre = consumePreloaded();
        if (pre) {
          console.warn('[BTDebug] didJustFinish', { src: 'Player', trackId: (liveTrack ?? track)?.id, nextIdx: pre.index, appState: AppState.currentState, preloadHit: true });
          store.playTrackAtIndex(pre.index);
          (async () => {
            try {
              const old = soundRef.current;
              pre.sound.setOnPlaybackStatusUpdate(onPlaybackStatusUpdate);
              await pre.sound.playAsync();
              soundRef.current = pre.sound;
              store.setSound(pre.sound);
              store.setTrack(pre.track);
              store.setIsPlaying(true);
              if (store.isPlayerScreenOpen) {
                setSound(pre.sound);
                setIsPlaying(true);
                setPosition(0);
              }
              console.warn('[BTDebug] preload swap ok', { src: 'Player', trackId: pre.track?.id });
              if (old && old !== pre.sound) await old.unloadAsync().catch(() => {});
            } catch (err: any) {
              console.warn('[BTDebug] preload swap fail → network fallback', { src: 'Player', trackId: pre.track?.id, message: err?.message });
              try { await pre.sound.unloadAsync(); } catch {}
              await advanceViaNetwork(pre.track);
            }
          })();
        } else {
          const nextIdx = store.getNextAutoIndex(); // v3.271 [InstSkip] — 자동 진행은 Inst 건너뜀
          console.warn('[BTDebug] didJustFinish', { src: 'Player', trackId: (liveTrack ?? track)?.id, nextIdx, appState: AppState.currentState, preloadHit: false });
          if (nextIdx >= 0 && store.queue[nextIdx]) {
            const nextTrack = store.queue[nextIdx];
            store.playTrackAtIndex(nextIdx);
            // 큰 화면이든 미니든 sound 직접 교체 → 슬라이드 애니메이션 없이 곡만 전환
            (async () => { await advanceViaNetwork(nextTrack); })();
          } else {
            setIsPlaying(false);
            setPosition(0);
            playerStore.setIsPlaying(false);
            // v3.99: 큐 소진(반복 off) — 관련곡 자동 이어듣기.
            // PlayerScreen은 자체 사운드/콜백을 관리하므로 로더를 주입해 이 화면의
            // onPlaybackStatusUpdate로 재생을 잇는다(스토어 기본 로더를 쓰면 재생바가 멈춤).
            autoContinueWithRelated(async (nextTrack) => {
              // v3.197: 실패 시 참조/상태 정리 — 죽은 객체 방치 금지(재생버튼 1탭 복구가 받아준다)
              markAutoAdvance(nextTrack); // v3.225: 관련곡 이어듣기 = 자동 진행
              try {
                if (soundRef.current) {
                  await soundRef.current.unloadAsync().catch(() => {});
                }
                const audioUrl = await getAudioUri(nextTrack.id);
                const { sound: newSound } = await createTrackSound(
                  { uri: audioUrl },
                  { shouldPlay: true },
                  onPlaybackStatusUpdate,
                );
                soundRef.current = newSound;
                const liveStore = usePlayerStore.getState();
                liveStore.setSound(newSound);
                liveStore.setTrack(nextTrack);
                liveStore.setIsPlaying(true);
                if (liveStore.isPlayerScreenOpen) {
                  setSound(newSound);
                  setIsPlaying(true);
                  setPosition(0);
                }
              } catch (err: any) {
                console.warn('[BTDebug] related load fail', { src: 'Player', trackId: nextTrack?.id, message: err?.message, appState: AppState.currentState });
                soundRef.current = null;
                const liveStore = usePlayerStore.getState();
                liveStore.setSound(null);
                liveStore.setIsPlaying(false);
                setIsPlaying(false);
                // v3.225: 자동 진행 로드 실패(네이티브) — 재생 불가 곡 건너뛰기(상한·네트워크 단절 시 위 정지 유지)
                void skipUnplayableOnAutoAdvance(nextTrack, advanceViaNetwork);
              }
            });
          }
        }
      }
    } else if (status.error) {
      // v3.197: 미디어 에러 상태({isLoaded:false, error}) — 무음 방치 제거(UI 일시정지 정합화) + 원격 계측.
      // 자동 재재생은 하지 않음 — 견고화된 재생버튼 1탭이 복구 경로.
      console.warn('[BTDebug] sound error', { src: 'Player', trackId: usePlayerStore.getState().track?.id, error: String(status.error), retrying: !!status.retrying });
      // v3.275: 웹 재시도 중(retrying)이면 정지 표시 금지 — 순간 단절은 element 재시도 루프가 복구한다
      if (!status.retrying) {
        setIsPlaying(false);
        playerStore.setIsPlaying(false);
      }
      // v3.225: 자동 진행 중 곡의 실패(웹 ended-swap/advanceViaNetwork 404 → MediaError)만 건너뛰기
      void skipUnplayableOnAutoAdvance(usePlayerStore.getState().track, advanceViaNetwork, { retrying: !!status.retrying });
    }
  };

  // v3.197: didJustFinish 네트워크 전환(기존 v3.99 경로) — 프리로드 미스/스왑 실패 폴백 공용.
  // 호출 전 playTrackAtIndex는 완료된 상태여야 한다.
  // v3.225: 자동 진행 전용 로더 — 표식을 달고, 로드 실패 시 재생 불가 곡 건너뛰기에도 재사용된다.
  const advanceViaNetwork = async (nextTrack: TrackData) => {
    if (NATIVE_QUEUE_ENGINE) { await engineLoad(nextTrack, { auto: true }); return; } // v3.392
    const store = usePlayerStore.getState();
    markAutoAdvance(nextTrack);
    try {
      if (soundRef.current) {
        await soundRef.current.unloadAsync().catch(() => {});
      }
      const audioUrl = await getAudioUri(nextTrack.id);
      const { sound: newSound } = await createTrackSound(
        { uri: audioUrl },
        { shouldPlay: true },
        onPlaybackStatusUpdate,
      );
      soundRef.current = newSound;
      store.setSound(newSound);
      store.setTrack(nextTrack);
      store.setIsPlaying(true);
      if (store.isPlayerScreenOpen) {
        setSound(newSound);
        setIsPlaying(true);
        setPosition(0);
      }
    } catch (err: any) {
      // v3.197: 실패 시 죽은 참조 정리 — 재생버튼 1탭 복구(견고화 토글)가 받아준다
      console.warn('[BTDebug] transition fail', { src: 'Player', trackId: nextTrack?.id, message: err?.message, appState: AppState.currentState });
      soundRef.current = null;
      store.setSound(null);
      store.setIsPlaying(false);
      setIsPlaying(false);
      // v3.225: 네이티브 로드 실패 — 재생 불가 곡 건너뛰기(상한·네트워크 단절 시 위 정지 유지)
      void skipUnplayableOnAutoAdvance(nextTrack, advanceViaNetwork);
    }
  };

  // 오디오 소스 결정. 웹: Range(206) 지원 presigned URL(/tracks/stream) → 실제 seek 가능.
  //            네이티브: stream-proxy(버퍼링으로 seek 정상, presigned 호스트 도달성 회피).
  const getAudioUri = async (id: string): Promise<string> => {
    // v3.345: 미발매(비공개) 곡은 ?token= — 크루 플리 미발매곡의 멤버 재생(네이티브·웹 폴백)
    const qt = usePlayerStore.getState().queue.find((q: any) => String(q?.id) === String(id))
      || (String((track as any)?.id) === String(id) ? track : null);
    const proxy = streamProxyUrl({ ...(qt || {}), id } as any);
    if (Platform.OS !== 'web') return proxy;
    try {
      const res = await api.get(`/tracks/stream/${id}`);
      const url = res.data?.stream_url;
      if (__DEV__) console.info('[PlayerScreen] web audio = presigned(stream)', { ok: !!url });
      return url || proxy;
    } catch (err: any) {
      console.error('[PlayerScreen] stream presigned 실패 → proxy 폴백', { status: err?.response?.status });
      return proxy;
    }
  };

  // v3.392 [NativePlayer]: 안드로이드 엔진 경로 — 공용 loadAndPlayTrack(플레이어 1개 안에서 곡 교체)로 재생하고
  // 이 화면 진행바는 엔진 Sound 에 콜백만 붙인다(곡 끝·차/잠금화면 다음·이전은 네이티브가 처리 → didJustFinish 없음).
  // 종전 자체 로더는 '다음' 연타·전환 경합 때 이전 소리를 놓쳐 두 곡이 겹치고 닫아도 안 꺼졌다(대표 10-21 실측).
  const engineLoad = async (target: TrackData, opts?: { auto?: boolean }) => {
    const st = usePlayerStore.getState();
    if (String(st.track?.id ?? '') !== String(target.id)) st.setTrack(target);
    await loadAndPlayTrack(target, opts?.auto ? { auto: true } : undefined);
    const snd = usePlayerStore.getState().sound;
    soundRef.current = snd;
    if (snd) {
      snd.setOnPlaybackStatusUpdate(onPlaybackStatusUpdate);
      setSound(snd);
      setIsPlaying(true);
      setPosition(0);
    } else {
      setIsPlaying(false);
    }
  };

  const loadAndPlay = async (target: TrackData = track) => {
    if (!target?.id) return;
    if (NATIVE_QUEUE_ENGINE) { await engineLoad(target); return; } // v3.392
    const gen = beginPlaybackLoad(); // v3.402: 공용 재생과 같은 세대 — 더 새 재생이 시작되면 이 로드는 폐기
    discardPreloaded('player-load'); // v3.197: 새 재생 — 이전 곡 기준 핀 프리로드 폐기
    clearAutoAdvance(); // v3.225: 직접 재생 — 실패해도 자동 건너뛰기 없음(현행 정지·1탭 복구)
    try {
      if (soundRef.current) {
        await soundRef.current.unloadAsync();
      }

      // Use proxy endpoint that streams audio directly through the backend
      // This avoids MinIO presigned URL host mismatch (localhost vs IP)
      const audioUrl = await getAudioUri(target.id);
      if (__DEV__) console.info('[PlayerScreen] loadAndPlay', { id: target.id });

      // v3.57: 타 앱 오디오 중단(DoNotMix)·백그라운드 재생 — 공통 헬퍼
      await applyPlaybackAudioMode();

      // v3.217 ①(a): 팩토리 경유 — 네이티브는 기존 createAsync 그대로, 웹은 단일 element 재사용
      const { sound: newSound } = await createTrackSound(
        { uri: audioUrl },
        { shouldPlay: true },
        onPlaybackStatusUpdate
      );
      if (!isCurrentPlaybackLoad(gen)) {
        // v3.402: 로딩 중 미니 '다음'·닫기 등으로 더 새 재생/정지가 왔다 — 이 사운드는 버린다(두 곡 겹침 방지)
        console.warn('[PlayerScreen] 늦은 로드 폐기', { id: target.id });
        try { await newSound.unloadAsync(); } catch { /* 무시 */ }
        return;
      }
      soundRef.current = newSound;
      setSound(newSound);
      // 전역 playerStore에 저장 (미니 플레이어용)
      playerStore.setSound(newSound);
      playerStore.setTrack(target);
      playerStore.setIsPlaying(true);
      setIsPlaying(true);
      setPosition(0);
      // v3.57 → v3.216b F10 → v3.217 ①(a): 웹 미디어 세션 메타는 playback.ts의
      // store.track 변경 구독 단일 지점이 동기화(setTrack 선행) — 개별 호출 제거.
    } catch (err: any) {
      // v3.197: 실패 시 참조/상태 정리 + 원격 계측 — 재생버튼 1탭 복구가 받아준다
      console.warn('[BTDebug] load fail', { src: 'Player', trackId: target?.id, message: err?.message, appState: AppState.currentState });
      soundRef.current = null;
      playerStore.setSound(null);
      playerStore.setIsPlaying(false);
      setIsPlaying(false);
    }
  };

  // 풀 트랙 정보 조회 (prompt/lyrics/bpm 등 상세 필드 포함)
  // currentId 우선: 곡 전환 시 storeTrack.id로 fetch
  const currentId = storeTrack?.id || routeTrack?.id;
  useEffect(() => {
    if (!currentId) return;
    let cancelled = false;
    // 이전 곡의 fullTrack은 일단 비우고 다시 fetch
    setFullTrack(null);
    // 곡 전환 시 미디어탭/가사싱크 초기화
    setMediaTab('song');
    setLyricsTimeline([]);
    lyricsFetchedRef.current = null;
    (async () => {
      try {
        const res = await api.get(`/tracks/${currentId}`);
        if (!cancelled && res.data) {
          setFullTrack(res.data);
          // v3.179(검증픽스): 알림 등에서 id만 있는 스텁 트랙으로 진입한 경우 —
          // store에 스텁이 남아 미니플레이어 제목/커버가 비는 문제 → 풀 트랙으로 역주입
          const st = usePlayerStore.getState().track;
          if (st && String(st.id) === String(res.data.id) && !st.title) {
            if (__DEV__) console.info('[PlayerScreen] 스텁 트랙 → 풀 트랙 역주입', { id: res.data.id });
            usePlayerStore.getState().setTrack(res.data);
          } else {
            // v3.225: 제목은 있고 커버만 빠진 스냅샷(영속 큐 포함) — 재생 화면은 fullTrack으로 커버가
            // 보이지만 미니플레이어는 store.track을 그려 영구히 비었다. 커버 필드만 track·queue에 병합.
            // v3.248 B1(A-5): 병합 조건 확장 — 결손("커버가 아예 없음")만이 아니라 서버 커버 ≠ 스토어
            // 커버(교체 후 스테일)도 병합. patchTrackEverywhere가 큐·현재곡·계정 보관함(영속)까지
            // 일괄 반영하고 동일 값이면 no-op(참조 유지)라 무해.
            const cover = res.data.cover_image || res.data.cover_image_url;
            const rid = String(res.data.id);
            if (cover) {
              const n = usePlayerStore.getState().patchTrackEverywhere(rid, {
                cover_image: cover,
                cover_image_url: res.data.cover_image_url || cover,
              });
              if (n > 0 && __DEV__) console.info('[PlayerScreen] 커버 스냅샷 병합(결손·스테일)', { id: rid, n });
            }
          }
        }
      } catch (err) {
        console.warn('[Player] 풀 트랙 조회 실패:', err);
      }
    })();
    return () => { cancelled = true; };
  }, [currentId]);

  // v3.370→v3.371: MV 탭 — MV가 붙은 곡만. 곡은 그대로 재생(재생바·재생 버튼이 곡과 MV를 함께 조작),
  // MV 영상은 음소거로 곡 위치에 맞춰 따라간다(MV 소리 = 곡 소리, 0ms 정렬 실측).
  const hasMv = !!(fullTrack as any)?.music_video_url;
  useEffect(() => { songClockRef.current = { ms: position, at: Date.now() }; }, [position]);
  // 곡 위치는 수백 ms 간격으로만 갱신 — 재생 중이면 지난 시간만큼 앞으로 보정한 '지금' 위치
  // v3.374: 웹은 곡 <audio> 요소(expo-av Sound._key)의 실제 시간을 직접 읽는다 — 상태 콜백 지연(실측 0.19초)으로
  // 영상·자막이 늦던 문제. 네이티브는 기존 추정(마지막 위치 + 경과 시간).
  const webSongEl = (): HTMLMediaElement | null => {
    if (Platform.OS !== 'web') return null;
    // 웹 곡 재생은 단일 <audio> 재사용 계층(services/webAudioElement) — 그 요소가 곡의 실제 시계.
    // (예비: expo-av 기본 Sound 라면 _key 가 <audio>)
    const shared = webAudioEl();
    if (shared && shared.src) return shared;
    const snd: any = usePlayerStore.getState().sound || soundRef.current;
    const k = snd?._key;
    return k && typeof k.currentTime === 'number' ? (k as HTMLMediaElement) : null;
  };
  const songNowMs = () => {
    const el = webSongEl();
    if (el) return el.currentTime * 1000;
    // v3.392 [NativePlayer]: 안드로이드 엔진 — 네이티브가 보낸 위치 + 받은 뒤 경과(소리가 날 때만, 버퍼링 중엔 멈춤)
    if (NATIVE_QUEUE_ENGINE) {
      const ms = engineClockMs(String(usePlayerStore.getState().track?.id ?? ''));
      if (ms != null) return ms;
    }
    const c = songClockRef.current;
    return isPlaying ? c.ms + Math.min(2000, Date.now() - c.at) : c.ms;
  };
  const openMvTab = () => {
    console.info('[PlayerScreen] MV 탭 열기', { id: currentId, positionMs: songNowMs() });
    setMediaTab('mv');
    void loadLyricsTimeline('mv'); // v3.372: MV 자막
    void loadMvSubtitleFont();
  };

  // v3.372(대표): MV 자막 — 에스코어드림 5 Medium(500). 공식 배포 OTF 원본 그대로(라이선스: 수정 금지·재배포 가능,
  // 안내 assets/fonts/SCDream_LICENSE.png). MV 탭을 처음 열 때만 불러온다(곡 화면 첫 로딩 무영향).
  const [mvFontReady, setMvFontReady] = useState(false);
  const loadMvSubtitleFont = async () => {
    if (mvFontReady) return;
    try {
      await Font.loadAsync({ SCDream5: require('../assets/fonts/SCDream5.otf') });
      setMvFontReady(true);
    } catch (err: any) {
      console.error('[PlayerScreen] MV 자막 폰트 로드 실패(기본 글꼴로 표시)', { message: err?.message });
    }
  };
  // MV 실제 표시 영역 — 틀(가로 화면 끝까지 × 커버 높이) 안에서 원본 비율로 가운데
  const [mvFrameW, setMvFrameW] = useState(0);
  const [mvAspect, setMvAspect] = useState(16 / 9);
  // 현재 자막 줄 — 대표 지시서(10-15): start ≤ 지금 < end 인 줄 하나만, 확인은 requestAnimationFrame(곡 시계 보정값)으로.
  const [mvSubIdx, setMvSubIdx] = useState(-1);
  const subIdxAt = (sec: number) => {
    let lo = 0, hi = lyricsTimeline.length - 1, ans = -1;
    while (lo <= hi) {
      const mid = (lo + hi) >> 1;
      if (lyricsTimeline[mid].start <= sec) { ans = mid; lo = mid + 1; } else hi = mid - 1;
    }
    return ans >= 0 && sec < lyricsTimeline[ans].end ? ans : -1;
  };
  useEffect(() => {
    if (mediaTab !== 'mv' || lyricsTimeline.length === 0) { setMvSubIdx(-1); return; }
    let raf = 0;
    let last = -2;
    const tick = () => {
      const idx = subIdxAt(songNowMs() / 1000);
      if (idx !== last) { last = idx; setMvSubIdx(idx); }
      if (isPlaying) raf = requestAnimationFrame(tick);
    };
    tick();
    return () => { if (raf) cancelAnimationFrame(raf); };
    // position: 정지 중 재생바 이동도 반영
  }, [mediaTab, lyricsTimeline, isPlaying, isPlaying ? 0 : position]);
  const mvSubtitle = mvSubIdx >= 0 ? lyricsTimeline[mvSubIdx]?.text || '' : '';
  // v3.374: 웹 정밀 동기 — 매 프레임 영상 시간과 곡 시간을 비교해 0.3초 넘으면 바로 맞추고,
  // 20ms~0.3초는 영상 속도를 살짝 조절해 따라잡는다(점프 없이 입모양 맞춤).
  const mvFrameRef = useRef<any>(null);
  useEffect(() => {
    if (Platform.OS !== 'web' || mediaTab !== 'mv' || !isPlaying) return;
    let raf = 0;
    let lastLog = 0;
    const loop = () => {
      const a = webSongEl();
      const v: HTMLVideoElement | null = mvFrameRef.current?.querySelector?.('video') ?? null;
      // 이동(seek) 중에는 판단하지 않는다 — 이동이 끝나기 전에 다시 이동시키면 계속 뒤처짐(실측 왕복 -0.5초)
      // 곡 소리가 멈춤·버퍼링 중이면 영상도 기다린다(재개 직후 영상만 먼저 달려 나가던 문제), 곡이 다시 나오면 같이 출발
      if (a && v) {
        const audioRunning = !a.paused && a.readyState >= 3;
        if (!audioRunning && !v.paused) v.pause();
        else if (audioRunning && v.paused) void v.play().catch(() => {});
      }
      if (a && v && v.readyState >= 2 && !v.seeking && !a.paused) {
        const drift = v.currentTime - a.currentTime; // + = 영상이 앞섬
        if (Math.abs(drift) > 0.3) {
          v.currentTime = a.currentTime + 0.12; // 이동 지연만큼 살짝 앞에 — 남는 차이는 속도 조절이 마무리
          v.playbackRate = 1;
        } else if (Math.abs(drift) > 0.02) {
          v.playbackRate = Math.max(0.9, Math.min(1.1, 1 - drift * 0.5));
        } else if (v.playbackRate !== 1) {
          v.playbackRate = 1;
        }
        if (__DEV__ && Date.now() - lastLog > 2000) { lastLog = Date.now(); console.info('[PlayerScreen] MV 동기', { driftMs: Math.round(drift * 1000) }); }
      }
      raf = requestAnimationFrame(loop);
    };
    raf = requestAnimationFrame(loop);
    return () => cancelAnimationFrame(raf);
  }, [mediaTab, isPlaying]);

  // 곡 재생/정지 → MV 영상도 같이(웹은 shouldPlay 변경을 무시해 명령으로 직접 맞춘다)
  useEffect(() => {
    const v = mvRef.current;
    if (mediaTab !== 'mv' || !v) return;
    if (Platform.OS === 'web' && isPlaying) return; // 웹 재생 중은 프레임 동기 루프가 곡 소리에 맞춰 출발시킨다
    (isPlaying ? v.playAsync() : v.pauseAsync()).catch((err: any) =>
      console.warn('[PlayerScreen] MV 재생/정지 맞춤 실패', { isPlaying, message: err?.message }));
    if (isPlaying) void syncMvToSong('resume');
  }, [isPlaying, mediaTab]);

  // v3.392 [NativePlayer]: MV·가사 화면에서는 엔진 위치를 250ms 마다 받는다(평소 1초) — 곡 시계 오차 축소
  useEffect(() => {
    if (!NATIVE_QUEUE_ENGINE) return;
    const fast = mediaTab === 'mv' || mediaTab === 'video';
    void engineSetProgressInterval(fast ? 250 : 1000);
    return () => { void engineSetProgressInterval(1000); };
  }, [mediaTab]);

  // v3.458 [MvSaver] 곡이 바뀌면 영상 쉬기 해제(곡마다 다시 시도)
  useEffect(() => {
    setMvRest(false);
    mvStrainRef.current = { songStallAt: 0, vidBufAt: 0, hits: [] };
  }, [currentId]);
  // 1.5초 넘게 이어진 끊김(곡 버퍼링 or 곡은 나오는데 영상만 버퍼링)을 1번으로 센다 — 1분 안에 2번이면 영상을 쉰다.
  // 한 번에 4초 넘게 끊기면 바로 쉰다. 영상을 내리면(Video 해제) 받던 영상 데이터도 멈춰 곡이 데이터를 다 쓴다.
  const noteMvStrain = (kind: 'song' | 'video', stalled: boolean) => {
    const s = mvStrainRef.current;
    const key = kind === 'song' ? 'songStallAt' : 'vidBufAt';
    const now = Date.now();
    if (!stalled) { s[key] = 0; return; }
    if (!s[key]) { s[key] = now; return; }
    const lasted = now - s[key];
    if (lasted < 1500) return;
    if (lasted < 4000 && s.hits.some((t) => now - t < 3000)) return; // 같은 끊김을 두 번 세지 않음
    s.hits = [...s.hits.filter((t) => now - t < 60000), now];
    if (s.hits.length >= 2 || lasted >= 4000) {
      console.warn('[MvSaver] 데이터가 느려 MV 영상 쉬기', { kind, lastedMs: lasted, hits: s.hits.length, track: currentId });
      setMvRest(true);
    }
  };
  useEffect(() => {
    if (!NATIVE_QUEUE_ENGINE || mediaTab !== 'mv' || !hasMv || mvRest || !isPlaying) return undefined;
    const t = setInterval(() => noteMvStrain('song', engineSongStalled()), 500);
    return () => clearInterval(t);
  }, [mediaTab, hasMv, mvRest, isPlaying, currentId]);
  const resumeMvFromRest = () => {
    console.info('[MvSaver] 영상 다시 보기', { track: currentId });
    mvStrainRef.current = { songStallAt: 0, vidBufAt: 0, hits: [] };
    setMvRest(false);
  };
  // 폰(앱)은 가벼운 MV(480p·소리 없음)가 있으면 그걸로 — 웹은 원래 화질
  const mvUri: string | null = (Platform.OS !== 'web' && (fullTrack as any)?.music_video_url_light) || (fullTrack as any)?.music_video_url || null;

  const setMvRate = (rate: number) => {
    const v = mvRef.current;
    if (!v || Math.abs(mvRateRef.current - rate) < 0.01) return;
    mvRateRef.current = rate;
    v.setRateAsync(rate, false).catch(() => {});
  };

  // v3.392 [NativePlayer]: 네이티브 MV 따라가기 — 웹(v3.374) 수준으로: 곡이 버퍼링이면 영상도 기다렸다 같이 출발,
  // 0.3초 넘게 벌어지면 곡 위치(+0.12초)로 이동, 0.04~0.3초는 영상 속도 0.9~1.1배로 미세 조정(점프 없이 입모양 맞춤).
  // 종전: 500ms 마다 0.4초 넘으면 이동만, 버퍼링 무시(곡이 멈춰도 영상만 달려 나감).
  const followSongNative = (st: any) => {
    const v = mvRef.current;
    if (!v || mvSeekingRef.current) return;
    if (NATIVE_QUEUE_ENGINE && engineSongStalled()) {
      if (st.isPlaying) {
        mvStalledRef.current = true;
        v.pauseAsync().catch(() => {});
        console.warn('[NativePlayer] MV 대기 — 곡 버퍼링');
      }
      return;
    }
    if (mvStalledRef.current) {
      mvStalledRef.current = false;
      if (isPlaying) {
        v.playAsync().catch(() => {});
        void syncMvToSong('stall-resume');
      }
      return;
    }
    // v3.458 [MvSaver]: 곡은 나오는데 영상만 버퍼링 = 영상이 데이터를 못 따라옴 → 끊김으로 센다
    noteMvStrain('video', !!(isPlaying && st.isBuffering && !st.isPlaying));
    if (!st.isPlaying) return;
    const drift = (st.positionMillis ?? 0) - songNowMs(); // + = 영상이 앞섬
    if (Math.abs(drift) > 300) {
      setMvRate(1);
      // v3.458: 이동은 2초에 한 번까지 — 느린 데이터에서 계속 이동하면 매번 새로 받느라 더 늦어지던 문제
      if (Date.now() - mvLastSeekAtRef.current < 2000) return;
      mvLastSeekAtRef.current = Date.now();
      void syncMvToSong('drift');
    } else if (Math.abs(drift) > 40) {
      setMvRate(Math.max(0.9, Math.min(1.1, 1 - (drift / 1000) * 0.5)));
    } else {
      setMvRate(1);
    }
  };

  // 영상 위치가 곡과 벌어지면(탭 진입·재생바 이동·버퍼링) 곡 위치로 맞춘다
  const syncMvToSong = async (reason: string) => {
    const v = mvRef.current;
    if (!v || mvSeekingRef.current) return;
    mvSeekingRef.current = true;
    try {
      // v3.392: 재생 중이면 이동 지연만큼 살짝 앞에(웹과 같은 0.12초) — 남는 차이는 속도 조절이 마무리
      const target = songNowMs() + (Platform.OS !== 'web' && isPlaying ? 120 : 0);
      await v.setPositionAsync(target, { toleranceMillisBefore: 100, toleranceMillisAfter: 100 });
      if (__DEV__) console.info('[PlayerScreen] MV 위치 맞춤', { reason, positionMs: target });
    } catch (err: any) {
      console.warn('[PlayerScreen] MV 위치 맞춤 실패', { reason, message: err?.message });
    } finally {
      mvSeekingRef.current = false;
    }
  };

  // 동영상 탭 열기 — 가사 싱크(lyrics-timeline) 로드(트랙당 1회). v3.370: MV는 MV 탭으로 분리
  const openVideoTab = async () => {
    setMediaTab('video');
    await loadLyricsTimeline('video');
  };

  // 가사 싱크(lyrics-timeline) 로드(트랙당 1회) — 동영상 탭·MV 자막 공용
  const loadLyricsTimeline = async (via: 'video' | 'mv') => {
    const tid = usePlayerStore.getState().track?.id || currentId;
    if (!tid || lyricsFetchedRef.current === tid) return;
    lyricsFetchedRef.current = tid;
    setLyricsLoading(true);
    if (__DEV__) console.info('[PlayerScreen] lyrics-timeline 로드', { tid, via });
    try {
      const res = await api.get(`/tracks/${tid}/lyrics-timeline`);
      const segs = res.data?.has_timestamps ? (res.data?.segments || []) : [];
      // v3.156(대표): [Verse]/[Chorus] 같은 섹션 마커 세그먼트는 가사 싱크에서 숨김
      // v3.306: 싱크 가사도 [..]·=== 제거 후 빈 줄은 제외
      setLyricsTimeline(segs
        .map((s: LyricSegment) => ({ ...s, text: cleanLyricLine(s?.text || '') }))
        .filter((s: LyricSegment) => !!s.text));
    } catch (err: any) {
      console.error('[PlayerScreen] lyrics-timeline 실패', { status: err?.response?.status });
      setLyricsTimeline([]);
    } finally {
      setLyricsLoading(false);
    }
  };

  // 아티스트 광고 아이템 로드 + impression 기록
  useEffect(() => {
    const uploaderId = fullTrack?.uploader_id;
    if (!uploaderId) return;
    let cancelled = false;
    (async () => {
      try {
        // v3.275 [perf]: 곡이 바뀔 때마다 345KB 응답을 다시 받던 것 → 모듈 캐시 10분(진행 중 요청 공유)
        const all: AdItem[] = await getActiveAdsCached();
        const filtered = all.filter((a) => a.user_id === uploaderId);
        if (cancelled) return;
        setAds(filtered);
        // impression 기록 (중복 방지용 ref)
        for (const item of filtered) {
          if (!impressionLoggedRef.current.has(item.id)) {
            impressionLoggedRef.current.add(item.id);
            api.post(`/business/ads/${item.id}/impression`).catch(() => {});
          }
        }
      } catch (err) {
        console.warn('[Player] 광고 조회 실패:', err);
      }
    })();
    return () => { cancelled = true; };
  }, [fullTrack?.uploader_id]);

  // 곡 생성 시 선택한 프롬프트 설정값 — generations 문서에만 있는 값(보컬/스타일/실험성 등).
  // 소유자 전용 API라 남의 곡은 403 → 조용히 생략하고 트랙 필드만 보여준다.
  useEffect(() => {
    const gid = (fullTrack as any)?.generation_id;
    if (!gid) { setGenDetail(null); return; }
    // 소유자 전용 API — 남의 곡이면 요청 자체를 스킵 (403 + 전역 [API Error] 콘솔 노이즈 방지)
    const ownerId = (fullTrack as any)?.uploader_id;
    if (!user || !ownerId || String(ownerId) !== String(user.id)) { setGenDetail(null); return; }
    let alive = true;
    (async () => {
      if (__DEV__) console.info('[PlayerScreen] generation 상세 조회', { gid });
      try {
        const res = await api.get(`/generate/${gid}`);
        if (alive) setGenDetail(res.data?.generation ?? res.data ?? null);
      } catch (err: any) {
        if (alive) setGenDetail(null);
        if (__DEV__) console.info('[PlayerScreen] generation 조회 생략', { status: err?.response?.status });
      }
    })();
    return () => { alive = false; };
  }, [(fullTrack as any)?.generation_id]);


  const handleAdClick = async (item: AdItem) => {
    api.post(`/business/ads/${item.id}/click`).catch(() => {});
    if (item.link_url) {
      const url = item.link_url.startsWith('http') ? item.link_url : `https://${item.link_url}`;
      Linking.openURL(url).catch(() => showAlert('알림', '링크를 열 수 없어요'));
    }
  };

  const getAdImage = (item: AdItem): string | null => {
    if (!item.image_url) return null;
    if (item.image_url.startsWith('http')) return item.image_url;
    return `${BACKEND_BASE_URL}/api/business/items/image/${item.image_url.replace(/^\//, '')}`;
  };

  useEffect(() => {
    // 🔑 재생 대상 = 명시적으로 넘어온 routeTrack 우선(다른 곡이 재생 중이어도 클릭한 곡을 재생)
    const target: TrackData = routeTrack || storeTrack;
    // 미니 플레이어에서 "그 곡"이 이미 재생 중이면 기존 사운드 재사용
    if (playerStore.track?.id === target?.id && playerStore.sound) {
      soundRef.current = playerStore.sound;
      setSound(playerStore.sound);
      setIsPlaying(playerStore.isPlaying);
      setPosition(playerStore.position);
      setDuration(playerStore.duration);
      // 🔑 콜백 재설정 — 미니에서 넘어올 때 기존 콜백은 MiniPlayer 클로저라
      // PlayerScreen의 local position/duration state가 업데이트되지 않아 재생바가 멈춘 것처럼 보임
      playerStore.sound.setOnPlaybackStatusUpdate(onPlaybackStatusUpdate);
    } else {
      // 다른 곡(=클릭한 곡)이면 기존 사운드 정리 후 그 곡을 새로 로드+재생
      // v3.392: 엔진 Sound 는 정리(=정지)하지 않는다 — 같은 플레이어에서 곡만 바꾼다
      if (playerStore.sound && !isEngineSound(playerStore.sound)) {
        playerStore.sound.unloadAsync().catch(() => {});
      }
      loadAndPlay(target);
    }
    // Player 화면 열림 표시
    playerStore.setPlayerScreenOpen(true);
    return () => { playerStore.setPlayerScreenOpen(false); };
  }, []);

  // 🔑 PlayerScreen이 이미 mount 상태에서 다른 곡으로 navigate된 경우 (차트→Player 재진입)
  // routeTrack.id가 바뀌면 새 곡으로 sound 교체
  useEffect(() => {
    if (!routeTrack?.id) return;
    // 🔑 최초 mount 실행은 스킵 — 초기 로드는 위 [] 효과의 loadAndPlay가 담당.
    // (둘 다 createAsync 하면 사운드 2개 동시 재생 → 고아 사운드로 pause/닫기 불능)
    if (routeTrackInitRef.current) {
      routeTrackInitRef.current = false;
      if (__DEV__) console.info('[PlayerScreen] routeTrack effect 최초 실행 스킵(중복 사운드 방지)');
      return;
    }
    // routeTrack.id가 store.track.id와 다를 때만 교체
    const storeTrackId = usePlayerStore.getState().track?.id;
    if (routeTrack.id === storeTrackId) return;
    (async () => {
      try {
        if (NATIVE_QUEUE_ENGINE) { await engineLoad(routeTrack); return; } // v3.392
        if (soundRef.current) {
          await soundRef.current.unloadAsync().catch(() => {});
          soundRef.current = null;
        }
        const audioUrl = await getAudioUri(routeTrack.id);
        const { sound: newSound } = await createTrackSound(
          { uri: audioUrl },
          { shouldPlay: true },
          onPlaybackStatusUpdate,
        );
        soundRef.current = newSound;
        setSound(newSound);
        const store = usePlayerStore.getState();
        store.setSound(newSound);
        store.setTrack(routeTrack);
        store.setIsPlaying(true);
        setIsPlaying(true);
        setPosition(0);
      } catch (err) {
        console.warn('[Player] routeTrack 변경 시 재로드 실패:', err);
      }
    })();
  }, [routeTrack?.id]);

  // PlayerScreen 언마운트 시에도 콜백이 계속 store.position/isPlaying을 업데이트하도록
  // setOnPlaybackStatusUpdate는 위에서 설정된 상태를 유지 (MiniPlayer가 store 구독하므로 OK)

  // v3.197: 재생버튼 견고화 — getStatusAsync로 isLoaded 확인, 죽은/미로드 객체면
  // 현재 곡 재로드(loadAndPlay 내부에서 applyPlaybackAudioMode 재호출)로 복구.
  // 전환이 어떤 이유로 죽어도 "재생버튼 1탭"이 복구 경로가 된다.
  const togglePlayPause = async () => {
    try {
      const snd = soundRef.current;
      if (snd) {
        const st: any = await snd.getStatusAsync().catch(() => null);
        if (st?.isLoaded) {
          if (st.isPlaying) {
            await snd.pauseAsync();
          } else {
            await snd.playAsync();
          }
          return;
        }
      }
      // soundRef 부재/미로드/에러 — 현재 곡을 처음부터 재로드(복잡도 억제: position 복원 생략)
      console.warn('[BTDebug] play button recover', { src: 'Player', trackId: track?.id, hadSound: !!snd });
      await loadAndPlay(track);
    } catch (err: any) {
      console.warn('[BTDebug] toggle fail → reload', { src: 'Player', trackId: track?.id, message: err?.message });
      try { await loadAndPlay(track); } catch {}
    }
  };

  // 이전/다음 — 셔플/반복 모드 고려
  // navigation.replace 대신 sound만 직접 교체 → 슬라이드 애니메이션 없이 곡만 전환
  const switchToTrack = async (idx: number) => {
    const store = usePlayerStore.getState();
    const target = store.queue[idx];
    if (!target?.id) return;
    discardPreloaded('manual-skip'); // v3.197: 수동 스킵 — 핀된 프리로드 폐기(잘못된 곡 재생 방지)
    clearAutoAdvance(); // v3.225: 직접 스킵 — 실패해도 자동 건너뛰기 없음(현행 정지·1탭 복구)
    store.playTrackAtIndex(idx);
    if (NATIVE_QUEUE_ENGINE) { await engineLoad(target); return; } // v3.392
    try {
      if (soundRef.current) {
        await soundRef.current.unloadAsync().catch(() => {});
        soundRef.current = null;
      }
      const audioUrl = await getAudioUri(target.id);
      const { sound: newSound } = await createTrackSound(
        { uri: audioUrl },
        { shouldPlay: true },
        onPlaybackStatusUpdate,
      );
      soundRef.current = newSound;
      setSound(newSound);
      store.setSound(newSound);
      store.setTrack(target);
      store.setIsPlaying(true);
      setIsPlaying(true);
      setPosition(0);
    } catch (err: any) {
      // v3.197: 실패 시 죽은 참조 정리 — 재생버튼 1탭 복구가 받아준다
      console.warn('[BTDebug] switchToTrack fail', { src: 'Player', trackId: target?.id, message: err?.message });
      soundRef.current = null;
      store.setSound(null);
      store.setIsPlaying(false);
      setIsPlaying(false);
    }
  };

  const handlePrev = async () => {
    const idx = usePlayerStore.getState().getPrevIndex();
    if (idx >= 0) await switchToTrack(idx);
  };

  const handleNext = async () => {
    // v3.275: 수동 '다음'도 Inst 건너뛰기(getNextManualIndex). 건너뛸 곡이 없으면(큐 끝·남은 곡 전부 Inst)
    // 관련곡 이어듣기로 — 종전엔 큐 끝에서 '다음'이 무반응이었다.
    const idx = usePlayerStore.getState().getNextManualIndex();
    console.info('[PlayerScreen] 수동 다음', { idx });
    if (idx >= 0) { await switchToTrack(idx); return; }
    await autoContinueWithRelated(advanceViaNetwork);
  };

  const handleSeek = async (value: number) => {
    // 드래그 완료 지점부터 재생 — 낙관적으로 position 반영 후 실제 seek
    setPosition(value);
    playerStore.setPosition(value);
    isSeekingRef.current = false;
    setIsSeeking(false);
    if (__DEV__) console.info('[PlayerScreen] seek', { ms: Math.round(value) });
    try {
      if (soundRef.current) await soundRef.current.setPositionAsync(value);
    } catch (err: any) {
      console.error('[PlayerScreen] seek 실패', { message: err?.message });
    }
  };

  const handleSlidingStart = () => {
    isSeekingRef.current = true;
    setSeekValue(position);
    setIsSeeking(true);
  };

  // '담기' = 지금 곡을 내 재생목록(큐)에 담기. 회원 전용 아님 —
  // 비회원 첫 담기 때만 안내 팝업(로그인 / 계속 담기)을 띄운다.
  const addCurrentToQueue = () => {
    if (!track) return;
    const ok = playerStore.addToQueue(track);
    if (__DEV__) console.info('[PlayerScreen] 담기 → addToQueue', { id: track?.id, ok });
    showAlert(ok ? '재생목록 추가' : '알림', ok ? '재생목록에 추가되었어요.' : '이미 재생목록에 있어요.');
  };

  // v3.193: 담기 = 회원이면 플레이리스트 담기 시트(공용 PlaylistPickerSheet), 비회원은 기존 큐 담기 폴백 유지
  const handleAddToPlaylist = () => {
    if (user) {
      if (!track?.id) return;
      if (__DEV__) console.info('[PlayerScreen] open playlist picker', { trackId: String(track.id) });
      setShowPlaylistPicker(true);
      return;
    }
    if (!playerStore.guestNoticeAck) {
      if (__DEV__) console.info('[PlayerScreen] 비회원 담기 → 안내 팝업');
      setShowGuestNotice(true);
      return;
    }
    addCurrentToQueue();
  };

  const coverUri = getCoverUri();

  // v3.235 B6: 링크 진입 + 웹 자동재생 차단 → 전면 '탭해서 듣기'. 탭 1회로 닫힘(재생이 또 거부돼도
  // 일반 재생 버튼으로 복구 가능 — 오버레이에 갇히지 않게).
  const showShareTapOverlay = Platform.OS === 'web' && viaShare && autoplayBlocked && !tapOverlayDismissed;
  useEffect(() => {
    if (showShareTapOverlay) console.info('[TrackLink] autoplay-blocked', { id: track?.id ? String(track.id) : null });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [showShareTapOverlay]);
  const handleShareTapPlay = () => {
    // 제스처 안 동기 play() — 이 앞에 await 금지(iOS 사파리 사용자 활성화 요건)
    const called = resumeWebPlaybackFromGesture();
    setTapOverlayDismissed(true);
    console.info('[TrackLink] gesture-play', { id: track?.id ? String(track.id) : null, called });
    if (!called) loadAndPlay(track); // element/src 없음(비정상) — 일반 로드로 복구
  };
  // v3.470 유튜브 설치 팝업 [더 들을게요]·바깥 누름 → 같은 손길로 재생(이미 재생 중이면 그대로)
  shareListenRef.current = () => {
    if (Platform.OS !== 'web') return;
    if (usePlayerStore.getState().isPlaying) { setTapOverlayDismissed(true); return; }
    handleShareTapPlay();
  };

  // v3.161b(대표 확정): 커버 = 음악재생바(슬라이더)와 같은 가로폭(winW-48)의 정사각.
  // 세로 여백 압축으로 확보한 공간 기준, 화면이 그래도 작으면 정사각을 줄여 토글 보존.
  const { width: winW, height: winRawH } = useWindowDimensions();
  // v3.398→v3.399 [iOS]: 위·아래 안전 여백(insets)을 뺀 실제 높이로 계산 — 창 높이 그대로면 작은 아이폰(6s·SE·8, 667pt)에서
  //  아래 '가사·제작 노트·스타일링' 토글이 화면 밖으로 밀렸다(대표 실기기 10-22). iOS 플레이어는 v3.399 부터 시트가 아닌 전체 화면.
  const winH = Platform.OS === 'ios' ? winRawH - insets.top - insets.bottom : winRawH;
  // v3.237 B: 공유 CTA 행(높이 32 + 위 여백 8)이 보일 때만 예약분에 더한다 — 작은 화면에서 컨트롤·액션 행 밀림 방지.
  //  CTA 표시 중엔 하한 180→140: 하한이 걸리는 소형 화면(360×640 = 미표시도 하한 180)에서 예약분이 무의미해지지 않게
  //  (coverH + 460 + 40 ≤ winH 를 640 높이까지 보장). 미표시 = v3.236 수식 그대로.
  const coverH = showShareCta
    ? Math.max(140, Math.min(winW - 48, winH - 460 - SHARE_CTA_RESERVE))
    : Math.max(180, Math.min(winW - 48, winH - 460));

  // v3.160(대표): 가사 공유 — 네이티브 공유 시트 우선, 미지원(웹 등)이면 클립보드 복사 폴백
  const shareLyrics = async () => {
    const body = stripLyricMarkers(track?.lyrics || '');
    if (!body) { showAlert('안내', '공유할 가사가 없어요.'); return; }
    const msg = `${track?.title || ''} — ${track?.artist_name || ''}\n\n${body}`;
    console.info('[PlayerScreen] 가사 공유 시도', { len: msg.length });
    try {
      await Share.share({ message: msg });
    } catch (err: any) {
      try {
        await Clipboard.setStringAsync(msg);
        showAlert('가사 복사 완료', '가사가 클립보드에 복사됐어요. 원하는 곳에 붙여넣어 공유하세요!');
      } catch (err2: any) {
        console.error('[PlayerScreen] 가사 공유 실패', { message: err2?.message });
        showAlert('안내', '가사를 공유하지 못했어요.');
      }
    }
  };

  return (
    <View style={[styles.container, { paddingTop: insets.top, paddingBottom: insets.bottom }]}>
      {/* Background gradient simulation */}
      <View style={styles.bgOverlay} />

      {/* Header */}
      <View style={styles.header}>
        {/* v3.160(대표): 닫기가 아니라 미니플레이어로 내려가는 동작 — ✕ 대신 아래 화살표 */}
        <TouchableOpacity onPress={() => navigation.goBack()} style={styles.backButton} accessibilityLabel="미니플레이어로 내려가기">
          <Feather name="chevron-down" size={26} color={colors.text.primary} />
        </TouchableOpacity>
        <AppText variant="callout" tone="accent" center numberOfLines={1} style={styles.headerTitleFlex}>Now Playing</AppText>
        <View style={styles.backButton} />
      </View>

      {/* v3.178(대표): 상세토글이 열리면(showDetails) 아래 풀 플레이어를 숨기고 상단 미니바+패널로 전환 */}
      {!showDetails && (
      <>
      {/* 노래 / 동영상 미디어 전환 (MAIDOL media-tabs) */}
      <View style={styles.mediaTabs}>
        <TouchableOpacity style={[styles.mediaTab, mediaTab === 'song' && styles.mediaTabActive]} onPress={() => setMediaTab('song')} accessibilityLabel="노래">
          <Feather name="music" size={14} color={mediaTab === 'song' ? colors.text.primary : colors.text.muted} />
          <AppText variant="caption" tone={mediaTab === 'song' ? 'primary' : 'muted'}>노래</AppText>
        </TouchableOpacity>
        <TouchableOpacity style={[styles.mediaTab, mediaTab === 'video' && styles.mediaTabActive]} onPress={openVideoTab} accessibilityLabel="동영상">
          <Feather name="film" size={14} color={mediaTab === 'video' ? colors.text.primary : colors.text.muted} />
          <AppText variant="caption" tone={mediaTab === 'video' ? 'primary' : 'muted'}>동영상</AppText>
        </TouchableOpacity>
        {hasMv ? (
          <TouchableOpacity style={[styles.mediaTab, mediaTab === 'mv' && styles.mediaTabActive]} onPress={openMvTab} accessibilityLabel="MV">
            <Feather name="video" size={14} color={mediaTab === 'mv' ? colors.text.primary : colors.text.muted} />
            <AppText variant="caption" tone={mediaTab === 'mv' ? 'primary' : 'muted'}>MV</AppText>
          </TouchableOpacity>
        ) : null}
      </View>

      {/* Cover Art / 동영상(가사 싱크) — v3.161d(대표): 동영상 탭도 노래 탭과 동일한
          정사각 프레임(coverH×coverH, 라운드) — 두 탭 전환 시 크기·위치가 완전히 일치. */}
      <View style={styles.coverWrapper}>
        {mediaTab === 'mv' && hasMv ? (
          // v3.371(대표): 가로는 화면 끝까지, 높이는 커버와 같게 — 영상은 잘리지 않게 가운데(남는 위아래는 검정).
          // 컨트롤은 아래 재생바·재생 버튼(곡)이 담당 — 영상은 음소거로 곡 위치를 따라간다.
          <View ref={mvFrameRef} style={[styles.mvFrame, { height: coverH }]} onLayout={(e) => setMvFrameW(e.nativeEvent.layout.width)}>
            {mvRest || !mvUri ? (
              // v3.458 [MvSaver]: 영상을 쉬는 동안 — 커버 + 자막(곡 시계 그대로), 누르면 영상 다시
              <>
                {coverUri ? (
                  <Image source={{ uri: coverUri }} style={StyleSheet.absoluteFill} resizeMode="contain" />
                ) : null}
                <TouchableOpacity style={styles.mvRestChip} onPress={resumeMvFromRest} accessibilityLabel="영상 다시 보기">
                  <AppText style={styles.mvRestChipText}>데이터가 느려 영상을 잠시 쉬어요 · 영상 다시 보기</AppText>
                </TouchableOpacity>
              </>
            ) : (
            <Video
              ref={mvRef}
              source={{ uri: mvUri }}
              style={StyleSheet.absoluteFill}
              // 웹: <video> 가 원본 크기(1920×1080)로 그려져 왼쪽 위만 보이던 문제 — 틀에 꽉 채우고 비율 유지
              videoStyle={{ width: '100%', height: '100%', objectFit: 'contain' } as any}
              resizeMode={ResizeMode.CONTAIN}
              isMuted
              shouldPlay={isPlaying}
              progressUpdateIntervalMillis={Platform.OS === 'web' ? 500 : 250}
              onLoad={() => { if (Platform.OS !== 'web') void syncMvToSong('load'); }}
              onReadyForDisplay={(e: any) => {
                const ns = e?.naturalSize;
                if (ns?.width > 0 && ns?.height > 0) setMvAspect(ns.width / ns.height);
              }}
              onPlaybackStatusUpdate={(st: any) => {
                if (!st?.isLoaded || mvSeekingRef.current) return;
                if (!isPlaying && st.isPlaying) { mvRef.current?.pauseAsync().catch(() => {}); return; }
                if (Platform.OS !== 'web') followSongNative(st); // v3.392: 버퍼링 대기·속도 미세 조정·0.3초 이동
              }}
              onError={(e: any) => console.error('[PlayerScreen] MV 재생 실패', { message: e?.message || String(e) })}
            />
            )}
            {(() => {
              // v3.372 자막 — 기준은 '영상 높이'(1080px 기준값 비율): 글자 3.87%, 자간 -0.069em, 기울기 -11.9°,
              // 그림자 2px/1080(0.19%) 검정 60%, 글자 아랫선(베이스라인)이 영상 바닥에서 7.4% 위, 가운데, 흰색.
              const frameW = mvFrameW || winW; // 웹에서 onLayout 이 늦거나 없을 때 — 틀은 화면 가로 끝까지
              if (!mvSubtitle || frameW <= 0) return null;
              const vidH = Math.min(coverH, frameW / mvAspect);
              const vidW = vidH * mvAspect;
              // 지시서 CSS 그대로: font-size 3.87cqh(작은 폰 가독성 최소 12px — 지시서 검토 항목), bottom 7.4cqh,
              // text-shadow 0.19cqh, 한 줄(nowrap)
              const fs = Math.max(12, vidH * 0.0387);
              const shadow = Math.max(1, vidH * 0.0019);
              const bottom = (coverH - vidH) / 2 + vidH * 0.074;
              return (
                <View pointerEvents="none" style={[styles.mvSubWrap, { bottom, left: (frameW - vidW) / 2, width: vidW }]}>
                  <Text
                    style={{
                      fontFamily: mvFontReady ? 'SCDream5' : undefined,
                      fontWeight: '500',
                      fontSize: fs,
                      letterSpacing: -0.069 * fs,
                      color: '#FFFFFF',
                      textAlign: 'center',
                      textShadowColor: 'rgba(0,0,0,0.6)',
                      textShadowOffset: { width: shadow, height: shadow },
                      textShadowRadius: 0,
                      transform: [{ skewX: '-11.9deg' }],
                      ...(Platform.OS === 'web' ? ({ whiteSpace: 'nowrap' } as any) : null),
                    }}
                    numberOfLines={Platform.OS === 'web' ? undefined : 1}
                  >
                    {mvSubtitle}
                  </Text>
                </View>
              );
            })()}
            <View style={styles.aiBadge}><AppText style={styles.aiBadgeText}>AI 생성</AppText></View>
          </View>
        ) : mediaTab === 'video' ? (
          <View style={[styles.videoSquare, { width: coverH, height: coverH }]}>
            {lyricsTimeline.length > 0 ? (
              <LyricSyncView segments={lyricsTimeline} positionMillis={position} coverUri={coverUri} height={coverH} />
            ) : (
              <View style={[styles.coverPlaceholder, { width: '100%', height: '100%' }]}>
                <AppText tone="muted" center>{lyricsLoading ? '불러오는 중…' : '가사 싱크가\n준비되면 제공돼요'}</AppText>
              </View>
            )}
            {/* v3.171(대표): AI 생성 뱃지 — MAIDOL v137 플랫폼 고지, 전 곡 공통 */}
            <View style={styles.aiBadge}><AppText style={styles.aiBadgeText}>AI 생성</AppText></View>
          </View>
        ) : coverUri ? (
          // v3.161(대표 확정): 원본 커버는 2048×2048 정사각 — 잘림 없이 정사각 유지.
          // v3.171: AI 생성 뱃지 오버레이를 위해 프레임 View로 감쌈.
          <View style={[styles.videoSquare, { width: coverH, height: coverH }]}>
            <Image source={{ uri: coverUri }} style={{ width: '100%', height: '100%' }} resizeMode="cover" />
            <View style={styles.aiBadge}><AppText style={styles.aiBadgeText}>AI 생성</AppText></View>
          </View>
        ) : (
          <View style={[styles.coverArt, styles.coverPlaceholder, { height: coverH }]}>
            <Feather name="music" size={64} color={colors.border.subtle} />
          </View>
        )}
      </View>

      {/* Track Info */}
      <View style={styles.trackInfoContainer}>
        {/* v3.159(대표): 긴 제목은 말줄임 대신 차트와 동일하게 가로로 흘러가며 전체 표시 */}
        <View style={styles.titleMarqueeWrap}>
          <Marquee text={track?.title || '알 수 없는 곡'} variant="title1" center />
        </View>
        {/* v3.156(대표): 곡 제목 / 가수(아티스트) / 기획사(·앨범) 3단 표기.
            아티스트 미지정 곡은 서버가 artist_name=기획사명 폴백 → 한 줄만 표시(중복 방지). */}
        {(() => {
          const artistName = track?.artist_name || '알 수 없는 아티스트';
          const agencyName = track?.agency_name || track?.uploader_nickname || '';
          const hasSeparateAgency = !!agencyName && agencyName !== artistName;
          const albumSuffix = track?.album_title ? ` · ${track.album_title}` : '';
          const goAgencyChannel = () => {
            const nickname = agencyName || artistName;
            const uploaderId = track?.uploader_id;
            if (!nickname) return;
            // v3.49: 팔로우·곡·앨범·피드·커뮤니티가 있는 채널로 이동(MAIDOL ArtistDetail 동일).
            // uploader_id가 없는 구형 데이터만 기존 검색 기반 화면으로 폴백.
            if (uploaderId) {
              if (__DEV__) console.info('[Player] 기획사 → UserChannel', { uploaderId });
              navigation.navigate('UserChannel', { authorId: uploaderId, name: nickname });
            } else {
              if (__DEV__) console.info('[Player] 기획사 → AgencyProfile 폴백(구형: uploader_id 없음)');
              navigation.navigate('AgencyProfile', { uploaderNickname: nickname, uploaderId });
            }
          };
          // v3.158(대표): 가수·기획사 한 줄 병기 — "펄킴 · lovvepearl ›" (기획사 부분 탭 → 채널)
          return (
            <View style={styles.artistRow}>
              {hasSeparateAgency ? (
                <AppText variant="callout" tone="accent" numberOfLines={1}>
                  {artistName}
                </AppText>
              ) : null}
              <TouchableOpacity onPress={goAgencyChannel} hitSlop={{ top: 8, bottom: 8, left: 8, right: 8 }}>
                {hasSeparateAgency ? (
                  <AppText variant="callout" tone="muted" numberOfLines={1}>
                    {' · '}{agencyName}{albumSuffix} {'›'}
                  </AppText>
                ) : (
                  <AppText variant="callout" tone="accent" numberOfLines={1}>
                    {artistName}{albumSuffix} {'›'}
                  </AppText>
                )}
              </TouchableOpacity>
            </View>
          );
        })()}
        {/* v3.157(대표): 출처 메타 한 줄(목소리·가사) 제거 — 제목/가수/기획사만 표기 */}
      </View>

      {/* v3.237 B: 공유 링크 진입 곡 전용 CTA — 곡 정보 바로 아래(버튼 라벨 텍스트만, 이모지 없음) */}
      {showShareCta ? (
        <TouchableOpacity
          style={styles.shareCta}
          onPress={handleShareCta}
          hitSlop={{ top: 6, bottom: 6, left: 8, right: 8 }}
          accessibilityRole="button"
          accessibilityLabel={shareCtaLabel}
        >
          <Feather name="music" size={14} color={colors.accent.primary} />
          <AppText variant="footnote" tone="accent">{shareCtaLabel}</AppText>
        </TouchableOpacity>
      ) : null}

      {/* Progress Bar */}
      {/* v3.161b: 어떤 화면에서든 재생바 폭 == 커버 폭 보장 — 패딩을 커버 크기에 동기화 */}
      <View style={[styles.progressContainer, { paddingHorizontal: Math.max(24, (winW - coverH) / 2) }]}>
        <Slider
          style={styles.slider}
          minimumValue={0}
          maximumValue={duration || 1}
          value={isSeeking ? seekValue : position}
          onValueChange={(v) => { if (isSeekingRef.current) setSeekValue(v); }}
          onSlidingStart={handleSlidingStart}
          onSlidingComplete={handleSeek}
          minimumTrackTintColor={colors.accent.primary}
          maximumTrackTintColor={colors.border.subtle}
          thumbTintColor={colors.accent.primary}
        />
        {/* v3.157(대표): 비트뷰 토글 제거 — 실사용 가치 낮음 판단. 컴포넌트/서버 추출은 보존(재도입 대비) */}
        <View style={styles.timeRow}>
          <AppText variant="caption" tone="muted">{formatTime(isSeeking ? seekValue : position)}</AppText>
          <AppText variant="caption" tone="muted">{formatTime(duration)}</AppText>
        </View>
      </View>

      {/* Controls — 유튜브 뮤직 패턴: 셔플 | 이전 | 재생 | 다음 | 반복 */}
      <View style={styles.controlsRow}>
        <TouchableOpacity style={styles.controlButtonSmall} onPress={() => playerStore.toggleShuffle()}>
          <ShuffleIcon active={playerStore.shuffle} />
        </TouchableOpacity>

        <TouchableOpacity style={styles.controlButton} onPress={handlePrev}>
          <View style={styles.prevNextIcon}>
            <View style={styles.triangleLeft} />
            <View style={styles.triangleLeft} />
          </View>
        </TouchableOpacity>

        <TouchableOpacity style={styles.playButton} onPress={togglePlayPause}>
          {isPlaying ? (
            <View style={styles.pauseIcon}>
              <View style={styles.pauseBar} />
              <View style={styles.pauseBar} />
            </View>
          ) : (
            <View style={styles.playTriangle} />
          )}
        </TouchableOpacity>

        <TouchableOpacity style={styles.controlButton} onPress={handleNext}>
          <View style={styles.prevNextIcon}>
            <View style={styles.triangleRight} />
            <View style={styles.triangleRight} />
          </View>
        </TouchableOpacity>

        <TouchableOpacity style={styles.controlButtonSmall} onPress={() => playerStore.cycleRepeat()}>
          <RepeatIcon mode={playerStore.repeat} />
        </TouchableOpacity>
      </View>

      {/* Action Buttons — v3.178(대표): 좋아요 · 댓글 · 담기 · 재생목록 순 */}
      <View style={styles.actionsRow}>
        {/* v3.193: 좋아요 = likesStore 서버 연동 + 벡터 아이콘(텍스트 글리프 폐지, 정렬 통일) */}
        <TouchableOpacity style={styles.actionBtn} onPress={handleToggleLike} accessibilityLabel="좋아요">
          <View style={styles.actionIconBox}>
            <MaterialCommunityIcons
              name={isLiked ? 'heart' : 'heart-outline'}
              size={24}
              color={isLiked ? colors.accent.primary : colors.text.muted}
            />
          </View>
          <AppText variant="caption" tone="muted" style={styles.actionLabelSpacing}>좋아요</AppText>
        </TouchableOpacity>

        {/* v3.178(대표): 댓글 = 하단 상세토글을 댓글 탭으로 연다. v3.180: 숫자는 패널 상단으로 */}
        {!commentsHidden && (
        <TouchableOpacity style={styles.actionBtn} onPress={openComments} accessibilityLabel="댓글">
          <View style={styles.actionIconBox}>
            <Feather name="message-circle" size={24} color={colors.text.muted} />
          </View>
          <AppText variant="caption" tone="muted" style={styles.actionLabelSpacing}>댓글</AppText>
        </TouchableOpacity>
        )}

        {/* v3.193: 담기 = 플레이리스트 담기(회원) / 비회원은 기존 안내 팝업 → 큐 폴백 */}
        <TouchableOpacity
          style={styles.actionBtn}
          onPress={handleAddToPlaylist}
          accessibilityLabel="담기"
        >
          <View style={styles.actionIconBox}>
            <Feather name="folder-plus" size={24} color={colors.text.muted} />
          </View>
          <AppText variant="caption" tone="muted" style={styles.actionLabelSpacing}>담기</AppText>
        </TouchableOpacity>

        {/* 재생목록(큐) */}
        <TouchableOpacity style={styles.actionBtn} onPress={() => setShowQueue(true)} accessibilityLabel="재생목록">
          <View style={styles.actionIconBox}>
            <Feather name="list" size={24} color={colors.text.muted} />
          </View>
          <AppText variant="caption" tone="muted" style={styles.actionLabelSpacing}>재생목록</AppText>
        </TouchableOpacity>

        {/* v3.55: 공유 버튼 제거 → v3.235(D6): 공유는 곡 목록 공용 ⋯ 메뉴 '공유하기'(차트·마이페이지·검색·플레이리스트·피드)로 제공.
            플레이어 공유 버튼은 범위 제외(D12) — 추가하지 않는다. */}

        {/* 신고 — 본인 곡에는 표시하지 않는다 */}
        {!isMyTrack ? (
          <TouchableOpacity style={styles.actionBtn} onPress={() => setShowReport(true)} accessibilityLabel="신고">
            <View style={styles.actionIconBox}>
              <Feather name="flag" size={24} color={colors.text.muted} />
            </View>
            <AppText variant="caption" tone="muted" style={styles.actionLabelSpacing}>신고</AppText>
          </TouchableOpacity>
        ) : null}
      </View>


      {/* 남는 세로 공간 흡수(콘텐츠가 짧을 때) — 토글은 아래 절대배치로 항상 노출 */}
      <View style={{ flex: 1 }} />

      {/* Bottom swipe-up indicator (가사·상세정보 토글) — 하단 절대배치로 기기·오버플로 무관 항상 노출 */}
      {/* v3.215 ⑥: 튜토리얼 1스텝 스포트라이트 anchor (showDetails=false 초기 상태에 항상 노출) */}
      <TouchableOpacity
        ref={detailToggleRef as any}
        onLayout={() => measureAndRegister('player-detail-toggle', detailToggleRef.current)}
        style={styles.swipeUpButton}
        onPress={() => setShowDetails(true)}
        accessibilityLabel="가사 제작 노트 스타일링 댓글"
      >
        <View style={styles.swipeUpHandle} />
        <AppText variant="footnote" tone="secondary">{commentsHidden ? '가사 · 제작 노트 · 스타일링' : '가사 · 제작 노트 · 스타일링 · 댓글'}</AppText>
      </TouchableOpacity>
      </>
      )}

      {/* v3.178(대표): 상세토글 = 화면 덮는 모달 대신, 플레이어를 상단 미니바로 축소하고 아래로 패널 확장.
          핸들/미니바 탭 = 큰 플레이어로 복귀("토글 내리기"). */}
      {showDetails && (
        // v3.182(대표): 키보드가 입력창을 가리지 않도록 — 패널 전체를 KAV로 (iOS padding/Android height)
        // v3.392: 갤럭시(edge-to-edge)에서 댓글 입력칸이 키보드에 가리던 문제 — 공용 KeyboardAvoid(keyboard-controller, v3.391 통일)
        <KeyboardAvoid style={styles.detailWrap} iosOffset={0}>
          {/* v3.180(대표): 축소 미니 플레이어 = 하단 MiniPlayer와 동일 UI —
              2px 프로그레스바 + 커버40 + 제목/아티스트 + ⏮ ▶ ⏭ + 재생목록 + ✕.
              정보 영역 탭 = 큰 플레이어 복귀 */}
          <View style={styles.miniPlayerWrap}>
            <View style={styles.miniProgressBar}>
              <View style={[styles.miniProgressFill, { width: `${duration > 0 ? (position / duration) * 100 : 0}%` }]} />
            </View>
            <View style={styles.miniPlayer}>
              <TouchableOpacity style={styles.miniInfoTap} activeOpacity={0.8} onPress={() => setShowDetails(false)} accessibilityLabel="큰 플레이어로">
                {coverUri ? (
                  <Image source={{ uri: coverUri }} style={styles.miniCover} resizeMode="cover" />
                ) : (
                  <View style={[styles.miniCover, styles.coverPlaceholder]} />
                )}
                <View style={styles.miniInfo}>
                  <AppText style={styles.miniTitle} numberOfLines={1}>{track?.title || '알 수 없는 곡'}</AppText>
                  <AppText style={styles.miniArtist} numberOfLines={1}>{track?.artist_name || track?.agency_name || 'AI'}</AppText>
                </View>
              </TouchableOpacity>
              {/* v3.194: 텍스트 글리프(⏮ ❚❚ ▶ ⏭) → Feather 벡터 */}
              <TouchableOpacity onPress={handlePrev} style={styles.miniSkipBtn} accessibilityLabel="이전 곡">
                <Feather name="skip-back" size={16} color={colors.text.primary} />
              </TouchableOpacity>
              {/* v3.196: 대형 재생 버튼(채움 도형) 기준으로 채움형 MCI play/pause로 통일 — MCI play 글리프는
                  em 중앙보다 우측 배치(자체 광학 보정)라 marginLeft 불요. 채움 글리프 크기 보정 14→16. */}
              <TouchableOpacity style={styles.miniPlayBtn} onPress={togglePlayPause} accessibilityLabel={isPlaying ? '일시정지' : '재생'}>
                <MaterialCommunityIcons name={isPlaying ? 'pause' : 'play'} size={16} color={colors.text.primary} />
              </TouchableOpacity>
              <TouchableOpacity onPress={handleNext} style={styles.miniSkipBtn} accessibilityLabel="다음 곡">
                <Feather name="skip-forward" size={16} color={colors.text.primary} />
              </TouchableOpacity>
              <TouchableOpacity onPress={() => setShowQueue(true)} style={styles.miniSkipBtn} accessibilityLabel="재생목록 열기">
                <Feather name="list" size={18} color={colors.text.secondary} />
              </TouchableOpacity>
              {/* v3.182(대표): 상단 미니바에서는 ✕(재생 종료) 제거 — 재생목록까지만 */}
            </View>
          </View>

          {/* 핸들 — 내리면 큰 플레이어로 복귀 */}
          <TouchableOpacity
            style={styles.sheetHandleArea}
            onPress={() => setShowDetails(false)}
            accessibilityLabel="토글 내리기"
          >
            <View style={styles.sheetHandle} />
          </TouchableOpacity>

            {/* Tab bar */}
            <View style={styles.sheetTabBar}>
              {(['lyrics', 'prompt', 'outfit', 'comments'] as const).filter((t) => !(commentsHidden && t === 'comments')).map((tab) => {
                // v3.180: 탭 라벨 숫자 제거 — 댓글 수는 패널 상단 "댓글 N개"로
                const labels = { lyrics: '가사', prompt: '제작 노트', outfit: '스타일링', comments: '댓글' };
                return (
                  <Tag key={tab} label={labels[tab]} selected={detailTab === tab} onPress={() => setDetailTab(tab)} />
                );
              })}
            </View>

            {/* Content */}
            {/* v3.179(검증픽스): 키보드 열린 채 댓글 전송/답글 버튼 첫 탭이 먹도록 */}
            <ScrollView style={styles.sheetContent} showsVerticalScrollIndicator={false} keyboardShouldPersistTaps="handled">
              {detailTab === 'lyrics' && (
                track?.lyrics ? (
                  <View>
                    {/* v3.160(대표): 가사 공유 */}
                    <TouchableOpacity style={styles.lyricsShareBtn} onPress={shareLyrics} activeOpacity={0.8} accessibilityLabel="가사 공유">
                      <Feather name="share-2" size={14} color={colors.accent.primary} />
                      <AppText style={styles.lyricsShareText}>가사 공유</AppText>
                    </TouchableOpacity>
                    <AppText style={styles.sheetText}>{stripLyricMarkers(track.lyrics)}</AppText>
                  </View>
                ) : fullTrack === null ? (
                  <AppText style={styles.sheetEmptyText}>불러오는 중...</AppText>
                ) : (
                  <AppText style={styles.sheetEmptyText}>가사 정보가 없습니다</AppText>
                )
              )}
              {detailTab === 'prompt' && (
                (track?.prompt || promptParams.length || storyPrivate) ? (
                  <View>
                    <View style={styles.storyHeadRow}>
                      <AppText style={[styles.detailSectionTitle, { marginBottom: 0 }]}>이야기</AppText>
                      {isMyTrack ? (
                        <TouchableOpacity
                          style={styles.storyPrivateToggle}
                          onPress={() => toggleStoryPrivate(!storyPrivate)}
                          disabled={storyBusy}
                          accessibilityRole="switch"
                          accessibilityState={{ checked: storyPrivate, busy: storyBusy }}
                          accessibilityLabel="이야기 나만 보기"
                        >
                          <Feather name={storyPrivate ? 'lock' : 'unlock'} size={12} color={storyPrivate ? colors.accent.primary : colors.text.muted} />
                          <AppText style={[styles.storyPrivateLabel, storyPrivate && { color: colors.accent.primary }]}>나만 보기</AppText>
                          <Switch
                            value={storyPrivate}
                            onValueChange={(v) => toggleStoryPrivate(v)}
                            disabled={storyBusy}
                            style={Platform.OS === 'ios' ? { transform: [{ scale: 0.7 }] } : undefined}
                          />
                        </TouchableOpacity>
                      ) : null}
                    </View>
                    {storyPrivate && !isMyTrack ? (
                      <AppText style={[styles.sheetText, { color: colors.text.muted }]}>만든 사람이 이야기를 비공개로 했어요.</AppText>
                    ) : (
                      <>
                        <AppText style={styles.detailHelperText}>
                          {storyPrivate ? '나만 보는 이야기예요. 다른 사람에게는 보이지 않아요.' : '이 곡이 담고 있는 이야기 — 주제, 꼭 들어갈 말, 시점, 추가 요청이에요.'}
                        </AppText>
                        {/* v3.156(대표): 핵심 파라미터 칩과 중복되는 줄은 제거 — 추가 작성분만 표시 */}
                        {promptExtraText ? <AppText style={styles.sheetText}>{promptExtraText}</AppText> : null}
                      </>
                    )}

                    {/* 곡에 저장된 값 + (내 곡이면) 생성 설정까지 합쳐서 표시 */}
                    <View style={styles.promptChipsBox}>
                      <AppText style={styles.promptChipsLabel}>핵심 파라미터</AppText>
                      <View style={styles.promptChipsRow}>
                        {promptParams.map((p) => (
                          <View key={p.label} style={styles.promptChip}>
                            <AppText style={styles.promptChipLabel}>{p.label}</AppText>
                            <AppText style={styles.promptChipValue}>{p.value}</AppText>
                          </View>
                        ))}
                      </View>
                      {!genDetail && !(fullTrack as any)?.generation_params && (fullTrack as any)?.generation_id ? (
                        <AppText style={styles.detailHelperText}>
                          이 곡은 생성 설정 정보가 제공되지 않아요.
                        </AppText>
                      ) : null}
                    </View>
                  </View>
                ) : fullTrack === null ? (
                  <AppText style={styles.sheetEmptyText}>불러오는 중...</AppText>
                ) : (
                  <View>
                    <AppText style={styles.sheetEmptyText}>이 곡은 이야기 정보가 없습니다</AppText>
                    <AppText style={[styles.sheetEmptyText, { fontSize: 12, marginTop: 8 }]}>
                      AI가 자동으로 생성했거나, 외부 업로드 곡일 수 있어요.
                    </AppText>
                  </View>
                )
              )}
              {detailTab === 'outfit' && (
                stylingView.kind === 'items' && track?.cover_character?.used_items ? (
                  <View>
                    <AppText style={styles.detailSectionTitle}>이 곡 아티스트의 착장</AppText>
                    {/* v3.238 A2: 스타일링 = 커버 이미지 속 아티스트의 착장(서버가 커버 인물 판정) */}
                    <AppText style={styles.detailHelperText}>{STYLING_TEXT.helper}</AppText>
                    {/* v3.54: 세로 랩 그리드 → 가로 스크롤 카드(제품 사진 확대) — 아이템이 많아도 세로 스크롤 부담 없음
                        v3.55: 좌우 화살표 버튼 — 넘길 수 있다는 걸 명확히 */}
                    <View>
                    <ScrollView
                      ref={outfitScrollRef}
                      horizontal
                      showsHorizontalScrollIndicator={false}
                      contentContainerStyle={{ gap: 12, paddingVertical: 10, paddingRight: 8 }}
                      scrollEventThrottle={16}
                      onScroll={(e) => setOutfitScroll({
                        x: e.nativeEvent.contentOffset.x,
                        contentW: e.nativeEvent.contentSize.width,
                        visibleW: e.nativeEvent.layoutMeasurement.width,
                      })}
                      onContentSizeChange={(w) => setOutfitScroll((s) => ({ ...s, contentW: w }))}
                      onLayout={(e) => { const w = e.nativeEvent.layout.width; setOutfitScroll((s) => ({ ...s, visibleW: w })); }}
                    >
                      {track.cover_character.used_items.map((item, i) => {
                        const img = item.image_object_name
                          ? `${BACKEND_BASE_URL}/api/character/preview/${item.image_object_name}`
                          : null;
                        const hasUrl = !!item.product_url;
                        return (
                          <View key={item.id || i} style={styles.outfitItem}>
                            <View>
                              {img ? (
                                <Image source={{ uri: img }} style={styles.outfitItemImg} />
                              ) : (
                                <View style={[styles.outfitItemImg, styles.outfitItemImgPh]} />
                              )}
                              {/* v3.174: 위시 하트 — 서버에 없는 아이템(id 없음/샘플)은 숨김 (ArtistCody 관행) */}
                              {item.id && !String(item.id).startsWith('sample_') ? (
                                <TouchableOpacity
                                  style={styles.outfitWishBtn}
                                  onPress={() => handleOutfitWish(item)}
                                  disabled={!!wishBusy[item.id]}
                                  hitSlop={{ top: 6, bottom: 6, left: 6, right: 6 }}
                                  accessibilityLabel={`착장 위시 ${item.name || ''}`}
                                >
                                  {/* v3.176: 담기면 '채워진' 하트+플랫폼 보라로 구분 (원 테두리 색칠은 불필요) */}
                                  <MaterialCommunityIcons
                                    name={wished[item.id] ? 'heart' : 'heart-outline'}
                                    size={17}
                                    color={wished[item.id] ? colors.accent.primary : '#fff'}
                                  />
                                </TouchableOpacity>
                              ) : null}
                            </View>
                            <AppText style={styles.outfitItemCat}>{item.category || '아이템'}</AppText>
                            <AppText style={styles.outfitItemName} numberOfLines={2}>{item.name || ''}</AppText>
                            {/* v3.232 K17(D2): 어린이는 구매 링크 버튼('자세히 보기'/'링크 없음') 자체를 숨김 — 착장 사진·이름·위시는 유지 */}
                            {isChild ? null : hasUrl ? (
                              <TouchableOpacity
                                style={styles.outfitDetailBtn}
                                onPress={() => {
                                  const url = item.product_url!.startsWith('http')
                                    ? item.product_url!
                                    : `https://${item.product_url}`;
                                  Linking.openURL(url).catch(() => showAlert('알림', '링크를 열 수 없어요'));
                                }}
                              >
                                <AppText style={styles.outfitDetailBtnText}>자세히 보기</AppText>
                              </TouchableOpacity>
                            ) : (
                              <View style={[styles.outfitDetailBtn, styles.outfitDetailBtnDisabled]}>
                                <AppText style={styles.outfitDetailBtnTextDisabled}>링크 없음</AppText>
                              </View>
                            )}
                          </View>
                        );
                      })}
                    </ScrollView>
                    {/* 좌우 화살표 — 시작/끝에서는 해당 방향 숨김 */}
                    {outfitScroll.x > 5 ? (
                      <TouchableOpacity style={[styles.outfitArrow, styles.outfitArrowLeft]} onPress={() => outfitScrollBy(-1)} accessibilityLabel="착장 이전">
                        <Feather name="chevron-left" size={22} color={colors.text.primary} />
                      </TouchableOpacity>
                    ) : null}
                    {outfitScroll.contentW > outfitScroll.visibleW && outfitScroll.x < outfitScroll.contentW - outfitScroll.visibleW - 5 ? (
                      <TouchableOpacity style={[styles.outfitArrow, styles.outfitArrowRight]} onPress={() => outfitScrollBy(1)} accessibilityLabel="착장 다음">
                        <Feather name="chevron-right" size={22} color={colors.text.primary} />
                      </TouchableOpacity>
                    ) : null}
                    </View>
                  </View>
                ) : stylingView.kind === 'hidden' ? (
                  // v3.238 A3: 커버에 곡 아티스트가 없는 곡 — 착장 대신 안내(본인 곡이면 방법 한 줄 더)
                  <View>
                    <AppText style={styles.sheetEmptyText}>{STYLING_TEXT.hidden}</AppText>
                    {stylingView.own ? (
                      <AppText style={[styles.sheetEmptyText, { fontSize: 12, marginTop: 8 }]}>{STYLING_TEXT.hiddenOwn}</AppText>
                    ) : null}
                  </View>
                ) : stylingView.kind === 'loading' ? (
                  <AppText style={styles.sheetEmptyText}>{STYLING_TEXT.loading}</AppText>
                ) : (
                  <AppText style={styles.sheetEmptyText}>{STYLING_TEXT.empty}</AppText>
                )
              )}
              {/* v3.177: 곡 댓글 — v3.180: 탭 라벨 숫자 대신 패널 상단에 "댓글 N개" */}
              {detailTab === 'comments' && !commentsHidden && (
                <View>
                  <AppText style={styles.commentsHeader}>댓글 {commentCount ?? 0}개</AppText>
                  <TrackComments
                    trackId={track?.id ? String(track.id) : undefined}
                    trackOwnerId={track?.uploader_id ? String(track.uploader_id) : undefined}
                    onCountChange={setCommentCount}
                  />
                </View>
              )}
              <View style={{ height: 40 }} />
            </ScrollView>
        </KeyboardAvoid>
      )}

      {/* v3.180: 모달 3종 — fragment 밖 상시 렌더 (상단 미니바에서도 재생목록 접근) */}
      <GuestQueueNoticeModal
        visible={showGuestNotice}
        onLogin={() => { setShowGuestNotice(false); navigation.navigate('Settings'); }}
        onContinue={() => {
          setShowGuestNotice(false);
          playerStore.setGuestNoticeAck(true);
          addCurrentToQueue();
        }}
        onClose={() => setShowGuestNotice(false)}
      />
      {/* v3.193: 담기(회원) → 공용 플레이리스트 담기 시트 */}
      <PlaylistPickerSheet
        visible={showPlaylistPicker}
        trackIds={track?.id ? [String(track.id)] : []}
        onClose={() => setShowPlaylistPicker(false)}
      />
      <ReportModal
        visible={showReport}
        targetType="track"
        targetId={String(track?.id ?? '')}
        onClose={() => setShowReport(false)}
      />
      <AppModal visible={showQueue} transparent animationType="slide" onRequestClose={() => setShowQueue(false)}>
        <TouchableOpacity style={styles.queueOverlay} activeOpacity={1} onPress={() => setShowQueue(false)}>
          {/* Modal은 루트 인셋 패딩 미상속 → 하단 인셋을 시트에 직접 보강(styles.queueSheet의 paddingBottom 대체) */}
          <TouchableOpacity style={[styles.queueSheet, { paddingBottom: insets.bottom + spacing.xxl }]} activeOpacity={1} onPress={() => {}}>
            <View style={styles.queueHead}>
              {/* v3.338 [Reco]: 개수 = 내가 담은 곡만(추천곡 제외) */}
              <AppText variant="title3">재생목록 {playerStore.queue.filter((t: any) => !t?.__reco).length}</AppText>
              <TouchableOpacity onPress={() => setShowQueue(false)} accessibilityLabel="닫기">
                <Feather name="x" size={22} color={colors.text.muted} />
              </TouchableOpacity>
            </View>
            {playerStore.queue.length === 0 ? (
              <AppText tone="muted" center style={{ paddingVertical: 40 }}>재생목록이 비어있어요</AppText>
            ) : (
              <>
                <AppText variant="caption" tone="muted" style={{ marginBottom: spacing.sm }}>≡ 손잡이를 잡고 끌어 순서를 바꿀 수 있어요</AppText>
                <ScrollView
                  ref={queueScrollRef}
                  style={{ maxHeight: QUEUE_VIEW_H }}
                  onContentSizeChange={() => {
                    if (queueAlignedRef.current) return;
                    queueAlignedRef.current = true;
                    const y = queueScrollYFor(playerStore.currentIndex);
                    if (y > 0) queueScrollRef.current?.scrollTo({ y, animated: false });
                  }}
                >
                  <DraggableQueue
                    data={playerStore.queue}
                    currentIndex={playerStore.currentIndex}
                    onReorder={(from, to) => playerStore.reorderQueue(from, to)}
                    onPress={(i) => { setShowQueue(false); switchToTrack(i); }}
                    onRemove={(i) => playerStore.removeFromQueue(i)}
                  />
                  {/* 끝쪽 곡도 2번째 줄까지 올라올 수 있게 아래 여백(목록이 화면보다 길 때만) */}
                  <View style={{ height: queueBottomPadFor(playerStore.queue.length, playerStore.currentIndex) }} />
                </ScrollView>
              </>
            )}
          </TouchableOpacity>
        </TouchableOpacity>
      </AppModal>

      {/* v3.235 B6: 공유 링크 진입 — 웹 자동재생 차단 시 탭 1회로 재생 */}
      {showShareTapOverlay ? (
        <TouchableOpacity
          style={styles.shareTapOverlay}
          activeOpacity={0.9}
          onPress={handleShareTapPlay}
          accessibilityRole="button"
          accessibilityLabel="탭해서 듣기"
        >
          {coverUri ? (
            <Image source={{ uri: coverUri }} style={styles.shareTapCover} />
          ) : (
            <View style={[styles.shareTapCover, styles.shareTapCoverEmpty]}>
              <Feather name="music" size={40} color={colors.text.muted} />
            </View>
          )}
          <AppText variant="title3" center numberOfLines={2} style={styles.shareTapTitle}>{track?.title || ''}</AppText>
          {track?.artist_name ? (
            <AppText variant="body" tone="secondary" center numberOfLines={1}>{track.artist_name}</AppText>
          ) : null}
          <View style={styles.shareTapButton}>
            <Feather name="play" size={22} color={colors.text.primary} />
            <AppText variant="bodyStrong" style={styles.shareTapLabel}>탭해서 듣기</AppText>
          </View>
        </TouchableOpacity>
      ) : null}

      {/* v3.204 ⑥: 첫 방문 튜토리얼 — v3.235 D9: 공유 링크 진입 첫 화면은 생략(seen 미기록 → 다음 진입 시 정상 노출) */}
      <TutorialOverlay screenKey="player" steps={TUTORIAL_STEPS} enabled={!viaShare} />
    </View>
  );
}

// v3.237 B: 공유 CTA 행 세로 예약분 = styles.shareCta height(32) + marginTop(8)
const SHARE_CTA_RESERVE = 40;
// v3.465 [YouTubeLink] 유튜브 설명 링크로 온 휴대폰 방문자 — 5초 들은 뒤 설치 팝업 1회(대표 12-09 "5초 정도 들으면")
// v3.467 명함 QR 도 같은 규칙(대표 12-10, 종전 v3.418c 는 화면 도착 15초 뒤)
const INSTALL_AUTO_MS = 5000;
const YOUTUBE_INSTALL_AUTO_MS = 600; // v3.470 유튜브 = 곡 화면이 뜨자마자(화면이 자리 잡을 틈만)
let cardInstallAutoShown = false;

function showCardInstallPopup(reason: 'cta' | 'auto', trackId: string, card: boolean, youtube: boolean, onListen?: () => void): void {
  console.info('[CardQR] 설치 팝업', { reason, id: trackId, card, youtube });
  quietWebInstall('week'); // v3.475 새로고침해도 차트 쪽 설치 팝업이 또 뜨지 않게
  // v3.466 측정: 팝업이 뜬 순간 1건(auto = 들은 뒤 자동, cta = 버튼) — 관리자 '유튜브 유입'
  try {
    const shown: Record<string, string | number | boolean> = { track_id: trackId, reason, logged_in: !!useAuthStore.getState().user };
    if (card) shown.card = true;
    if (youtube) shown.youtube = true;
    trackEvent('install_popup', shown, { flush: true });
  } catch {}
  showAlert(
    '앱에서 내 노래 만들기',
    'MAIDOL 앱을 받으면 내 이야기로 노래를 만들 수 있어요. 무료예요.',
    [
      { text: '더 들을게요', style: 'cancel', onPress: onListen },
      {
        text: '앱 설치하기',
        onPress: () => {
          // 측정: 설치 버튼을 누른 때만 share_cta_tap 1건(dest=store_android|store_ios) — 개인정보 없음
          try { const props: Record<string, string | number | boolean> = { dest: `store_${webMobileOs()}`, track_id: trackId, logged_in: !!useAuthStore.getState().user };
          if (card) props.card = true; // v3.465: 유튜브 진입은 card 표시 없이(명함 집계와 섞이지 않게)
          if (youtube) props.youtube = true; // v3.466 유튜브 스토어 클릭
          trackEvent('share_cta_tap', props, { flush: true }); } catch {}
          // v3.468 Play 설치 출처 표시(유튜브/명함 + 곡 ID)
          openAppStoreFromWeb(youtube || card ? { source: youtube ? 'youtube' : 'card', trackId } : undefined);
        },
      },
    ],
  );
}

const styles = StyleSheet.create({
  // v3.237 B: 공유 링크 진입 '나도 이런 곡 만들기' — 보조 강조(아웃라인 필), 높이 고정(coverH 예약분과 일치)
  shareCta: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'center',
    gap: spacing.xs,
    height: 32,
    marginTop: spacing.sm,
    paddingHorizontal: spacing.lg,
    borderRadius: radius.pill,
    borderWidth: 1,
    borderColor: colors.border.accent,
    backgroundColor: colors.bg.surface1,
  },
  container: {
    flex: 1,
    backgroundColor: colors.bg.deepest,
    alignItems: 'center',
  },
  // v3.235 B6: 공유 링크 진입 '탭해서 듣기' 오버레이
  shareTapOverlay: {
    ...StyleSheet.absoluteFillObject,
    backgroundColor: 'rgba(13,8,32,0.9)', // bg.deepest(#0d0820) 90%
    alignItems: 'center',
    justifyContent: 'center',
    paddingHorizontal: spacing.xl,
    zIndex: 50,
  },
  shareTapCover: { width: 180, height: 180, borderRadius: radius.lg, marginBottom: spacing.lg },
  shareTapCoverEmpty: { backgroundColor: colors.bg.surface2, alignItems: 'center', justifyContent: 'center' },
  shareTapTitle: { marginBottom: spacing.xs },
  shareTapButton: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: spacing.sm,
    marginTop: spacing.xl,
    paddingHorizontal: spacing.xl,
    paddingVertical: spacing.md,
    borderRadius: radius.pill,
    backgroundColor: colors.accent.primary,
  },
  shareTapLabel: { color: colors.text.primary },
  headerTitleFlex: { flex: 1 },
  trackArtistSpacing: { marginTop: spacing.xs },
  // v3.158: 가수·기획사 한 줄 병기 행
  artistRow: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'center',
    marginTop: spacing.xs,
    maxWidth: '92%',
  },
  actionLabelSpacing: { marginTop: spacing.xxs },
  // v3.193: 액션행 아이콘 고정 높이 박스 — 버튼별 라벨 시작 Y를 동일하게(정렬 통일)
  actionIconBox: { height: 28, alignItems: 'center', justifyContent: 'center' },
  bgOverlay: {
    ...StyleSheet.absoluteFillObject,
    backgroundColor: colors.bg.deepest,
  },
  header: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    width: '100%',
    paddingHorizontal: 16,
    paddingTop: 10,
    paddingBottom: 8,
  },
  backButton: {
    width: 40,
    height: 40,
    justifyContent: 'center',
    alignItems: 'center',
  },
  backText: {
    fontSize: 24,
    color: colors.text.primary,
  },
  headerTitle: {
    fontSize: 14,
    color: colors.text.secondary,
    fontWeight: '600',
  },
  mediaTabs: {
    flexDirection: 'row', gap: 8, marginTop: 8,
    backgroundColor: colors.bg.surface1, borderRadius: radius.pill, padding: 3,
  },
  mediaTab: { flexDirection: 'row', alignItems: 'center', gap: 4, paddingVertical: 6, paddingHorizontal: 16, borderRadius: radius.pill },
  mediaTabActive: { backgroundColor: colors.bg.surface3 },
  // v3.160(대표): 커버 가로 꽉 차게(엣지-투-엣지) — stretch + 패딩/라운드 없음, 높이는 coverH 인라인
  coverWrapper: {
    marginTop: 8, // v3.161b: 커버 확대 몫 확보(12→8)
    alignSelf: 'stretch',
    alignItems: 'center',
  },
  coverArt: {
    width: '100%',
  },
  // v3.161: 노래 탭 커버 — 잘림 없는 정사각(크기는 coverH 인라인), 라운드 복원
  coverSquare: { borderRadius: 16 },
  // v3.161d: 동영상 탭 정사각 프레임 — 노래 탭과 동일 크기·라운드
  videoSquare: { borderRadius: 16, overflow: 'hidden' },
  // v3.371: MV 탭 — 가로 화면 끝까지 × 커버 높이, 영상은 비율 유지 가운데(남는 곳 검정)
  mvFrame: { alignSelf: 'stretch', backgroundColor: '#000', overflow: 'hidden' },
  mvSubWrap: { position: 'absolute', alignItems: 'center' },
  // v3.458 [MvSaver] 영상 쉬는 중 안내(위쪽 가운데, 누르면 영상 다시)
  mvRestChip: { position: 'absolute', top: 8, alignSelf: 'center', backgroundColor: 'rgba(0,0,0,0.6)', borderRadius: 14, paddingHorizontal: 12, paddingVertical: 6 },
  mvRestChipText: { color: '#fff', fontSize: 12 },
  // v3.171: AI 생성 뱃지 (커버 우하단 — MAIDOL v137 관행)
  aiBadge: {
    position: 'absolute', right: 8, bottom: 8,
    backgroundColor: 'rgba(0,0,0,0.55)', borderRadius: 6,
    paddingHorizontal: 7, paddingVertical: 3,
  },
  aiBadgeText: { color: 'rgba(255,255,255,0.85)', fontSize: 10, fontWeight: '700' },
  coverPlaceholder: {
    backgroundColor: colors.bg.surface1,
    justifyContent: 'center',
    alignItems: 'center',
  },
  trackInfoContainer: {
    marginTop: 18, // v3.161c(대표): 이미지와 곡 제목 사이 숨 쉴 공간
    alignItems: 'center',
    paddingHorizontal: 32,
    width: '100%',
  },
  // v3.159: 제목 마퀴 — 컨테이너 폭 기준으로 넘침 판정하도록 stretch
  titleMarqueeWrap: { alignSelf: 'stretch' },
  trackTitle: {
    fontSize: 22,
    fontWeight: 'bold',
    color: colors.text.primary,
    marginBottom: 6,
    textAlign: 'center',
  },
  trackArtist: {
    fontSize: 15,
    color: colors.text.secondary,
    textAlign: 'center',
  },
  trackArtistArrow: {
    color: colors.accent.primary, fontSize: 16, fontWeight: '700',
  },
  progressContainer: {
    width: '100%',
    paddingHorizontal: 24,
    marginTop: 6, // v3.161c: 제목 여백 몫 회수(8→6)
  },
  slider: {
    width: '100%',
    height: 40,
  },
  timeRow: {
    flexDirection: 'row',
    justifyContent: 'space-between',
    paddingHorizontal: 4,
    marginTop: -4,
  },
  timeText: {
    fontSize: 12,
    color: colors.text.muted,
  },
  controlsRow: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'center',
    marginTop: 6, // v3.161c: 제목 여백 몫 회수(10→6)
    gap: 18,
  },
  controlButton: {
    width: 48,
    height: 48,
    justifyContent: 'center',
    alignItems: 'center',
  },
  controlButtonSmall: {
    width: 40,
    height: 40,
    justifyContent: 'center',
    alignItems: 'center',
  },
  modeIcon: {
    fontSize: 20,
    color: colors.text.muted,
  },
  modeIconActive: {
    color: colors.accent.primary,
  },
  prevNextIcon: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 2,
  },
  triangleLeft: {
    width: 0,
    height: 0,
    borderTopWidth: 10,
    borderBottomWidth: 10,
    borderRightWidth: 14,
    borderTopColor: 'transparent',
    borderBottomColor: 'transparent',
    borderRightColor: colors.text.primary,
  },
  triangleRight: {
    width: 0,
    height: 0,
    borderTopWidth: 10,
    borderBottomWidth: 10,
    borderLeftWidth: 14,
    borderTopColor: 'transparent',
    borderBottomColor: 'transparent',
    borderLeftColor: colors.text.primary,
  },
  playButton: {
    width: 72,
    height: 72,
    borderRadius: 36,
    backgroundColor: colors.accent.primary,
    justifyContent: 'center',
    alignItems: 'center',
  },
  pauseIcon: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 6,
  },
  pauseBar: {
    width: 6,
    height: 24,
    backgroundColor: colors.text.primary,
    borderRadius: 2,
  },
  playTriangle: {
    width: 0,
    height: 0,
    borderTopWidth: 16,
    borderBottomWidth: 16,
    borderLeftWidth: 26,
    borderTopColor: 'transparent',
    borderBottomColor: 'transparent',
    borderLeftColor: colors.text.primary,
    marginLeft: 4,
  },
  // v3.53: 고정 gap 48로 5버튼(492px)이 화면(390px)을 넘어 '좋아요'가 좌측으로 잘렸던 문제 —
  // 화면 폭 기준 균등 배치로 변경(어떤 기기 폭에서도 안 넘침)
  actionsRow: {
    flexDirection: 'row',
    justifyContent: 'space-evenly',
    alignSelf: 'stretch',
    width: '100%',
    paddingHorizontal: 8,
    marginTop: 6, // v3.161c: 제목 여백 몫 회수(8→6)
    marginBottom: 2,
  },
  // 재생목록(큐) 모달
  queueOverlay: { flex: 1, backgroundColor: 'rgba(0,0,0,0.6)', justifyContent: 'flex-end' },
  queueSheet: {
    backgroundColor: colors.bg.surface1,
    borderTopLeftRadius: radius.xxl, borderTopRightRadius: radius.xxl,
    padding: spacing.xl, paddingBottom: spacing.xxl,
  },
  queueHead: { flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between', marginBottom: spacing.md },
  queueRow: {
    flexDirection: 'row', alignItems: 'center',
    borderBottomWidth: StyleSheet.hairlineWidth, borderBottomColor: colors.border.subtle,
  },
  queueRowMain: { flex: 1, flexDirection: 'row', alignItems: 'center', gap: spacing.sm, paddingVertical: spacing.md },
  actionBtn: {
    alignItems: 'center',
    justifyContent: 'center',
    flex: 1,
    minWidth: 0, // 폭 균등 분할 — 고정 minWidth가 오버플로 원인이었음
  },
  actionIcon: {
    fontSize: 24,
    lineHeight: 28,
    color: colors.text.muted,
    marginBottom: 6,
    textAlign: 'center',
    width: 32,
    includeFontPadding: false as any,
  },
  actionIconActive: {
    color: colors.accent.primary,
  },
  actionLabel: {
    fontSize: 12,
    lineHeight: 16,
    color: colors.text.muted,
    textAlign: 'center',
  },
  swipeUpButton: {
    width: '100%',
    alignItems: 'center',
    paddingTop: 10,
    paddingBottom: 18,
    borderTopWidth: 1,
    borderTopColor: colors.bg.surface1,
  },
  swipeUpHandle: {
    width: 40,
    height: 4,
    borderRadius: 2,
    backgroundColor: colors.border.default,
    marginBottom: 6,
  },
  swipeUpText: {
    fontSize: 13,
    color: colors.text.secondary,
  },
  // v3.179(검증픽스): v3.178 Modal→인라인 전환으로 미사용된 sheetOverlay/sheetDismissArea/sheetContainer 제거
  sheetHandleArea: {
    alignItems: 'center',
    paddingTop: 12,
    paddingBottom: 8,
  },
  sheetHandle: {
    width: 40,
    height: 4,
    borderRadius: 2,
    backgroundColor: colors.border.default,
  },
  // v3.180(대표): 탭 하단 가로줄 제거
  sheetTabBar: {
    flexDirection: 'row',
    paddingHorizontal: 16,
    paddingBottom: 4,
  },
  commentsHeader: {
    fontSize: 15, fontWeight: '700', color: colors.text.primary, marginBottom: 12,
  },
  sheetTab: {
    flex: 1,
    paddingVertical: 12,
    alignItems: 'center',
    borderBottomWidth: 2,
    borderBottomColor: 'transparent',
  },
  sheetTabActive: {
    borderBottomColor: colors.accent.primary,
  },
  sheetTabText: {
    fontSize: 14,
    fontWeight: '600',
    color: colors.text.muted,
  },
  sheetTabTextActive: {
    color: colors.accent.primary,
  },
  sheetContent: {
    flex: 1,
    padding: 20,
  },
  // v3.178: 상세토글 인라인 패널(모달 아님) — 헤더 아래 화면을 flex로 채움
  // container 가 alignItems:'center' 라 명시적 전체폭 필요
  detailWrap: {
    flex: 1,
    width: '100%',
    alignSelf: 'stretch',
  },
  // v3.180: 축소 미니 플레이어 — components/MiniPlayer.tsx 와 동일 규격
  miniPlayerWrap: {
    backgroundColor: colors.bg.surface1,
    borderBottomWidth: 1,
    borderBottomColor: colors.border.subtle,
  },
  miniProgressBar: { height: 2, backgroundColor: colors.border.subtle },
  miniProgressFill: { height: 2, backgroundColor: colors.accent.primary },
  miniPlayer: {
    flexDirection: 'row',
    alignItems: 'center',
    paddingHorizontal: 12,
    paddingVertical: 8,
  },
  miniInfoTap: { flex: 1, flexDirection: 'row', alignItems: 'center' },
  miniCover: { width: 40, height: 40, borderRadius: 6, backgroundColor: colors.bg.deepest },
  miniInfo: { flex: 1, marginHorizontal: 12 },
  miniTitle: { color: colors.text.primary, fontSize: 14, fontWeight: '600' },
  miniArtist: { color: colors.text.secondary, fontSize: 12, marginTop: 1 },
  miniSkipBtn: { width: 28, height: 28, justifyContent: 'center', alignItems: 'center' },
  miniPlayBtn: {
    width: 36, height: 36, borderRadius: 18,
    backgroundColor: colors.accent.primary,
    justifyContent: 'center', alignItems: 'center',
    marginHorizontal: 4,
  },
  miniCloseIcon: { color: colors.text.muted, fontSize: 16 },
  sheetText: {
    fontSize: 15,
    color: colors.text.secondary,
    lineHeight: 24,
  },
  sheetEmptyText: {
    fontSize: 14,
    color: colors.text.muted,
    textAlign: 'center',
    marginTop: 40,
  },
  detailText: {
    fontSize: 14,
    color: colors.text.secondary,
    marginBottom: 10,
    lineHeight: 20,
  },
  detailSectionTitle: {
    fontSize: 13,
    color: colors.accent.primary,
    fontWeight: '700',
    marginBottom: 8,
    letterSpacing: 0.5,
  },
  // v3.473 [StoryPrivate]
  storyHeadRow: { flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between', marginBottom: 8, minHeight: 28 },
  storyPrivateToggle: { flexDirection: 'row', alignItems: 'center', gap: 4 },
  storyPrivateLabel: { fontSize: 12, color: colors.text.muted },
  detailHelperText: {
    fontSize: 12,
    color: colors.text.muted,
    marginBottom: 12,
    lineHeight: 18,
  },
  // v3.54: 가로 스크롤 카드 — 제품 사진 확대(88→150)
  outfitItem: {
    width: 168, alignItems: 'center',
    padding: 8, borderRadius: 10,
    backgroundColor: colors.bg.surface1,
    borderWidth: 1, borderColor: colors.border.subtle,
  },
  // v3.180(대표): 투명 png 제품컷이 어두운 배경에 묻힘 — 흰 배경으로 옷이 잘 보이게
  outfitItemImg: { width: 150, height: 150, borderRadius: 8, backgroundColor: '#fff' },
  // v3.174: 착장 카드 위시 하트 — ArtistCody wishBtn과 동일 규격
  outfitWishBtn: {
    position: 'absolute', top: 6, right: 6,
    width: 28, height: 28, borderRadius: 14,
    backgroundColor: 'rgba(0,0,0,0.55)',
    justifyContent: 'center', alignItems: 'center',
  },
  // v3.55: 레일 좌우 화살표 — 이미지 세로 중앙 부근에 반투명 원형 버튼
  outfitArrow: {
    position: 'absolute', top: 78,
    width: 34, height: 34, borderRadius: 17,
    backgroundColor: 'rgba(14, 11, 30, 0.72)',
    borderWidth: 1, borderColor: colors.border.subtle,
    alignItems: 'center', justifyContent: 'center',
  },
  outfitArrowLeft: { left: 2 },
  outfitArrowRight: { right: 2 },
  outfitItemImgPh: { justifyContent: 'center', alignItems: 'center' },
  outfitItemCat: { fontSize: 10, color: colors.accent.primary, fontWeight: '700', marginTop: 6, letterSpacing: 0.3 },
  outfitItemName: { fontSize: 11, color: colors.text.primary, textAlign: 'center', marginTop: 2, marginBottom: 8 },
  outfitDetailBtn: {
    alignSelf: 'stretch',
    paddingVertical: 6,
    borderRadius: 6,
    backgroundColor: colors.accent.primary,
    alignItems: 'center',
  },
  outfitDetailBtnText: { color: colors.text.primary, fontSize: 11, fontWeight: '700' },
  outfitDetailBtnDisabled: {
    backgroundColor: 'transparent',
    borderWidth: 1, borderColor: colors.border.subtle,
  },
  outfitDetailBtnTextDisabled: { color: colors.text.muted, fontSize: 11, fontWeight: '600' },
  // v3.160: 가사 공유 버튼(상세 시트 가사 탭 상단)
  lyricsShareBtn: {
    flexDirection: 'row', alignItems: 'center', justifyContent: 'center', gap: 6,
    alignSelf: 'flex-end', paddingHorizontal: 12, paddingVertical: 6, marginBottom: 8,
    borderRadius: radius.pill, borderWidth: 1, borderColor: colors.accent.primary,
  },
  lyricsShareText: { fontSize: 12, fontWeight: '700', color: colors.accent.primary },
  promptChipsBox: {
    marginTop: 16,
    padding: 12,
    backgroundColor: colors.bg.surface1,
    borderRadius: 10,
    borderWidth: 1,
    borderColor: colors.border.subtle,
  },
  promptChipsLabel: {
    fontSize: 11,
    color: colors.accent.primary,
    fontWeight: '700',
    marginBottom: 8,
    letterSpacing: 0.5,
  },
  promptChipsRow: {
    flexDirection: 'row',
    flexWrap: 'wrap',
    gap: 8,
  },
  promptChip: {
    backgroundColor: colors.bg.surface2,
    borderRadius: 8,
    paddingHorizontal: 10,
    paddingVertical: 6,
    minWidth: 80,
    maxWidth: '100%', // v3.53: 긴 값이 있어도 시트 폭을 넘지 않게
  },
  promptChipLabel: {
    fontSize: 10,
    color: colors.text.muted,
    marginBottom: 2,
  },
  promptChipValue: {
    fontSize: 13,
    color: colors.text.primary,
    fontWeight: '600',
    flexShrink: 1, // 칩 안에서 줄바꿈 허용
  },
  adsSection: {
    width: '100%',
    paddingTop: 8,
    paddingBottom: 4,
  },
  adsSectionTitle: {
    fontSize: 12,
    color: colors.text.secondary,
    fontWeight: '600',
    marginLeft: 16,
    marginBottom: 8,
  },
  adChip: {
    width: 100,
    marginRight: 10,
    backgroundColor: colors.bg.surface1,
    borderRadius: 10,
    padding: 6,
    borderWidth: 1,
    borderColor: colors.border.subtle,
  },
  adChipImg: {
    width: '100%',
    aspectRatio: 1,
    borderRadius: 6,
    marginBottom: 4,
  },
  adChipImgPlaceholder: {
    backgroundColor: colors.bg.surface2,
    justifyContent: 'center',
    alignItems: 'center',
  },
  adChipText: {
    fontSize: 11,
    color: colors.text.primary,
    fontWeight: '500',
  },
});

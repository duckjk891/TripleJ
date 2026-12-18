// v3.453 휴대폰 글자 크기와 무관하게 기본 크기 고정 — 반드시 맨 첫 줄(다른 모듈이 Text 를 쓰기 전)
import { fixedFontScaleResult } from './utils/fixedFontScale';
import { useEffect, useRef, useState } from 'react';
import { StatusBar } from 'expo-status-bar';
import { Text, TouchableOpacity, View, Platform, LogBox, AppState } from 'react-native';
import * as NavigationBar from 'expo-navigation-bar';

// 모바일 화면 하단에 뜨는 노란/빨간 LogBox 알림을 모두 숨김.
// (개발 중에도 사용자 데모 시 보기 싫으니 끔. 콘솔 로그는 그대로 유지됨.)
if (Platform.OS !== 'web') {
  LogBox.ignoreAllLogs(true);
}

// Android 하단 시스템 네비게이션 바 색상을 앱 배경과 통일 (#0a0a1a)
// edge-to-edge 모드에서도 동작.
if (Platform.OS === 'android') {
  NavigationBar.setBackgroundColorAsync('#0a0a1a').catch(() => {});
  NavigationBar.setButtonStyleAsync('light').catch(() => {});
}
// v3.91: 콘솔/오류 이벤트를 백엔드 /_logs/frontend 로 배치 전송 (MAIDOL main.jsx 관행 — 모듈 초기화 시 1회)
import { initRemoteLogger } from './utils/remoteLogger';
initRemoteLogger();
// v3.453 글자 크기 고정이 안 걸렸으면 기록(정상이면 조용히)
if (Platform.OS !== 'web' && !(fixedFontScaleResult.text && fixedFontScaleResult.input && fixedFontScaleResult.animated)) console.warn('[FixedFontScale] 적용 실패', fixedFontScaleResult);
// 화면 사용 분석(관리자 대시보드 '사용 분석' — 화면별 체류시간·이탈률)
import { initScreenAnalytics, trackScreen } from './utils/screenAnalytics';
import { recordRoute } from './utils/routeHistory';
initScreenAnalytics();
// v3.227 A-보완: 생성 job 전역 추적기(화면과 무관한 폴링 — 하이드레이션·세션 복원 대기는 내부에서 처리)
import { startGenerationTracker } from './services/generationTracker';
import { colors } from './theme/colors';
import { AppText } from './components/ui';
import { Feather } from '@expo/vector-icons';
import { NavigationContainer, LinkingOptions } from '@react-navigation/native';
import * as Linking from 'expo-linking';
import { holdModalsUntilPastSplash, navigationRef, resetToChartTab } from './services/navigationRef';
// v3.235 B5: 공유 링크 진입(`?track=`·`aidol://track/{id}`) → 곡 즉시 재생
import {
  captureNativeTrackLink,
  captureWebTrackLink,
  consumePendingTrackLink,
  peekPendingTrackLink,
} from './utils/trackLink';
// v3.376 [DmLink] 메일 등 외부 링크 `?open=dm` → 메시지함
import { captureWebDmLink, peekPendingDmLink, takePendingDmLink, captureNativeDmLink, requestDmInbox } from './utils/dmLink';
import { captureNativeReferral, captureInstallReferrerOnce } from './utils/pendingReferral'; // v3.391 [AppLinks]
import { openLoginModal } from './utils/loginModal';
import { createNativeStackNavigator } from '@react-navigation/native-stack';
import { createBottomTabNavigator } from '@react-navigation/bottom-tabs';
import { SafeAreaProvider, useSafeAreaInsets } from 'react-native-safe-area-context';
// v3.207(⑤): 키보드 근본 전환 — RN Keyboard 이벤트 대신 네이티브 WindowInsetsAnimationCompat 기반
// react-native-keyboard-controller. 루트 Provider 1회 설치(소비처는 DmChat·Modal 5종).
import { KeyboardProvider } from 'react-native-keyboard-controller';
import { DirectorType } from './components/Character';
import MiniPlayer from './components/MiniPlayer';
// v3.217 ①(b): 인앱 브라우저 감지·탈출 배너 — 웹 전용 컴포넌트(네이티브 즉시 null)
import InAppEscapeBanner from './components/InAppEscapeBanner';
import HomeHeaderActions from './components/HomeHeaderActions';
import AttendanceModal from './components/AttendanceModal';
import { useFonts } from 'expo-font'; // v3.405 상단바 로고 Inter Bold
import AppShareModal from './components/AppShareModal';
import StarGuideModal from './components/StarGuideModal';
import { showAlert } from './utils/appAlert';
import { useEarnGuideStore, unpromptedEarnNews } from './stores/earnGuideStore';
import { useAuthStore, restoreSession } from './stores/authStore';
import { isAccountSuspendedCallback, notifyAccountSuspended } from './utils/kidsRestricted';
import { startKidsForegroundRefresh } from './utils/kidsRefresh';
// v3.207 ⑪: 튜토리얼 first-run 게이트 — 부팅 1회 판별(신규 설치 vs 기존 유저)
import {
  clearServerTutorialSeen,
  initTutorialGate,
  syncTutorialSeenFromServer,
} from './utils/tutorialGate';
import { initRewardedAds } from './hooks/useRewardedSkipAd';
import { waitModalTurn } from './utils/modalTurn'; // v3.384 [ModalTurn]
import { startWebInstallPopup } from './utils/webInstallPopup'; // v3.475
import { getStarStationStatus, claimStarStationWithNotice, durationLabel } from './services/starStationService'; // v3.388
import { initNativePush, onNativePushOpened, onWebPushOpened, syncNativePushOnLogin, setNativePushAsker, pushNudgeKind, markPushNudged, enablePushFromNudge } from './services/pushService';
import { pushTargetFor, carolTarget } from './utils/pushTarget'; // v3.436
import { captureWebCarolLink, takeWebCarolLink, newReadyCarols, markCarolsTold } from './utils/carolLink'; // v3.444
import { useCarolStore } from './stores/carolStore';
import { isChildNow } from './utils/kidsMode';
import { fetchUnreleased, markNudged, nudgedToday, releaseNudgeText } from './utils/releaseNudge'; // v3.456 [ReleaseNudge]
import DmInboxScreen from './screens/DmInboxScreen';
import DmChatScreen from './screens/DmChatScreen';
import NotificationsScreen from './screens/NotificationsScreen';
import MyReportsScreen from './screens/MyReportsScreen';
import CreationReportScreen from './screens/CreationReportScreen'; // v3.359 창작 기록 보기
import BlockedUsersScreen from './screens/BlockedUsersScreen'; // v3.294 [Block]
import StarHistoryScreen from './screens/StarHistoryScreen'; // v3.230 A7-3
import StarChargeScreen from './screens/StarChargeScreen'; // ★(영상 단위) 충전 — 인앱결제(12-18, 시험용 진입)
import StarIapResumer from './components/StarIapResumer'; // ★ 결제 미완료 건 다시 처리
import { useRewardNotice } from './hooks/useRewardNotice'; // v3.230 A7-2
import { useUiStore } from './stores/uiStore';
import { usePlayerStore } from './stores/playerStore';
// v3.197(T4): 포그라운드 복귀 시 재생상태 리컨사일 — 죽은 사운드면 UI를 일시정지로 정합화(자동 재재생 금지)
import { initPlaybackReconciler, teardownPlaybackReconciler } from './services/playback';
import { usePointsStore } from './stores/pointsStore';
import api, { BACKEND_BASE_URL } from './services/api';

import SplashScreen from './screens/SplashScreen';
import ChartScreen from './screens/ChartScreen';
import PlaylistScreen from './screens/PlaylistScreen';
import FeedScreen from './screens/FeedScreen';
import SearchScreen from './screens/SearchScreen';
// v3.243 Phase1a: 커뮤니티(클럽) 탭 골격 — 검색 탭 자리를 대체(검색은 숨김 탭 + 차트 상단 검색바)
import CommunityScreen from './screens/CommunityScreen';
// v3.245 Phase1b: 클럽 개설·클럽 홈 — 숨김 탭(MyMusic 관행), 커뮤니티 탭에서 진입(딥링크 없음)
import ClubCreateScreen from './screens/ClubCreateScreen';
import ClubHomeScreen from './screens/ClubHomeScreen';
import ClubChatScreen from './screens/ClubChatScreen'; // v3.252 크루 단톡방
import CarolEventScreen from './screens/CarolEventScreen'; // v3.438 캐롤 크루 이벤트
import ClubAlbumScreen from './screens/ClubAlbumScreen'; // v3.305 크루 앨범(대표곡·참여 미션)
import { captureWebClubLink, captureNativeClubLink, peekPendingClubLink, takePendingClubLink } from './utils/clubLink';
import { processPendingClubJoin } from './utils/clubJoin';
import WinterLogo from './components/winter/WinterLogo'; // v3.442 [Winter]
import { isWinterSeason } from './utils/winter';
import MapScreen from './screens/MapScreen';
import MyMusicScreen from './screens/MyMusicScreen';
import SettingsScreen from './screens/SettingsScreen';
import DialogueScreen from './screens/DialogueScreen';
import LyricsInputScreen from './screens/LyricsInputScreen';
import LyricsPromptReviewScreen from './screens/LyricsPromptReviewScreen';
import StorySongInputScreen from './screens/StorySongInputScreen'; // v3.410 낙서·사진 → 노래(재료 담기)
import StorySongReadScreen from './screens/StorySongReadScreen'; // v3.410 이런 마음이 보여요
import LyricsLoadingScreen from './screens/LyricsLoadingScreen';
import LyricsResultScreen from './screens/LyricsResultScreen';
// v3.202(J): ComposerInputScreen 삭제 — v3.131부터 도달 불가한 죽은 화면(진입 경로 없음) 폐기
import ComposerSelectScreen from './screens/ComposerSelectScreen';
import MusicGenerationScreen from './screens/MusicGenerationScreen';
import MusicLoadingScreen from './screens/MusicLoadingScreen';
// v3.222 ②: Inst 생성 → 작곡 진행 화면(1~5 스텝·폴링·완료 미리듣기) — 마이페이지 ⋮에서 진입
import InstLoadingScreen from './screens/InstLoadingScreen';
import MusicResultScreen from './screens/MusicResultScreen';
import GenerationHistoryScreen from './screens/GenerationHistoryScreen';
import CoverGenerationScreen from './screens/CoverGenerationScreen';
import VideoDirectorScreen from './screens/VideoDirectorScreen';
import PlayerScreen from './screens/PlayerScreen';
import LevelUpModal from './components/LevelUpModal';
import AppDialogHost from './components/AppDialogHost';
import LoginModalHost from './components/auth/LoginModalHost'; // v3.276: 전역 로그인 모달
import WelcomeGuide from './components/WelcomeGuide'; // v3.276: 첫 실행 이미지형 웰컴 팝업(화면별 튜토리얼 대체)
import UpdateGate from './components/UpdateGate'; // v3.324 앱 업데이트 안내(필수·선택)
import SignupCompleteGate from './components/auth/SignupCompleteGate'; // v3.333 소셜 가입 마무리(서버 스위치 켜기 전엔 미표시)
import AccountMergeHost from './components/auth/AccountMergeHost'; // v3.352 1인 1계정 통합 화면
import IdentityNudgeHost from './components/auth/IdentityNudgeHost'; // v3.352 ⭐ 본인인증 유도
import TrackingPromptHost from './components/TrackingPromptHost'; // v3.384 [ATT] 로그인 직후 추적 허용 1회
import { withScreenDialogHost } from './components/ScreenDialogHost'; // v3.397 모달 화면 안 다이얼로그(iOS)
import { captureWebIdentityReturn } from './utils/identityReturn'; // v3.349
import PolicyReconsentGate from './components/consent/PolicyReconsentGate'; // v3.340 처리방침 재동의
import PolicyConsentHost from './components/consent/PolicyConsentHost'; // v3.341 디렉터 진입 동의 게이트
import { notifyBootAuthSettled } from './utils/bootAuth';
// v3.232 K4(B8): 어린이 계정 첫 로그인 1회 온라인 안전 안내(일반 사용자 무동작)
import KidsSafetyNotice from './components/kids/KidsSafetyNotice';
import ArtistInputScreen from './screens/ArtistInputScreen';
import ArtistLoadingScreen from './screens/ArtistLoadingScreen';
import FaceVerifyScreen from './screens/FaceVerifyScreen';
import ArtistResultScreen from './screens/ArtistResultScreen';
import MyArtistsScreen from './screens/MyArtistsScreen';
import VoiceManageScreen from './screens/VoiceManageScreen';
import VoiceCloneWizardScreen from './screens/VoiceCloneWizardScreen';
import LyricsBookScreen from './screens/LyricsBookScreen';
import ComposeLyricsPickScreen from './screens/ComposeLyricsPickScreen';
import ArtistCodyScreen from './screens/ArtistCodyScreen';
import ArtistDetailScreen from './screens/ArtistDetailScreen';
import UserChannelScreen from './screens/UserChannelScreen';
import FeedComposeScreen from './screens/FeedComposeScreen';
import AgencyProfileScreen from './screens/AgencyProfileScreen';
import FeedDetailScreen from './screens/FeedDetailScreen';
import { withSocialAgeGate } from './components/social/SocialAgeGate';
import DirectorLineupScreen from './screens/DirectorLineupScreen';
import AlbumDetailScreen, { exitAlbum } from './screens/AlbumDetailScreen';
// v3.100(A-10): 직접 음원 파일 업로드
import TrackUploadScreen from './screens/TrackUploadScreen';
// v3.104(B-5): 커버 보관함 — 열람/삭제 + 선택 모드({ select: true })로 커버 재사용
import CoverLibraryScreen from './screens/CoverLibraryScreen';
// v3.211: expo-audio 백그라운드 재생 스파이크 검증 화면 — 설정 최하단 '재생 엔진 테스트'로 진입.
// 스파이크 기간 한정(이관 완료 후 화면·진입 행·이 등록 제거 예정).
import AudioSpikeScreen from './screens/AudioSpikeScreen';
// v3.237 A조: 곡 공유 문구 화면(⋯ 시트 '공유하기' 목적지)
import ShareComposeScreen from './screens/ShareComposeScreen';
import VoiceConsentHost from './components/consent/VoiceConsentHost'; // v3.334 음성 데이터 처리 동의
import PhotoConsentHost from './components/consent/PhotoConsentHost'; // v3.360 얼굴 사진 AI 처리 동의

// v3.331 [SocialAgeGate]: iOS 13세 미만 소셜 차단(Apple Declared Age Range) — Android·웹은 그대로 통과
const GatedFeedScreen = withSocialAgeGate(FeedScreen, 'Feed');
import { initCrewPreviewWatcher } from './utils/crewPreview';
const GatedCommunityScreen = withSocialAgeGate(CommunityScreen, 'Community');
const GatedClubHomeScreen = withSocialAgeGate(ClubHomeScreen, 'ClubHome');
const GatedFeedDetailScreen = withSocialAgeGate(FeedDetailScreen, 'FeedDetail');
// v3.397 [ModalTurn]: 네이티브 모달 화면은 화면 안에서 다이얼로그를 띄운다(iOS — 루트 다이얼로그는 모달 화면 위에 못 뜸)
const PlayerScreenD = withScreenDialogHost(PlayerScreen, 'Player');
const SettingsScreenD = withScreenDialogHost(SettingsScreen, 'Settings');
const FeedComposeScreenD = withScreenDialogHost(FeedComposeScreen, 'FeedCompose');
const ShareComposeScreenD = withScreenDialogHost(ShareComposeScreen, 'ShareCompose');
const DialogueScreenD = withScreenDialogHost(DialogueScreen, 'Dialogue');
// v3.399 [iOS]: 아래에서 올라오는 화면(플레이어·설정·피드 작성·공유)을 iOS 에서는 시트(modal) 대신 일반 화면(card)으로 —
// 시트 위에는 앱 루트 팝업(출석·별 안내·초대·동의·로그인 창·확인 창)이 뜨지 못하고, 시트에서 연 다음 화면도 다시 시트로 쌓였다
// (대표 아이폰 실기기 10-22 '팝업 무반응'). 올라오는 애니메이션은 그대로, 안드로이드는 종전 그대로.
const IOS_SCREEN_PRESENTATION = Platform.OS === 'ios' ? ('card' as const) : ('modal' as const);

export type StudioStackParamList = {
  Map: undefined;
  Dialogue: {
    directorType: DirectorType;
    directorName: string;
    directorRole: string;
    directorY: number;
  };
  // v3.256 [MakeLike]: 차트 시트 '이 곡 느낌으로 만들기' 직행 진입 — 안내 문구(title)·기마운트 재수화 키(nonce)
  LyricsInput: { makeLike?: { title?: string; nonce?: string } } | undefined;
  LyricsPromptReview: undefined;
  // v3.410 [StorySong] 재료 담기(입력은 utils/storySong setStoryInput 1회용) → 이런 마음이 보여요(feedId = 노래 붙일 낙서)
  StorySongInput: { nonce?: string } | undefined;
  StorySongRead: { feedId?: string; guest?: boolean } | undefined;
  // v3.228 W3: jobId — 진행 중 작사 이어보기(POST 없이 추적 레코드 구독)
  LyricsLoading: { jobId?: string } | undefined;
  LyricsResult: undefined;
  ComposerSelect: undefined;
  MusicGeneration: undefined;
  // v3.93: resumeGenerationId — 생성 이력에서 진행 중 생성을 이어볼 때 폴링 재개 모드
  MusicLoading: { resumeGenerationId?: string } | undefined;
  // v3.222 ②: Inst 생성 진행·완료 미리듣기 — trackId=원곡, resume=409(이미 진행 중) 폴링만 재개
  InstLoading: { trackId: string; title?: string; resume?: boolean; nonce?: string };
  // v3.93: alreadySaved — 이력에서 트랙 확정(발매)된 완료 생성으로 진입 시 재저장 방지
  // v3.102: useVoiceConverted 파라미터 제거 — v216에서 서버 /voice-convert/* 삭제, 기능 제거 확정
  MusicResult: { alreadySaved?: boolean } | undefined;
  // v3.93: 생성 이력 목록 (진행중 이어보기 / 완료 결과 / 실패 확인·삭제)
  GenerationHistory: undefined;
  CoverGeneration: undefined;
  VideoDirector: { initialTrackId?: string; initialFormat?: 'sns'; menuNonce?: number } | undefined; // v3.221: 마이페이지 다운로드(영상) 연결 — 선곡 프리셋 · v3.402 곡 ⋮ SNS 공유는 형식까지
  // v3.81: 아티스트 1명=슬롯 1개 모델 — 목록(MyArtists)에서 slot/forceKind 파라미터로 진입
  // v3.103(B-1): characterId — 서버 다중 아티스트(cid) 진입. slot은 레거시(me 폴백) 전용.
  //   ArtistInput.characterId = 재생성 대상(kind 불일치 400 → forceKind 동반 필수)
  ArtistInput: { forceKind?: 'real' | 'virtual'; characterId?: string } | undefined;
  ArtistLoading: undefined;
  FaceVerify: undefined;
  ArtistResult: { slot?: 'real' | 'virtual'; characterId?: string } | undefined;
  MyArtists: undefined;
  ArtistCody: undefined;
  // v3.141: mode 'voices' = 순수 내 목소리 모드(아티스트 UI 숨김 — 마이페이지·작곡 진입)
  VoiceManage: { select?: 'artist'; mode?: 'voices' } | undefined;
  // v3.83: 정식 보이스 클로닝(노래+문장낭독) 4단계 위저드 — resumeCloneId로 2/3단계 재개
  VoiceCloneWizard: { resumeCloneId?: string } | undefined;
  LyricsBook: undefined;
  // v3.131: 작곡 첫 질문 — 대화형 가사 선택
  ComposeLyricsPick: undefined;
};

export type RootStackParamList = {
  Splash: undefined;
  MainTabs: undefined;
  Settings: undefined;
  Player: { track: any };
  DmInbox: undefined;
  Notifications: undefined;
  MyReports: undefined;
  CreationReport: { trackId: string; title?: string }; // v3.359
  BlockedUsers: undefined;
  // v3.230 A7-3(D8): 스타(⭐) 적립·사용 내역
  StarHistory: undefined;
  // ★(영상 단위) 충전 — 인앱결제. 마이룸 ⑧ 생기기 전 설정 시험 행에서 진입
  StarCharge: undefined;
  // prefill — 입력창 프리필(자동 전송 X). v3.247 클럽 삭제 요청 초안이 사용.
  // v3.285: CS 오류신고 프리필(v3.95)은 폐지 — 오류 신고는 설정 IssueReportModal → POST /api/issues 전용 접수
  DmChat: { conversation: any; prefill?: string };
  // v3.252: 크루 채팅 풀스크린(자체 헤더 — DmChat 관행). isOwner 는 롱프레스 삭제 권한 판단용.
  ClubChat: { clubId: string; name?: string; isOwner?: boolean };
  // v3.205(④): initialTab — 설정 '공지사항' 진입 시 커뮤니티 탭(공지) 직행. 미지정 시 기존 music 탭 시작.
  UserChannel: { authorId: string; name?: string; initialTab?: 'music' | 'artists' | 'feed' | 'community' };
  // v3.115: kind='community' — 마이페이지 커뮤니티 탭 [새 공지 작성] 진입(작성 payload kind 반영)
  // v3.245: kind='club' + clubId — 클럽 게시판 글쓰기(ClubHome 진입, payload kind='club'+club_id)
  FeedCompose: { kind?: 'feed' | 'community' | 'club'; clubId?: string; diaryDate?: string; editFeed?: any; attachTrackId?: string; attachTrack?: any; startWith?: 'camera' } | undefined;
  // v3.95(A-21): 피드 단건 착지(공유/딥링크 목적지)
  FeedDetail: { feedId: string };
  ArtistDetail: { artistId: string; artistName?: string };
  // v3.220 ①: AlbumDetail은 RootStack → MainTabs 숨김 탭으로 이동(하단 탭바 유지 — MyMusic 관행).
  // params: { albumId, from?: 'Chart'|'MyMusic'|'UserChannel', fromParams?: UserChannel 재push 파라미터 }
  // v3.120: 앨범 AI 커버 — 작업실 자켓 커버와 동일한 이미지 디렉터 대화 화면(CoverGenerationScreen 앨범 모드).
  // 확정 시 PATCH /albums/{id}/cover(objectName) 후 goBack → AlbumDetail이 focus에서 재조회.
  AlbumCoverGeneration: { albumMode: { albumId: string; albumTitle: string; trackTitles?: string[] } };
  // v3.100(A-10): 직접 음원 파일 업로드 — 마이뮤직 작곡 탭에서 진입
  TrackUpload: undefined;
  // v3.104(B-5): 커버 보관함 — select=true면 선택 모드(coverLibraryStore.pickedCover에 쓰고 goBack)
  CoverLibrary: { select?: boolean } | undefined;
  AgencyProfile: { uploaderNickname: string; uploaderId?: string };
  DirectorLineup: undefined;
  // v3.211: expo-audio 백그라운드 재생 스파이크(기간 한정 — 이관 후 제거 예정)
  AudioSpike: undefined;
  // v3.237 A조: 곡 공유 문구 화면 — track = 표시 필드만(id·title·artist_name·cover), isOwn = 내 곡 문구, src = 측정용 진입 화면
  ShareCompose: {
    track: {
      id: string; title?: string; artist_name?: string; cover_image?: string; cover_image_url?: string;
      // v3.237 버그 1: 공유 문구 아티스트 판정(폴백) — 실제 캐릭터 정보
      character_id?: string; user_character_snapshot?: { name: string };
    };
    isOwn?: boolean;
    src?: string;
  };
};

const RootStack = createNativeStackNavigator<RootStackParamList>();
const StudioStack = createNativeStackNavigator<StudioStackParamList>();
const Tab = createBottomTabNavigator();

function StudioNavigator() {
  return (
    <StudioStack.Navigator
      initialRouteName="Map"
      screenOptions={{
        headerShown: false,
        contentStyle: { backgroundColor: colors.bg.deepest },
        animation: 'fade',
      }}
    >
      <StudioStack.Screen name="Map" component={MapScreen} />
      <StudioStack.Screen
        name="Dialogue"
        component={DialogueScreenD}
        options={{
          // v3.398: iOS 는 transparentModal 이 앱 전체를 덮어 작업실 상단바(뒤로 화살표)·하단 탭이 가려져
          // 디렉터 대화·작사 진행에서 빠져나갈 수 없었다(대표 실기기 10-22, 심사 iPad 도 동일 위험).
          // contained = 작업실 영역 안에만 띄움(안드로이드와 같은 모양) — 상단바 화살표가 보인다.
          presentation: Platform.OS === 'ios' ? 'containedTransparentModal' : 'transparentModal',
          animation: 'fade',
        }}
      />
      <StudioStack.Screen name="LyricsInput" component={LyricsInputScreen} />
      <StudioStack.Screen
        name="LyricsPromptReview"
        component={LyricsPromptReviewScreen}
      />
      <StudioStack.Screen name="StorySongInput" component={StorySongInputScreen} />
      <StudioStack.Screen name="StorySongRead" component={StorySongReadScreen} />
      <StudioStack.Screen
        name="LyricsLoading"
        component={LyricsLoadingScreen}
        options={{ gestureEnabled: false }}
      />
      <StudioStack.Screen name="LyricsResult" component={LyricsResultScreen} />
      <StudioStack.Screen
        name="ComposerSelect"
        component={ComposerSelectScreen}
      />
      <StudioStack.Screen
        name="MusicGeneration"
        component={MusicGenerationScreen}
      />
      <StudioStack.Screen
        name="MusicLoading"
        component={MusicLoadingScreen}
        options={{ gestureEnabled: false }}
      />
      {/* v3.222 ②: Inst 진행 화면 — gestureEnabled 기본(이탈 자유, 서버 백그라운드 진행) */}
      {/* v3.223 C-10: 요청별 nonce로 getId 부여 — top이 InstLoading이어도 같은 인스턴스(params만 교체) 재사용 대신 새 인스턴스 */}
      <StudioStack.Screen
        name="InstLoading"
        component={InstLoadingScreen}
        getId={({ params }) => params?.nonce ?? params?.trackId}
      />
      <StudioStack.Screen name="MusicResult" component={MusicResultScreen} />
      <StudioStack.Screen name="GenerationHistory" component={GenerationHistoryScreen} />
      <StudioStack.Screen name="CoverGeneration" component={CoverGenerationScreen} />
      <StudioStack.Screen name="VideoDirector" component={VideoDirectorScreen} />
      <StudioStack.Screen name="ArtistInput" component={ArtistInputScreen} />
      <StudioStack.Screen
        name="ArtistLoading"
        component={ArtistLoadingScreen}
        options={{ gestureEnabled: false }}
      />
      <StudioStack.Screen name="ArtistResult" component={ArtistResultScreen} />
      {/* v3.154: 얼굴 인증 — 실사+사진 생성 403 face_verification_required 진입 */}
      <StudioStack.Screen name="FaceVerify" component={FaceVerifyScreen} />
      <StudioStack.Screen name="MyArtists" component={MyArtistsScreen} />
      <StudioStack.Screen name="ArtistCody" component={ArtistCodyScreen} />
      <StudioStack.Screen name="VoiceManage" component={VoiceManageScreen} />
      <StudioStack.Screen name="VoiceCloneWizard" component={VoiceCloneWizardScreen} />
      <StudioStack.Screen name="LyricsBook" component={LyricsBookScreen} />
      <StudioStack.Screen name="ComposeLyricsPick" component={ComposeLyricsPickScreen} />
    </StudioStack.Navigator>
  );
}

function MiniPlayerWrapper() {
  const insets = require('react-native-safe-area-context').useSafeAreaInsets();
  // v3.82: 화면 단위 숨김(ArtistResult 등) — 렌더만 막고 오디오 재생은 유지
  const miniHidden = usePlayerStore((s) => s.miniHidden);
  // 탭 바 높이: 네이티브 49 + safeArea bottom. 웹은 탭바가 고정 54(:MainTabs) —
  // v3.217 ④: 49 기준이던 웹 미니 bottom의 5px 겹침을 웹 탭바 54 기준으로 정합.
  const tabBarHeight = (Platform.OS === 'web' ? 54 : 49) + insets.bottom;
  if (miniHidden) return null;
  return (
    <View style={{ position: 'absolute', bottom: tabBarHeight, left: 0, right: 0, zIndex: 999 }}>
      <MiniPlayer />
    </View>
  );
}

// 상단 헤더 로고 (차트=홈 전용) — v3.193: 스플래시 2막과 동일한 M|AI|DOL 분절(AI만 강조색)
// v3.405(대표 "로고가 영상과 달라 보인다"): 기기 기본 글꼴(아이폰 SF Pro·갤럭시 Roboto) 대신 Inter Bold 로 통일 —
//   SNS 공유 영상 로고와 같은 글꼴(OFL, 'MAIDOL' 6글자만 담은 2KB 부분 글꼴). 로드 전·실패 시 기존 기본 글꼴 굵게.
function LogoTitle() {
  const [logoFontReady] = useFonts({ MaidolLogo: require('./assets/fonts/MaidolLogo-InterBold.ttf') });
  if (isWinterSeason()) return <WinterLogo height={18} />; // v3.442 [Winter] 눈 쌓인 로고
  const logoFont = logoFontReady ? { fontFamily: 'MaidolLogo', fontWeight: 'normal' as const } : null;
  return (
    <AppText variant="title2" style={[{ letterSpacing: 1 }, logoFont]}>
      M<AppText variant="title2" tone="accent" style={logoFont}>AI</AppText>DOL
    </AppText>
  );
}

// 이전으로 돌아가기(←) → 홈(차트)
const BackIcon = ({ navigation }: any) => (
  <TouchableOpacity onPress={() => navigation.navigate('Chart')} style={{ marginLeft: 12 }} accessibilityLabel="뒤로">
    <Feather name="arrow-left" size={22} color={colors.text.primary} />
  </TouchableOpacity>
);

// 홈(차트) 헤더: 좌 로고 + 우 (출석체크·추천하기·마이페이지)
// v3.213: 상단바 튜토리얼 anchor는 차트 탭 헤더 인스턴스만 등록(다중 마운트 stale 좌표 방지)
const homeHeader = (navigation: any) => ({
  headerShown: true,
  headerTitle: () => <LogoTitle />,
  headerTitleAlign: 'left' as const,
  headerStyle: { backgroundColor: colors.bg.deepest },
  headerTintColor: colors.text.primary,
  headerRight: () => <HomeHeaderActions navigation={navigation} registerTutorialAnchors />,
});

// v3.75: 탭 헤더 = 좌측 페이지명 텍스트 + 우측은 차트와 동일한 액션(HomeHeaderActions).
// 차트만 좌측이 MAIDOL 로고, 작업실은 MapScreen이 기획사명+ⓘ로 headerTitle을 덮는다.
const titleHeader = (navigation: any, title: string) => ({
  headerShown: true,
  headerTitle: () => <AppText variant="subtitle">{title}</AppText>,
  headerTitleAlign: 'left' as const,
  headerStyle: { backgroundColor: colors.bg.deepest },
  headerTintColor: colors.text.primary,
  headerRight: () => <HomeHeaderActions navigation={navigation} />,
});

// v3.71: 스택 페이지 헤더 — 알림/메시지 등 RootStack 화면도 플레이리스트처럼 상단바에 타이틀이 뜨도록.
// pageHeader와 달리 뒤로가기는 goBack(진입 지점으로 복귀).
const stackHeader = (navigation: any, title: string) => ({
  headerShown: true,
  headerTitle: () => <AppText variant="subtitle">{title}</AppText>,
  headerStyle: { backgroundColor: colors.bg.deepest },
  headerTintColor: colors.text.primary,
  headerShadowVisible: false,
  headerLeft: () => (
    <TouchableOpacity onPress={() => navigation.goBack()} style={{ marginLeft: 12 }} accessibilityLabel="뒤로">
      <Feather name="arrow-left" size={22} color={colors.text.primary} />
    </TouchableOpacity>
  ),
});

function MainTabs() {
  // v3.217 ④: 웹 viewport-fit=cover 도입으로 insets.bottom이 실값이 될 수 있어(홈 인디케이터)
  // 웹 탭바 높이에 가산 — 콘텐츠 영역 54는 유지(react-navigation이 paddingBottom=inset 적용).
  const insets = useSafeAreaInsets();
  return (
    <Tab.Navigator
      screenOptions={{
        headerShown: false,
        tabBarStyle: {
          backgroundColor: colors.bg.deepest,
          borderTopColor: colors.border.subtle,
          borderTopWidth: 1,
          // 웹은 기본 49px에서 한글 받침이 잘림. 네이티브는 safe area 계산이 있어 고정 높이 금지
          ...(Platform.OS === 'web' ? { height: 54 + insets.bottom } : {}),
        },
        tabBarActiveTintColor: colors.accent.primary,
        tabBarInactiveTintColor: colors.text.muted,
        tabBarLabelStyle: {
          fontSize: 11,
          fontWeight: '600',
          lineHeight: 14,
        },
      }}
    >
      <Tab.Screen
        name="Chart"
        component={ChartScreen}
        options={({ navigation }) => ({
          tabBarLabel: '차트',
          tabBarIcon: ({ color, size }) => (
            <Feather name="bar-chart-2" size={size - 2} color={color} />
          ),
          ...homeHeader(navigation),
        })}
      />
      <Tab.Screen
        name="Playlist"
        component={PlaylistScreen}
        options={({ navigation }) => ({
          tabBarLabel: '플레이리스트',
          tabBarIcon: ({ color, size }) => (
            <Feather name="play-circle" size={size - 2} color={color} />
          ),
          ...titleHeader(navigation, '플레이리스트'), // v3.75: 좌측 페이지명 + 우측 차트와 동일 액션
        })}
      />
      <Tab.Screen
        name="Feed"
        component={GatedFeedScreen}
        options={({ navigation }) => ({
          // v3.389 [Diary]: 피드 탭 → 일기장(대표 결정 ⑤A — 이름 '일기장' · 펼친 책 아이콘)
          tabBarLabel: '낙서장',
          tabBarIcon: ({ color, size }) => (
            <Feather name="book-open" size={size - 2} color={color} />
          ),
          ...titleHeader(navigation, '낙서장'),
        })}
      />
      {/* v3.243 Phase1a: 검색 탭 자리 → 커뮤니티 탭. 검색은 숨김 탭(아래)으로 이동 — 차트 상단 검색바에서 진입 */}
      <Tab.Screen
        name="Community"
        component={GatedCommunityScreen}
        options={({ navigation }) => ({
          tabBarLabel: '커뮤니티',
          tabBarIcon: ({ color, size }) => (
            <Feather name="users" size={size - 2} color={color} />
          ),
          ...titleHeader(navigation, '커뮤니티'),
        })}
      />
      <Tab.Screen
        name="Studio"
        component={StudioNavigator}
        listeners={({ navigation }) => ({
          // Studio 탭 클릭 시 항상 Map으로 리셋 (Dialogue/ArtistInput 등에 갇혀있어도 Map 복귀)
          // v3.274 [43]: RN7 navigate 는 기존 Map 으로 "돌아가지 않고" 새 Map 을 쌓는다 —
          // 진행 화면(MusicLoading 등) 위에 Map 이 중첩돼 스택이 비정상 누적되던 결함. pop 복귀로 교정.
          tabPress: () => {
            const studioState = navigation.getState()?.routes?.find((r: any) => r.name === 'Studio')?.state;
            const hasMapBelow = !!studioState?.routes?.some((r: any) => r.name === 'Map');
            if (hasMapBelow) navigation.navigate('Studio', { screen: 'Map', pop: true } as any);
            else navigation.navigate('Studio', { screen: 'Map' });
          },
        })}
        options={({ navigation }) => ({
          tabBarLabel: '작업실',
          tabBarIcon: ({ color, size }) => (
            <Feather name="music" size={size - 2} color={color} />
          ),
          // v3.75: 기본은 '작업실' — MapScreen이 setOptions로 기획사명+ⓘ 타이틀로 덮는다
          ...titleHeader(navigation, '작업실'),
        })}
      />
      {/* 마이뮤직=마이페이지: 하단바에서 숨김(상단 👤로 진입). 설정은 이 화면 헤더 ⚙️로 진입. */}
      <Tab.Screen
        name="MyMusic"
        component={MyMusicScreen}
        options={({ navigation }) => ({
          tabBarButton: () => null,
          tabBarItemStyle: { display: 'none' },
          headerShown: true,
          headerTitle: () => <AppText variant="subtitle">마이페이지</AppText>,
          headerStyle: { backgroundColor: colors.bg.deepest },
          headerTintColor: colors.text.primary,
          headerLeft: () => <BackIcon navigation={navigation} />,
          headerRight: () => (
            <TouchableOpacity
              onPress={() => navigation.navigate('Settings')}
              style={{ marginRight: 16 }}
              accessibilityLabel="설정"
            >
              <Feather name="settings" size={20} color={colors.text.primary} />
            </TouchableOpacity>
          ),
        })}
      />
      {/* v3.243 Phase1a: 검색 = 숨김 탭(MyMusic 관행) — 차트 상단 검색바로 진입.
          route명 'Search' 유지: 기존 navigate('Search') 호환(외부 호출자 0건 실측·딥링크 무영향).
          느낌칩·비로그인 게이트·클릭로깅은 SearchScreen 내부 소관 — 무수정 보존. */}
      <Tab.Screen
        name="Search"
        component={SearchScreen}
        options={({ navigation }) => ({
          tabBarButton: () => null,
          tabBarItemStyle: { display: 'none' },
          headerShown: true,
          headerTitle: () => <AppText variant="subtitle">검색</AppText>,
          headerStyle: { backgroundColor: colors.bg.deepest },
          headerTintColor: colors.text.primary,
          headerLeft: () => <BackIcon navigation={navigation} />,
        })}
      />
      {/* v3.245 Phase1b: 클럽 개설/클럽 홈 — 숨김 탭(MyMusic 관행). ← 는 진입 지점인 커뮤니티 탭 복귀
          (BackIcon은 차트 복귀 고정이라 재사용하지 않고 동일 규격의 커뮤니티 복귀 아이콘 사용). 딥링크 없음. */}
      <Tab.Screen
        name="ClubCreate"
        component={ClubCreateScreen}
        options={({ navigation }) => ({
          tabBarButton: () => null,
          tabBarItemStyle: { display: 'none' },
          headerShown: true,
          headerTitle: () => <AppText variant="subtitle">크루 만들기</AppText>, // v3.252 리네이밍
          headerStyle: { backgroundColor: colors.bg.deepest },
          headerTintColor: colors.text.primary,
          headerShadowVisible: false,
          headerLeft: () => (
            <TouchableOpacity onPress={() => navigation.navigate('Community')} style={{ marginLeft: 12 }} accessibilityLabel="뒤로">
              <Feather name="arrow-left" size={22} color={colors.text.primary} />
            </TouchableOpacity>
          ),
        })}
      />
      <Tab.Screen
        name="ClubHome"
        component={GatedClubHomeScreen}
        options={({ navigation, route }) => ({
          tabBarButton: () => null,
          tabBarItemStyle: { display: 'none' },
          headerShown: true,
          // 기본은 진입 파라미터의 클럽명 — 상세 로드 후 화면이 setOptions로 실제 이름 반영
          headerTitle: () => <AppText variant="subtitle">{(route.params as any)?.name || '크루'}</AppText>, // v3.252 리네이밍
          headerStyle: { backgroundColor: colors.bg.deepest },
          headerTintColor: colors.text.primary,
          headerShadowVisible: false,
          headerLeft: () => (
            <TouchableOpacity onPress={() => navigation.navigate('Community')} style={{ marginLeft: 12 }} accessibilityLabel="뒤로">
              <Feather name="arrow-left" size={22} color={colors.text.primary} />
            </TouchableOpacity>
          ),
        })}
      />
      {/* v3.438 [Carol] 캐롤 크루 이벤트 — 숨김 탭(하단 탭바 유지) */}
      <Tab.Screen
        name="CarolEvent"
        component={CarolEventScreen}
        options={({ navigation }) => ({
          tabBarButton: () => null,
          tabBarItemStyle: { display: 'none' },
          headerShown: true,
          headerTitle: () => <AppText variant="subtitle">크리스마스 이벤트</AppText>,
          headerStyle: { backgroundColor: colors.bg.deepest },
          headerTintColor: colors.text.primary,
          headerShadowVisible: false,
          headerLeft: () => (
            <TouchableOpacity onPress={() => navigation.navigate('Chart')} style={{ marginLeft: 12 }} accessibilityLabel="뒤로">
              <Feather name="arrow-left" size={22} color={colors.text.primary} />
            </TouchableOpacity>
          ),
        })}
      />
      {/* v3.305 [ClubAlbum] 크루 앨범 — 숨김 탭(하단 탭바 유지). ← 는 그 크루 화면(플리·앨범 탭)으로 */}
      <Tab.Screen
        name="ClubAlbum"
        component={ClubAlbumScreen}
        options={({ navigation, route }) => ({
          tabBarButton: () => null,
          tabBarItemStyle: { display: 'none' },
          headerShown: true,
          headerTitle: () => <AppText variant="subtitle">크루 앨범</AppText>,
          headerStyle: { backgroundColor: colors.bg.deepest },
          headerTintColor: colors.text.primary,
          headerShadowVisible: false,
          headerLeft: () => (
            <TouchableOpacity
              onPress={() => navigation.navigate('ClubHome', { clubId: (route.params as any)?.clubId, name: (route.params as any)?.clubName, initialTab: 'playlists' })}
              style={{ marginLeft: 12 }}
              accessibilityLabel="뒤로"
            >
              <Feather name="arrow-left" size={22} color={colors.text.primary} />
            </TouchableOpacity>
          ),
        })}
      />
      {/* v3.220 ①: 앨범 상세 — RootStack에서 이 숨김 탭으로 이동(하단 탭바 유지, MyMusic 관행).
          ← 는 goBack이 firstRoute(차트)로 떨어지므로 from 파라미터 기반 exitAlbum으로 origin 복귀.
          진입: 차트 2곳·마이페이지 2곳(탭 형제 navigate)·채널(MainTabs 중첩 navigate). */}
      <Tab.Screen
        name="AlbumDetail"
        component={AlbumDetailScreen}
        options={({ navigation, route }) => ({
          tabBarButton: () => null,
          tabBarItemStyle: { display: 'none' },
          headerShown: true,
          headerTitle: () => <AppText variant="subtitle">앨범</AppText>,
          headerStyle: { backgroundColor: colors.bg.deepest },
          headerTintColor: colors.text.primary,
          headerShadowVisible: false,
          headerLeft: () => (
            <TouchableOpacity
              onPress={() => exitAlbum(navigation, (route as any).params)}
              style={{ marginLeft: 12 }}
              accessibilityLabel="뒤로"
            >
              <Feather name="arrow-left" size={22} color={colors.text.primary} />
            </TouchableOpacity>
          ),
        })}
      />
    </Tab.Navigator>
  );
}

// v3.388 [StarStation] 별 제작소에서 별이 다 만들어졌을 때만 1번 안내 — 출석 팝업 다음 차례(출석 1 > 제작소 0.5 > 새 소식 0).
// 같은 주기(started_at)는 앱 실행 중 한 번만 띄운다(나중에 → 앱 복귀 때마다 다시 뜨지 않게).
let starStationPromptedCycle = '';
let starStationPromptBusy = false;
async function promptStarStationIfFull(reason: string) {
  if (starStationPromptBusy || !useAuthStore.getState().user) return;
  starStationPromptBusy = true;
  try {
    const s = await getStarStationStatus();
    if (!s.ready || !s.reward || s.startedAt === starStationPromptedCycle) return;
    starStationPromptedCycle = s.startedAt;
    console.info('[StarStation] 다 참 → 팝업 차례 대기', { reason });
    await waitModalTurn('star-station', 0.5).promise;
    if (!useAuthStore.getState().user) return;
    showAlert('스타가 다 만들어졌어요', `스타 제작소에 스타 ${s.reward}개가 준비됐어요. 받으면 다음 스타를 바로 만들기 시작해요(${durationLabel(s.cycleSeconds)}).`, [
      { text: '나중에', style: 'cancel' },
      { text: `${s.reward}⭐ 받기`, onPress: () => { void claimStarStationWithNotice(); } },
    ]);
  } catch {
    // 조회 실패는 조용히 — 별 안내 창 카드에서 다시 볼 수 있다
  } finally {
    starStationPromptBusy = false;
  }
}

// v3.444 [Carol] 캐롤이 승인돼 스타룰렛을 돌릴 수 있게 되면 앱 안 팝업 1번(곡마다 기기당 1번) — 누르면 룰렛이 바로 열린다(대표 11-25)
let carolPromptBusy = false;
const onCarolScreen = () => navigationRef.isReady() && navigationRef.getCurrentRoute()?.name === 'CarolEvent';
async function promptCarolReady() {
  const uid = String(useAuthStore.getState().user?.id ?? '');
  const st = useCarolStore.getState();
  if (carolPromptBusy || !uid || !st.status?.active || st.uid !== uid || !st.status.ready) return;
  carolPromptBusy = true;
  try {
    if (!(await newReadyCarols(st.status.submissions)).length) return;
    await new Promise((r) => setTimeout(r, 900)); // 화면 전환 직후(웹 popstate)에 닫히지 않게
    await waitModalTurn('carol-ready', 0.4).promise;
    if (String(useAuthStore.getState().user?.id ?? '') !== uid) return;
    const ready = await newReadyCarols(useCarolStore.getState().status?.submissions ?? []); // 기다리는 사이 돌렸으면 빠진다
    if (!ready.length) return;
    await markCarolsTold(ready);
    if (onCarolScreen()) return; // 이벤트 화면에는 '돌리기' 버튼이 이미 보인다
    console.info('[Carol] 스타룰렛 안내', { count: ready.length });
    showAlert('스타룰렛을 돌릴 수 있어요', ready.length > 1
      ? `캐롤 ${ready.length}곡이 승인됐어요. 곡마다 한 번씩 돌릴 수 있어요.`
      : `「${(ready[0].title || '내 곡').slice(0, 30)}」이(가) 캐롤로 승인됐어요. 꽝 없이 ⭐를 받아요!`, [
      { text: '나중에', style: 'cancel' },
      { text: '룰렛 돌리기', onPress: () => { const t = carolTarget(ready[0].id); (navigationRef.navigate as any)(t.name, t.params); } },
    ]);
  } finally {
    carolPromptBusy = false;
  }
}

// v3.456 [ReleaseNudge] 만들어 두고 발매하지 않은 곡이 있으면 접속 때 하루 1번 '발매하면 ⭐' 안내(대표 11-29)
//  출석(1)·제작소(0.5)·캐롤(0.4) 다음, 알림 켜기(-1) 앞. [발매하러 가기] = 내 음악(곡 목록의 '차트에 업로드').
let releaseNudgeBusy = false;
async function promptReleaseNudge(reason: string) {
  const uid = String(useAuthStore.getState().user?.id ?? '');
  if (releaseNudgeBusy || !uid) return;
  releaseNudgeBusy = true;
  try {
    if (await nudgedToday(uid)) return;
    const info = await fetchUnreleased();
    if (!info || info.count <= 0) return;
    await waitModalTurn('release-nudge', 0.2).promise;
    if (String(useAuthStore.getState().user?.id ?? '') !== uid || (await nudgedToday(uid))) return;
    await markNudged(uid);
    const { title, body } = releaseNudgeText(info);
    console.info('[ReleaseNudge] 발매 안내', { reason, count: info.count, reward: info.reward });
    showAlert(title, body, [
      { text: '다음에', style: 'cancel' },
      { text: '발매하러 가기', onPress: () => { (navigationRef.navigate as any)('MainTabs', { screen: 'MyMusic' }); } },
    ]);
  } catch (err: any) {
    console.warn('[ReleaseNudge] 안내 실패', { message: err?.message });
  } finally {
    releaseNudgeBusy = false;
  }
}

// v3.436 [PushNudge] 알림을 안 켠 회원이 들어오면 켜기 안내(대표 11-24) — 다른 자동 팝업이 모두 끝난 뒤(-1), 처음 쓴 날은 묻지 않음
let pushNudgeBusy = false;
async function promptPushNudge() {
  if (pushNudgeBusy || !useAuthStore.getState().user || isChildNow()) return;
  pushNudgeBusy = true;
  try {
    const kind = await pushNudgeKind();
    if (!kind) return;
    await waitModalTurn('push-nudge', -1).promise;
    if (!useAuthStore.getState().user) return;
    await markPushNudged();
    console.info('[PushNudge] 알림 켜기 안내', { kind });
    showAlert('알림을 켜 볼까요?', '곡·커버가 완성됐을 때, 스타가 다 만들어졌을 때, 팔로우한 분의 새 곡과 낙서, 공지를 바로 알려드려요. 설정에서 언제든 끌 수 있어요.', [
      { text: '나중에', style: 'cancel' },
      {
        text: kind === 'settings' ? '설정 열기' : '알림 켜기',
        onPress: () => {
          if (kind === 'settings') {
            // 설정에서 켜고 돌아오면 그때 등록한다
            const sub = AppState.addEventListener('change', (st) => {
              if (st !== 'active') return;
              sub.remove();
              void syncNativePushOnLogin();
            });
            void Linking.openSettings();
            return;
          }
          void enablePushFromNudge().then((res) => {
            if (res === 'ok') showAlert('알림', '알림을 켰어요.');
            else if (res === 'failed') showAlert('알림', '알림을 켜지 못했어요. 설정 화면에서 다시 켜 주세요.');
          });
        },
      },
    ]);
  } finally {
    pushNudgeBusy = false;
  }
}

// 전역 모달(출석/초대) + 최초 로그인 시 출석 팝업 자동 오픈
function GlobalModals() {
  const user = useAuthStore((s) => s.user);
  const fetchBalance = usePointsStore((s) => s.fetchBalance);
  const prevUserRef = useRef<any>(null);
  // v3.230 A7-2: 가입 선물·추천 보상 1회 안내(로그인 직후·앱 복귀)
  useRewardNotice();
  // v3.304 [EarnNews]: 새 ⭐ 얻는 방법·미션 1회 안내 — 로그인 사용자, 버전당 1회(⭐ 안내를 이미 열어봤으면 생략)
  const earnGuide = useEarnGuideStore();
  const openStarGuideGlobal = useUiStore((s) => s.openStarGuide);
  useEffect(() => { void earnGuide.load(); }, []); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (!user || !earnGuide.loaded) return;
    const items = unpromptedEarnNews(earnGuide);
    if (!items.length) return;
    // v3.384 [ModalTurn]: 로그인 직후 다른 팝업(가입 마무리·출석·재동의·ATT)이 다 닫힌 뒤 차례로
    let turn: ReturnType<typeof waitModalTurn> | null = null;
    const t = setTimeout(() => {
      turn = waitModalTurn('earn-news', 0);
      turn.promise.then(() => {
        if (!useAuthStore.getState().user) return;
        earnGuide.markPrompted();
        console.info('[EarnNews] 새 소식 1회 안내', { ids: items.map((i) => i.id) });
        // v3.306: 짧게 — 항목명·한 줄 요약만, 상세는 상단 ⭐ 팝업(같은 화면)
        showAlert(`새 미션 ${items.length}개가 생겼어요`, items.map((i) => `• ${i.title}: ${i.short}`).join('\n'), [
          { text: '나중에', style: 'cancel' },
          { text: '미션 보기', onPress: () => openStarGuideGlobal() },
        ]);
      });
    }, 4000);
    return () => { clearTimeout(t); turn?.cancel(); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [user, earnGuide.loaded, earnGuide.seenIds, earnGuide.promptedIds]);
  useEffect(() => {
    const wasLoggedOut = !prevUserRef.current;
    prevUserRef.current = user;
    if (!user || !wasLoggedOut) return; // 로그인 전환(null→user)일 때만
    // v3.305 [ClubLink]: 비로그인 때 누른 '크루 가입하기' 이어서 처리 — 로그인 착지(차트 리셋) 뒤에 크루 화면으로
    setTimeout(() => {
      processPendingClubJoin((name, params) => (navigationRef.navigate as any)(name, params))
        .catch((err: any) => console.error('[ClubLink] 자동 가입 처리 실패', { message: err?.message }));
    }, 900);
    (async () => {
      if (__DEV__) console.info('[GlobalModals] 로그인 감지 — 별 잔액 + 출석 상태 확인');
      fetchBalance(); // 별 배지 즉시 갱신
      try {
        const { data } = await api.get('/attendance/status');
        if (data?.checked_today === false) {
          if (__DEV__) console.info('[GlobalModals] 오늘 미출석 → 출석 팝업 자동 오픈');
          // v3.384 [ModalTurn]: 로그인 창 닫힘·가입 마무리·재동의·ATT 뒤에 차례로(iOS 는 창 두 개를 겹쳐 띄우지 못함)
          const attendanceTurn = waitModalTurn('attendance', 1);
          void promptStarStationIfFull('login'); // v3.388: 출석 차례를 먼저 잡은 뒤 → 출석 다음에 뜬다
          await attendanceTurn.promise;
          if (useAuthStore.getState().user) useUiStore.setState({ attendanceOpen: true });
        } else {
          void promptStarStationIfFull('login');
        }
      } catch (err: any) {
        console.error('[GlobalModals] 자동 출석 상태 확인 실패', { status: err?.response?.status });
        void promptStarStationIfFull('login');
      }
    })();
  }, [user, fetchBalance]);
  // v3.456 [ReleaseNudge]: 들어왔을 때(로그인·앱 복귀) 발매하지 않은 곡이 있으면 하루 1번 안내
  useEffect(() => {
    if (!user) return undefined;
    const t = setTimeout(() => { void promptReleaseNudge('login'); }, 4000);
    const sub = AppState.addEventListener('change', (st) => {
      if (st === 'active') void promptReleaseNudge('foreground');
    });
    return () => { clearTimeout(t); sub.remove(); };
  }, [user]);
  // v3.436 [PushNudge]: 들어왔을 때 알림이 꺼져 있으면 안내
  useEffect(() => {
    if (!user) return undefined;
    const t = setTimeout(() => { void promptPushNudge(); }, 6000);
    return () => clearTimeout(t);
  }, [user]);
  // v3.444 [Carol]: 이벤트 상태를 새로 받을 때마다 확인(배너·앱 복귀) → 돌릴 룰렛이 있으면 1번 안내
  useEffect(() => {
    if (!user) return undefined;
    const uid = String(user.id);
    void promptCarolReady();
    const off = useCarolStore.subscribe((st, prev) => { if (st.status !== prev.status) void promptCarolReady(); });
    const sub = AppState.addEventListener('change', (st) => {
      if (st === 'active') void useCarolStore.getState().load(uid);
    });
    return () => { off(); sub.remove(); };
  }, [user]);
  // v3.388 [StarStation]: 앱으로 돌아왔을 때도 다 찼으면 1번(같은 주기는 다시 안 띄움)
  useEffect(() => {
    if (!user) return undefined;
    const sub = AppState.addEventListener('change', (st) => {
      if (st === 'active') void promptStarStationIfFull('foreground');
    });
    return () => sub.remove();
  }, [user]);
  return (
    <>
      <AttendanceModal />
      <AppShareModal />
      <StarGuideModal />
    </>
  );
}

// v3.235 B5 [TrackLink] 웹 `?track=` 캡처 — 모듈 로드 시 1회(React Navigation 이 주소를 바꾸기 전).
// `?ref=` 추천코드 캡처(AuthPanel 모듈 로드)와 독립 — 서로의 파라미터를 건드리지 않는다.
startWebInstallPopup(); // v3.475 [WebInstall] 휴대폰 웹 직접 접속 → 앱 설치 팝업(주소 파라미터가 지워지기 전에 판정)
captureWebTrackLink();
// v3.305 [ClubLink] 웹 `?club=&i=&album=` 캡처 — 트랙 링크와 같은 시점(주소 변경 전). 초대 코드는 7일 보관.
captureWebClubLink();
captureWebIdentityReturn(); // v3.349 웹 본인확인 같은 탭 복귀(?identity=done&rid=&status=) 1회 캡처
captureWebDmLink(); // v3.376 [DmLink] `?open=dm` 1회 캡처
captureWebCarolLink(); // v3.444 `?carol=<신청id>` 1회 캡처(휴대폰 웹 푸시)
holdModalsUntilPastSplash(); // v3.434 시작 화면 위에 팝업이 뜨지 않게 — 첫 렌더 전에 붙잡아 둔다

// v3.235 B5: 링크 재생 소비 게이트 — 부팅 세션 정착(저장 토큰 복원 또는 웹 OAuth 콜백 로그인) 후에 소비한다.
//  로그인 복원(restoreQueueFor)이 재생목록을 계정 보관함으로 교체하므로 그 뒤에 붙여야 링크 곡이 남고,
//  OAuth 콜백과 동시 진입이면 로그인 처리(토큰 저장·세션 복원)를 먼저 끝낸 뒤 재생한다(오케스트레이터 결정 ②).
//  정착 신호가 오지 않는 이상 상황(네트워크 정지 등) 대비 상한 대기 후에는 그대로 소비.
const TRACK_LINK_AUTH_WAIT_MAX_MS = 10000;
const appBootAt = Date.now();
let bootAuthSettled = false;
function markBootAuthSettled(reason: string) {
  if (bootAuthSettled) return;
  bootAuthSettled = true;
  notifyBootAuthSettled(); // v3.276: WelcomeGuide 등 "비로그인 전용 첫 실행 UI" 대기 해제
  if (peekPendingTrackLink()) console.info('[TrackLink] auth-settled', { reason });
  tryConsumeTrackLink();
  tryConsumeClubLink();
  tryConsumeDmLink();
}

// v3.376 [DmLink] 메시지함 링크 착지 — 부팅 세션 정착 뒤 1회. 로그인돼 있으면 메시지함,
//  아니면 로그인 창을 띄우고 로그인되는 순간 메시지함으로(구독 1회).
let dmLinkAuthUnsub: (() => void) | null = null;
function tryConsumeDmLink() {
  if (!peekPendingDmLink()) return;
  try {
    if (!navigationRef.isReady()) return;
    const routeName = navigationRef.getCurrentRoute()?.name;
    if (!routeName || routeName === 'Splash') return;
    if (!bootAuthSettled && Date.now() - appBootAt < TRACK_LINK_AUTH_WAIT_MAX_MS) return;
  } catch {
    return;
  }
  if (useAuthStore.getState().user) {
    takePendingDmLink();
    console.info('[DmLink] 착지 — 메시지함');
    (navigationRef.navigate as any)('DmInbox');
    return;
  }
  console.info('[DmLink] 비로그인 — 로그인 창 후 메시지함');
  openLoginModal({ reason: 'dm_link' });
  if (!dmLinkAuthUnsub) {
    dmLinkAuthUnsub = useAuthStore.subscribe((st: any) => {
      if (!st.user || !peekPendingDmLink()) return;
      takePendingDmLink();
      dmLinkAuthUnsub?.();
      dmLinkAuthUnsub = null;
      setTimeout(() => { try { (navigationRef.navigate as any)('DmInbox'); } catch (err: any) { console.error('[DmLink] 이동 실패', { message: err?.message }); } }, 600);
    });
  }
}

// v3.305 [ClubLink] 크루 링크 착지 — Splash 뒤·부팅 세션 정착 뒤 1회. 앨범 링크면 앨범 화면, 아니면 크루 화면(플리·앨범 탭).
//  로그인 착지(OAuth = 차트 리셋) 이후에 이동하도록 정착 신호 뒤에 소비한다.
function tryConsumeClubLink() {
  if (!peekPendingClubLink()) return;
  try {
    if (!navigationRef.isReady()) return;
    const routeName = navigationRef.getCurrentRoute()?.name;
    if (!routeName || routeName === 'Splash') return;
    if (!bootAuthSettled && Date.now() - appBootAt < TRACK_LINK_AUTH_WAIT_MAX_MS) return;
  } catch {
    return;
  }
  const link = takePendingClubLink();
  if (!link) return;
  console.info('[ClubLink] 착지', { club: link.clubId.slice(0, 8), album: link.albumId?.slice(0, 8) ?? null, code: !!link.code });
  const nav = navigationRef.navigate as any;
  if (link.albumId) {
    nav('MainTabs', { screen: 'ClubAlbum', params: { clubId: link.clubId, albumId: link.albumId, refreshAt: Date.now() } });
  } else if (link.playlistId) {
    // v3.343 크루 플레이리스트 공유 링크 — 크루 화면에서 그 플레이리스트를 바로 연다(비회원은 1분 미리 듣기)
    nav('MainTabs', { screen: 'ClubHome', params: { clubId: link.clubId, ...(link.code ? { inviteCode: link.code } : {}), initialTab: 'playlists', initialPlaylistId: link.playlistId, refreshAt: Date.now() } });
  } else {
    nav('MainTabs', { screen: 'ClubHome', params: { clubId: link.clubId, ...(link.code ? { inviteCode: link.code } : {}), initialTab: 'playlists', refreshAt: Date.now() } });
  }
}
function tryConsumeTrackLink() {
  if (!peekPendingTrackLink()) return;
  consumePendingTrackLink({
    isReady: () => navigationRef.isReady(),
    currentRoute: () => navigationRef.getCurrentRoute()?.name,
    navigate: (name, params) => (navigationRef.navigate as any)(name, params),
    blockedReason: () => {
      if (!usePlayerStore.persist.hasHydrated()) return 'hydration';
      if (!bootAuthSettled && Date.now() - appBootAt < TRACK_LINK_AUTH_WAIT_MAX_MS) return 'auth';
      return null;
    },
  }).catch((err: any) => console.error('[TrackLink] 소비 실패', { message: err?.message }));
}

// v3.235 B5: 네이티브 트랙 딥링크(`aidol://track/{id}`) — 콜드 스타트 + 실행 중. OAuth 딥링크는 파서가 제외(기존 핸들러 몫).
function useTrackLinkCapture() {
  useEffect(() => {
    // 정착 신호 유실 대비 — 상한 대기 뒤 1회 재시도(웹·네이티브 공통)
    const t = setTimeout(() => { tryConsumeTrackLink(); tryConsumeClubLink(); tryConsumeDmLink(); }, TRACK_LINK_AUTH_WAIT_MAX_MS + 100);
    if (Platform.OS === 'web') return () => clearTimeout(t); // 웹은 모듈 로드 시 캡처
    const onUrl = (url: string | null) => {
      void captureNativeReferral(url); // v3.391 [AppLinks] 초대 링크(/invite/{code}·?ref=) 추천코드 보관 — 다른 링크와 함께 올 수 있음
      if (captureNativeTrackLink(url)) tryConsumeTrackLink();
      else if (captureNativeClubLink(url)) tryConsumeClubLink(); // v3.305 [ClubLink]
      else if (captureNativeDmLink(url)) tryConsumeDmLink(); // v3.391 [AppLinks] ?open=dm
    };
    void captureInstallReferrerOnce(); // v3.391 [AppLinks] 설치 전 초대 링크 → Play 설치 리퍼러로 추천코드
    Linking.getInitialURL().then(onUrl).catch((err: any) =>
      console.error('[TrackLink] 초기 딥링크 조회 실패', { message: err?.message }));
    const sub = Linking.addEventListener('url', ({ url }) => onUrl(url));
    return () => { sub.remove(); clearTimeout(t); };
  }, []);
}

// [App] 소셜 로그인 콜백 수신 (v3.194: 웹 전용 → 네이티브 포함으로 확장)
//   웹: 백엔드가 `{frontend_url}/oauth/callback#token=JWT`로 리다이렉트하면 해시에서 토큰을
//       꺼내 세션을 연다(해시라 서버로그/Referer에 남지 않음).
//   네이티브: `aidol://oauth/callback#token=JWT` 딥링크(콜드 스타트 + 실행 중) 수신 시 세션을 연다.
//       버튼 측 openAuthSessionAsync(SocialLoginButtons)와 중복 수신될 수 있어 같은 토큰은 1회만 처리.
// v3.216 ①: 웹 해시 토큰 감지 시 restoreSession 경쟁 방어 — 저장돼 있던 구토큰 복원(loginWithToken)이
//   새 콜백 토큰 세션을 되돌리는 롤백 차단. 감지되면 App 부팅 restoreSession을 스킵하고,
//   콜백 토큰 처리가 실패했을 때만 후행 복원한다. (효과 실행 순서: useOAuthCallback이 App 훅 선두라
//   이 플래그는 restoreSession 효과보다 먼저 확정된다.)
let webOAuthTokenPending = false;
function useOAuthCallback() {
  const handledTokenRef = useRef<string | null>(null);
  useEffect(() => {
    if (Platform.OS === 'web') {
      try {
        const hash = (globalThis as any)?.location?.hash || '';
        const m = hash.match(/[#&]token=([^&]+)/);
        // v3.233: 보호자 동의 철회 계정 — 서버가 `…/oauth/callback#error=account_suspended` 로 복귀 → 이용 중지 안내
        if (!m && isAccountSuspendedCallback(hash)) {
          console.info('[KidsGuard] social login blocked — account suspended (web)');
          try { (globalThis as any).history?.replaceState?.(null, '', (globalThis as any).location.pathname); } catch {}
          notifyAccountSuspended();
          return;
        }
        // v3.352 통합된 계정의 연결 대상을 못 찾음(드묾) — 웹 콜백 안내
        if (!m && /[#&]error=account_merge_error/.test(hash)) {
          try { (globalThis as any).history?.replaceState?.(null, '', (globalThis as any).location.pathname); } catch {}
          setTimeout(() => showAlert('알림', '합쳐진 계정을 찾지 못했어요. 고객센터(maidol_official@lotusai.co.kr)로 문의해 주세요.'), 800);
          return;
        }
        if (!m) return;
        webOAuthTokenPending = true;
        const token = decodeURIComponent(m[1]);
        // URL에서 토큰 즉시 제거(히스토리 노출 방지)
        try { (globalThis as any).history?.replaceState?.(null, '', (globalThis as any).location.pathname); } catch {}
        if (__DEV__) console.info('[SocialLogin] OAuth 콜백 토큰 수신(웹) — 세션 열기');
        useAuthStore.getState().loginWithToken(token).then((ok) => {
          if (!ok) {
            // 콜백 토큰이 무효(만료 등)일 때만 저장 토큰 복원으로 후퇴
            console.error('[SocialLogin] OAuth 콜백 토큰 세션 실패 — 저장 세션 복원 시도');
            // v3.235 B5: 후행 복원까지 끝나야 링크 재생 소비(정착)
            restoreSession().finally(() => markBootAuthSettled('oauth-fallback'));
            return;
          }
          // v3.216b F1: 로그인 성공 = 항상 차트 탭 착지 (Splash 중이면 내부 no-op — 자동 착지)
          resetToChartTab();
          // v3.235 B5: 로그인 완료 → 링크 재생(차트 착지 위에 Player)
          markBootAuthSettled('oauth');
        });
      } catch (err: any) {
        console.error('[SocialLogin] OAuth 콜백 처리 실패(웹)', { message: err?.message });
      }
      return;
    }
    // 네이티브 — 딥링크 콜백. 토큰 값은 로그에 남기지 않는다(수신 여부만).
    const handleUrl = (url: string | null) => {
      try {
        if (!url || !url.includes('oauth/callback')) return;
        const m = url.match(/[#&?]token=([^&]+)/);
        if (__DEV__) console.info('[SocialLogin] OAuth 딥링크 콜백 수신', { hasToken: !!m });
        // v3.233: `aidol://oauth/callback#error=account_suspended` — 이용 중지 안내(버튼 측 수신과 중복 억제 공유)
        if (!m && isAccountSuspendedCallback(url)) {
          console.info('[KidsGuard] social login blocked — account suspended (deeplink)');
          notifyAccountSuspended();
          return;
        }
        if (!m) return;
        const token = decodeURIComponent(m[1]);
        if (handledTokenRef.current === token) return; // openAuthSessionAsync 경로와 중복 방지
        handledTokenRef.current = token;
        // v3.216b F1: 로그인 성공 = 항상 차트 탭 착지 (콜드 스타트 Splash 중이면 내부 no-op)
        useAuthStore.getState().loginWithToken(token).then((ok) => {
          if (ok) resetToChartTab();
        });
      } catch (err: any) {
        console.error('[SocialLogin] OAuth 딥링크 처리 실패', { message: err?.message });
      }
    };
    Linking.getInitialURL().then(handleUrl).catch((err: any) =>
      console.error('[SocialLogin] 초기 딥링크 조회 실패', { message: err?.message }));
    const sub = Linking.addEventListener('url', ({ url }) => handleUrl(url));
    return () => sub.remove();
  }, []);
}

// v3.57: 이 라우트들 위에서는 미니플레이어 UI를 숨긴다(모달과 겹쳐 어색). 사운드는
// playerStore 전역 소유라 UI를 숨겨도 재생은 계속된다.
// v3.211: AudioSpike — 진입 시 기존 재생을 정지하므로 미니는 어차피 소멸하지만,
// 화면 체류 중 다른 경로로 재생이 시작돼 겹치는 엣지 방어(스파이크 기간 한정)
// v3.220 ②: 알림·메시지(목록·채팅방)도 설정처럼 미니플레이어 렌더만 숨김(재생은 유지)
// v3.237: 공유 문구 화면(ShareCompose)도 숨김 — 하단 [공유하기] 버튼과 겹침 방지, 닫으면 복귀
// v3.252: ClubChat(크루 채팅) — 입력바와 겹침 방지, DmChat 관행 동일
const HIDE_MINIPLAYER_ROUTES = ['Settings', 'AudioSpike', 'Notifications', 'DmInbox', 'DmChat', 'ClubChat', 'ShareCompose', 'FeedCompose']; // v3.446: 낙서 쓰기 아래 사진 줄을 가리지 않게

// v3.95(A-21): 딥링크 — aidol://feed/{id} · {웹/공유 URL}/feed/{id} → FeedDetail 착지.
// FeedCard 공유 URL(`${BACKEND_BASE_URL}/feed/{id}`)과 경로 형식 일치.
// Linking.createURL('/')는 개발(Expo Go: exp://.../--/)과 빌드(aidol://)를 모두 커버.
const linking: LinkingOptions<RootStackParamList> = {
  prefixes: [Linking.createURL('/'), 'aidol://', BACKEND_BASE_URL],
  config: {
    // 콜드 스타트 딥링크에서도 뒤로가기(goBack)가 홈으로 떨어지도록 MainTabs를 밑에 깐다
    initialRouteName: 'MainTabs',
    screens: {
      FeedDetail: 'feed/:feedId',
    },
  },
};

// v3.223 ②: restoreSession은 playerStore 하이드레이션 완료 후 실행 — restoreQueueFor가
// savedQueues 하이드레이션 전(={})에 돌면 보관 목록을 못 찾고 else 분기로 빠져 보관함을
// 오염시킬 수 있다(A3 경합 방어). hasHydrated=true면 현행과 동일한 즉시 실행 경로,
// 미완이면 onFinishHydration 1회 대기 + 2s 타임아웃 폴백(부팅 로그인 지연 상한).
function restoreSessionAfterHydration() {
  // v3.235 B5: 복원 종료(성공·실패·토큰 없음) = 부팅 세션 정착 → 대기 중인 링크 재생 소비
  const restoreAndSettle = () => {
    restoreSession().finally(() => markBootAuthSettled('restore'));
  };
  if (usePlayerStore.persist.hasHydrated()) {
    restoreAndSettle();
    return;
  }
  if (__DEV__) console.info('[playerStore] hydration-wait — restoreSession 하이드레이션 대기');
  let done = false;
  let unsub: (() => void) | undefined;
  const run = () => {
    if (done) return;
    done = true;
    unsub?.();
    restoreAndSettle();
  };
  unsub = usePlayerStore.persist.onFinishHydration(() => run());
  setTimeout(run, 2000); // 폴백: 하이드레이션 이벤트 유실 시 기존 즉시 실행 경로 유지
}

export default function App() {
  useOAuthCallback();
  useTrackLinkCapture(); // v3.235 B5
  // v3.60: 픽셀 피드 콘셉트 철회로 폰트 로드 제거(에셋 assets/fonts/neodgm.ttf 는 재사용 대비 보존)
  // 세션 영속화(B1) — 저장된 토큰으로 자동 로그인(앱 재시작 시 로그아웃되던 문제 해소)
  // v3.207 ⑪: 튜토리얼 first-run 게이트를 restoreSession보다 먼저 — 완전 신규 설치(스토리지 empty)
  // 판별이 다른 부팅 쓰기(persist 등)에 오염되기 전에 마커를 확정한다(멱등 — 오버레이도 재호출).
  // v3.216 ①: 웹 OAuth 콜백 토큰이 감지된 부팅은 restoreSession 스킵(useOAuthCallback이 실패 시에만 후행 복원)
  // v3.223 ②: restoreSession은 playerStore 하이드레이션 완료 후(빈 보관함 오염 방어 — 위 헬퍼)
  useEffect(() => { initTutorialGate(); if (!webOAuthTokenPending) restoreSessionAfterHydration(); }, []);
  // v3.216b F9: 로그인 계정 확정 시 서버 튜토리얼 seen 동기화(계정 기준 1회 노출),
  // 로그아웃 시 캐시 폐기 — 이메일·소셜·토큰 복원 전 경로가 user 전환으로 수렴한다.
  const authUserId = useAuthStore((s) => s.user?.id);
  useEffect(() => {
    if (authUserId) syncTutorialSeenFromServer();
    else clearServerTutorialSeen();
  }, [authUserId]);
  // [FCM] 앱 푸시 — 로그인 계정 확정 시 권한이 있으면 토큰 (재)등록만. web·구버전 앱은 no-op
  // v3.383: 처음 '알림 받기' 안내는 로그인 직후가 아니라 첫 생성 시작 때(genJobs registerGenJob → maybeAskNativePush)
  useEffect(() => {
    setNativePushAsker(() => new Promise<boolean>((resolve) => {
      if (!useAuthStore.getState().user) { resolve(false); return; }
      showAlert('완성되면 알려드릴까요?', '만드는 데 몇 분 걸려요. 앱을 닫아 두어도 완성 소식과 댓글·좋아요·팔로우 소식을 알림으로 보내드려요.', [
        { text: '나중에', style: 'cancel', onPress: () => resolve(false) },
        { text: '알림 받기', onPress: () => resolve(true) },
      ]);
    }));
    return () => setNativePushAsker(null);
  }, []);
  useEffect(() => {
    if (!authUserId) return;
    const t = setTimeout(() => { void syncNativePushOnLogin(); }, 2500);
    return () => clearTimeout(t);
  }, [authUserId]);
  // [FCM] 알림 채널·포그라운드 표시 1회 + 알림 탭 → 해당 화면(스플래시가 끝난 뒤 이동)
  useEffect(() => {
    void initNativePush();
    let timer: ReturnType<typeof setInterval> | null = null;
    const openTarget = (tag: string) => {
      const target = pushTargetFor(tag); // v3.436
      if (!target) return;
      if (timer) clearInterval(timer);
      let tries = 0;
      timer = setInterval(() => {
        tries += 1;
        const route = navigationRef.isReady() ? navigationRef.getCurrentRoute()?.name : undefined;
        if (route && route !== 'Splash') {
          if (timer) clearInterval(timer);
          timer = null;
          if (target.name === 'DmInbox') { requestDmInbox(); tryConsumeDmLink(); return; } // v3.448 로그인 확인 뒤 메시지함
          if (route !== target.name || target.name !== 'Notifications') (navigationRef.navigate as any)(target.name, target.params);
        } else if (tries > 40) {
          if (timer) clearInterval(timer);
          timer = null;
        }
      }, 250);
    };
    const off = onNativePushOpened(openTarget);
    // v3.444 웹: 푸시가 새 창을 열었을 때(?carol=) 룰렛 바로 열기
    // v3.448 웹: 열린 창에서 누른 푸시는 종류와 관계없이 앱과 같은 화면으로(sw.js 신호, 새로고침 없음)
    const offWeb = onWebPushOpened(openTarget);
    const carolId = takeWebCarolLink();
    if (carolId) openTarget(`maidol-carol-${carolId}`);
    return () => { off(); offWeb(); if (timer) clearInterval(timer); };
  }, []);
  // v3.208: AdMob MobileAds 초기화 + 테스트 기기 등록 1회 — Expo Go/web 은 내부에서 안전 no-op
  useEffect(() => { initRewardedAds(); }, []);
  // v3.227 A-보완: 생성 job 추적기 1회 기동(멱등)
  useEffect(() => { startGenerationTracker(); }, []);
  // v3.233: 보호자 설정 즉시 반영 — 어린이 계정만 포그라운드 복귀 시 /auth/me 조용히 갱신(30초 간격, 성인 호출 0)
  useEffect(() => startKidsForegroundRefresh(), []);
  // v3.197(T4): AppState 'active' 복귀 리컨사일 등록/해제 쌍(모듈 내부 1회 가드 + cleanup 해제)
  useEffect(() => {
    initPlaybackReconciler();
    const stopCrewPreview = initCrewPreviewWatcher(); // v3.343 크루 비회원 1분 미리 듣기
    return () => { teardownPlaybackReconciler(); stopCrewPreview(); };
  }, []);
  // v3.57: 현재 라우트 추적 — 설정(모달) 위에서 미니플레이어 숨김용
  const [currentRoute, setCurrentRoute] = useState<string | undefined>(undefined);
  const syncRoute = () => {
    const name = navigationRef.getCurrentRoute()?.name;
    setCurrentRoute(name);
    trackScreen(name);
    // v3.285: 최근 화면 동선 — 오류 신고(POST /api/issues) page_url·recent_pages 근거(라우트명만)
    recordRoute(name);
    // v3.235 B5: Splash 이탈 첫 시점(컨테이너 ready + 라우트 ≠ Splash)에 대기 중인 링크 재생 소비
    tryConsumeTrackLink();
    tryConsumeClubLink(); // v3.305 [ClubLink]
    if (!dmLinkAuthUnsub) tryConsumeDmLink(); // v3.448 시작 화면이 끝나는 즉시(전에는 10초 뒤) — 로그인 창은 화면을 옮길 때마다 다시 띄우지 않음
  };
  return (
    <SafeAreaProvider>
      {/* v3.207(⑤): KeyboardProvider — edge-to-edge는 라이브러리가 자동 감지(react-native-is-edge-to-edge) */}
      <KeyboardProvider>
      <StatusBar style="light" />
      <NavigationContainer ref={navigationRef} linking={linking} onReady={syncRoute} onStateChange={syncRoute}>
        <View style={{ flex: 1 }}>
          <RootStack.Navigator
            initialRouteName="Splash"
            screenOptions={{
              headerShown: false,
              contentStyle: { backgroundColor: colors.bg.deepest },
              animation: 'fade',
            }}
          >
            <RootStack.Screen name="Splash" component={SplashScreen} />
            <RootStack.Screen name="MainTabs" component={MainTabs} />
            <RootStack.Screen name="DmInbox" component={DmInboxScreen} options={({ navigation }) => stackHeader(navigation, '메시지')} />
            <RootStack.Screen name="Notifications" component={NotificationsScreen} options={({ navigation }) => stackHeader(navigation, '알림')} />
            <RootStack.Screen name="MyReports" component={MyReportsScreen} />
            <RootStack.Screen name="CreationReport" component={CreationReportScreen} />
            <RootStack.Screen name="BlockedUsers" component={BlockedUsersScreen} options={({ navigation }) => stackHeader(navigation, '차단한 사용자')} />
            <RootStack.Screen name="StarHistory" component={StarHistoryScreen} options={({ navigation }) => stackHeader(navigation, '스타 내역')} />
            <RootStack.Screen name="StarCharge" component={StarChargeScreen} options={({ navigation }) => stackHeader(navigation, '★ 충전')} />
            <RootStack.Screen name="DmChat" component={DmChatScreen} />
            {/* v3.252: 크루 채팅 — DmChat 관행(자체 헤더·키보드 처리, 탭바 없음 풀스크린) */}
            <RootStack.Screen name="ClubChat" component={ClubChatScreen} />
            <RootStack.Screen
              name="Player"
              component={PlayerScreenD}
              options={{ presentation: IOS_SCREEN_PRESENTATION, animation: 'slide_from_bottom' }}
            />
            <RootStack.Screen
              name="Settings"
              component={SettingsScreenD}
              options={{ presentation: IOS_SCREEN_PRESENTATION, animation: 'slide_from_bottom' }}
            />
            <RootStack.Screen name="UserChannel" component={UserChannelScreen} options={{ headerShown: true, headerTitle: '채널', headerStyle: { backgroundColor: colors.bg.deepest }, headerTintColor: colors.text.primary, headerShadowVisible: false }} />
            {/* v3.73: 피드작성도 다른 페이지처럼 상단바에 타이틀 — X(취소)는 좌측, 등록은 화면에서 headerRight로 주입 */}
            <RootStack.Screen name="FeedCompose" component={FeedComposeScreenD} options={({ navigation, route }) => ({
              presentation: IOS_SCREEN_PRESENTATION, animation: 'slide_from_bottom',
              headerShown: true,
              // v3.115: 커뮤니티(공지) 모드면 타이틀도 구분 · v3.245: 클럽 글쓰기 타이틀
              headerTitle: () => (
                <AppText variant="subtitle">
                  {route.params?.kind === 'community' ? '공지 작성'
                    : route.params?.kind === 'club' ? '크루 글쓰기' // v3.252 리네이밍
                    : '낙서하기'}
                </AppText>
              ),
              headerStyle: { backgroundColor: colors.bg.deepest },
              headerTintColor: colors.text.primary,
              headerShadowVisible: false,
              headerLeft: () => (
                <TouchableOpacity onPress={() => navigation.goBack()} style={{ marginLeft: 12 }} accessibilityLabel="작성 취소">
                  <Feather name="x" size={22} color={colors.text.primary} />
                </TouchableOpacity>
              ),
            })} />
            {/* v3.95(A-21): 피드 단건 착지 — 공유/딥링크(aidol://feed/{id}) 목적지 */}
            <RootStack.Screen name="FeedDetail" component={GatedFeedDetailScreen} options={({ navigation }) => stackHeader(navigation, '낙서')} />
            <RootStack.Screen name="ArtistDetail" component={ArtistDetailScreen} />
            {/* v3.96(A-2)→v3.220 ①: 앨범 상세/관리는 MainTabs 숨김 탭으로 이동(하단 탭바 유지) — MainTabs 정의 참조 */}
            {/* v3.120: 앨범 AI 커버 — 이미지 디렉터 대화(작업실 CoverGeneration과 동일 화면·헤더 없음, 앨범 모드).
                Props가 StudioStack 기준(NativeStackScreenProps<any,'CoverGeneration'>)이라 캐스팅 필요 */}
            <RootStack.Screen name="AlbumCoverGeneration" component={CoverGenerationScreen as any} />
            {/* v3.100(A-10): 직접 음원 파일 업로드 — 마이뮤직 작곡 탭에서 진입 */}
            <RootStack.Screen name="TrackUpload" component={TrackUploadScreen} options={({ navigation }) => stackHeader(navigation, '음원 파일 올리기')} />
            <RootStack.Screen name="CoverLibrary" component={CoverLibraryScreen} options={({ navigation }) => stackHeader(navigation, '커버 보관함')} />
            <RootStack.Screen name="AgencyProfile" component={AgencyProfileScreen} />
            <RootStack.Screen name="DirectorLineup" component={DirectorLineupScreen} />
            {/* v3.211: expo-audio 스파이크 검증 화면(기간 한정 — 이관 후 제거 예정) */}
            <RootStack.Screen name="AudioSpike" component={AudioSpikeScreen} options={({ navigation }) => stackHeader(navigation, '재생 엔진 테스트')} />
            {/* v3.237 A조: 곡 공유 문구 화면 — 모달 + 네이티브 헤더 '공유하기'(stackHeader 규격, 뒤로 = goBack·수정 시 확인) */}
            <RootStack.Screen
              name="ShareCompose"
              component={ShareComposeScreenD}
              options={({ navigation }) => ({
                presentation: IOS_SCREEN_PRESENTATION,
                animation: 'slide_from_bottom',
                ...stackHeader(navigation, '공유하기'),
              })}
            />
          </RootStack.Navigator>
          {/* 미니 플레이어 - 탭 바 위에 absolute 배치. 설정 등 모달 라우트에선 숨김(재생은 유지) */}
          {!HIDE_MINIPLAYER_ROUTES.includes(currentRoute ?? '') ? <MiniPlayerWrapper /> : null}
          {/* 레벨업 토스트 - 전역 표시 (모든 화면 위에 떠오름) */}
          <LevelUpModal />
          {/* 출석체크·초대 모달 + 최초 로그인 자동 출석 팝업 */}
          <GlobalModals />
          {/* v3.85: 전역 앱 내 다이얼로그 (showAlert → dialogStore) — 시스템 팝업 대체 */}
          {/* v3.276: 로그인 모달은 다이얼로그(오류 팝업)보다 아래에 — AuthPanel 의 showAlert 가 위로 뜨도록 순서 유지 */}
          <WelcomeGuide />
          <UpdateGate />
          <SignupCompleteGate />
          <AccountMergeHost />
          <IdentityNudgeHost />
          <TrackingPromptHost />
          <PolicyReconsentGate />
          <PolicyConsentHost />
          <VoiceConsentHost />
          <PhotoConsentHost />
          <LoginModalHost />
          <StarIapResumer />
          <AppDialogHost />
          {/* v3.232 K4: 어린이 계정 온라인 안전 안내 1회 트리거(렌더 없음) */}
          <KidsSafetyNotice />
          {/* v3.217 ①(b): 인앱 브라우저(카카오톡 등) 감지 → 외부 브라우저 탈출 유도 — 웹 전용 */}
          {Platform.OS === 'web' ? <InAppEscapeBanner /> : null}
        </View>
      </NavigationContainer>
      </KeyboardProvider>
    </SafeAreaProvider>
  );
}

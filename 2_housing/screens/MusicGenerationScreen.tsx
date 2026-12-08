import { useState, useRef, useEffect, useCallback } from 'react';
import { useFocusEffect } from '@react-navigation/native';
import {
  StyleSheet,
  View,
  Text,
  Image,
  TouchableOpacity,
  TextInput,
  ScrollView,
  Platform,
  ActivityIndicator,
  useWindowDimensions,
} from 'react-native';
import { showAlert } from '../utils/appAlert';
import { AppText } from '../components/ui';
// v3.204(④): 답변 편집 UX 통일 — 선택지형 스텝은 확인 팝업 없이 즉시 편집 모달(작사 디렉터 기준)
import AnswerEditModal from '../components/AnswerEditModal';
// v3.281 [SectionLyrics]: 가사 확인/수정 단계 — 곡 구성별 아코디언 편집기
import LyricsFullEditor from '../components/lyrics/LyricsFullEditor'; // v3.464 [LyricsFullEdit]
import { NativeStackScreenProps } from '@react-navigation/native-stack';
import Slider from '@react-native-community/slider';
import { Switch } from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';
import { useMusicStore, type ComposeDraft, type ComposeDraftAnswers, type ReferenceLink } from '../stores/musicStore';
// v3.276 [RefLink]: 유튜브 링크 참조(메타데이터 전용 — 음원 추출 없음)
import { lookupReferenceLink } from '../services/musicService';
// v3.248 B2(A-6): 미니플레이어 실노출 시 하단 +70 패딩(작곡 사용례 — 숨김 대신 패딩 채택)
import { useMiniPlayerVisible, MINI_PLAYER_HEIGHT } from '../stores/playerStore';
import { creationPreview, useCreationPreviewStore } from '../services/creationPreview';
import { keyMood } from '../utils/creationPreviewLogic';
import { patchLyricsAsset, isLyricsAssetId } from '../services/lyricsService';
import { useVoiceStore, artistVoiceLabel } from '../stores/voiceStore';
import { useLyricsStore } from '../stores/lyricsStore';
import { GENRE_OPTIONS, MOOD_OPTIONS } from '../utils/lyricsPrompt';
import { listArtists, getArtist, artistSheetUrl, parseVoicePreset, artistHasVoice, type ServerArtist } from '../services/characterService';
import * as DocumentPicker from 'expo-document-picker';
import { Audio } from 'expo-av';
// v3.392 [NativePlayer]: 녹음 전 전역 재생 멈춤, 녹음 뒤 재생 오디오 모드 복원
import { pauseGlobalPlaybackFor } from '../services/playback';
import { restorePlaybackAudioModeAfterRecording } from '../services/audioMode';
import { colors } from '../theme/colors';
import { getFatigueStatus, formatCooldown } from '../services/fatigueService';
import { showFatigueCooldownDialog } from '../utils/fatigueGate';
import { confirmStarSpend } from '../utils/starSpendConfirm';
import { getPointCostSync } from '../services/pointCosts';
import { useIsChild, isChildNow, KIDS_TEXT } from '../utils/kidsMode';
// v3.277 [GuestCompose]: 게스트 작곡 체험 — 어린이 계정과 같은 단순화(간편 목소리만) 재사용
import { useAuthStore } from '../stores/authStore';
import { isGuestNow, isGuestComposeUsed, guestComposeDenyText } from '../utils/guestTrial';
import { openLoginModal } from '../utils/loginModal';

/** v3.277: 제한 모드(어린이 계정 또는 비로그인 게스트) — 내 목소리 클론·참고 음원·유튜브 링크·아티스트 목소리 숨김 */
function isRestrictedNow(): boolean {
  return isChildNow() || isGuestNow();
}
// v3.200: 창작 기록 계층 — 작곡 플로우 진입 시 세션 확보 + 가사 편집 확정 시 버전 커밋(§7.4).
// 실패 무해(서버 미배포/비로그인 시 no-op) — 작곡 대화·생성을 절대 막지 않는다.
import { ensureCreationSession, commitLyricsVersion } from '../services/creationLogService';
import { FatigueStatus } from '../types';
// v3.228 W1: 작곡 중복 생성 가드(전역 추적기)
import { guardGeneration } from '../services/generationTracker';
// v3.229 [DirectorResume]: 작곡 draft 판정 공용(작업실 맵 바로 가기와 같은 규칙)
import { computeComposeLyricsKey, getResumableComposeDraft } from '../utils/directorResume';
import { VOICE_AGE_OPTIONS, voiceAgeFromLabel, voiceAgeLabel, parseArtistAge } from '../utils/vocalAge';
import { ensureVoiceAiConsent } from '../utils/voiceConsent';
import { useAiConsentGate } from '../utils/policyConsent';
import KeyboardAvoid from '../components/KeyboardAvoid'; // v3.391 [KeyboardCtl] 갤럭시 키보드 가림 — keyboard-controller 통일

const COMPOSER_PORTRAIT = require('../assets/portraits/composer_director.png');

const GENRES = ['댄스', '발라드', '힙합', 'R&B', '트로트', '인디', '록', '포크', '인디팝', '시티팝', '재즈', 'EDM', '클래식', '가요', 'BGM', '팝', '일렉트로닉'];
const MOODS = ['밝고 경쾌한', '슬프고 우울한', '몽환적·신비로운', '에너지틱·강렬한', '로맨틱·달콤한', '그리운·따뜻한', '잔잔하고 편안한', '흥겹고 신나는'];
// v3.84: 간편 목소리(프리셋) 화면에서도 동일 세팅을 쓰도록 export (VoiceManageScreen)
export const VOCAL_STYLES = ['소프트', '파워풀', '위스퍼', '그루비', '클리어', '허스키'];
export const VOCAL_OPTIONS = ['남성', '여성'];
// v3.207(⑧): step 3 보컬 선택지에서 Instrumental(연주곡) 제거 — 연주곡 진입은
// ComposeLyricsPickScreen '가사 없이 만들기 (연주곡)' 카드로 일원화(INSTRUMENTAL_OPTION 상수 삭제).
// 되감기로 연주곡 → 성별 재선택 시 해제 방어 분기는 handleVocalSelect에 유지.

const KEY_OPTIONS = ['C major', 'D major', 'E major', 'F major', 'G major', 'A major', 'B major', 'C minor', 'D minor', 'E minor', 'F minor', 'G minor', 'A minor', 'B minor'];

// v3.204(④): 답변 편집 분류 —
// · 선택지형(즉시 AnswerEditModal, setStep 금지 — 하단 입력 영역 유지):
//   3(보컬)·100(서브 성별)·4(보컬 스타일)·101(서브 스타일)·220(목소리 방식)·
//   300(장르)·301(분위기)·310(곡 길이)·11(키)·302(장르/분위기 확인)
// · 복합형(확인 팝업 없이 performRewind 즉시 실행 + 수정 배너):
//   0(제목)·1(가사)·5(참고)·6(제외)·7/8/9/10(슬라이더)·200(아티스트)·210(클론)·12(페르소나)
const CHOICE_EDIT_STEPS = new Set([3, 100, 4, 101, 230, 220, 300, 301, 310, 11, 302]);
// v3.330 [VocalAge]: step 230 = 목소리 나이(아티스트 없이 간편 목소리로 만들 때 — 보컬 스타일 다음, 참고 곡 전)
const VOICE_AGE_QUESTION = '목소리 나이는 어느 정도로 할까요? 아이 목소리부터 어른 목소리까지 고를 수 있어요.';
// 자유 입력 허용 — 메인 플로우에 자유 입력이 있는 스텝만. enum 매핑 스텝(3·100·220·302·310·11) 비노출.
const EDIT_FREETEXT_STEPS = new Set([300, 301, 4, 101]);
// 310(곡 길이)·11(키) 모달 선택지 라벨 — 메인 플로우의 '자동' 스킵과 동치
const DURATION_AUTO_LABEL = '자동 (길이를 맡겨요)';
const KEY_AUTO_LABEL = '자동 키';

// v3.203: 연주곡 곡 길이 선택지(분) — Suno V6가 duration 파라미터를 직접 지원(10~360초),
// 상한 360초 = 6분이 근거. 선택값은 초로 환산해 musicStore.durationSec에 저장(자동=null).
const DURATION_OPTIONS = [1, 2, 3, 4, 5, 6];

const DIRECTOR_MESSAGES = [
  '곡 제목을 확인해볼게요! 수정이 필요하면 직접 편집해주세요.',
  '가사를 확인해볼게요! 수정이 필요하면 직접 편집할 수 있어요.',
  '', // dynamic: 장르/분위기/스타일 안내
  '보컬을 선택해주세요!',
  '보컬 스타일을 선택해주세요!',
  // v3.276 [RefLink]: 파일 업로드 + 유튜브 링크(곡 정보만 참고) 선택지 안내
  '참고하고 싶은 곡이 있다면 음원 파일을 올리거나 유튜브 링크를 붙여넣어 주세요. 없으면 건너뛰어도 괜찮아요.',
  '제외하고 싶은 스타일이 있으시면 얘기해주세요.',
  '설정한 스타일에서 자유도는 얼마나 드릴까요?',
  '대중적인 음악으로 갈까요, 실험적인 음악으로 갈까요?',
  '참고 음원의 세기는 얼마만큼 반영할까요?',
  '템포(BPM)를 정해둘까요? 기본은 자동이에요.',
  '곡의 분위기 키(조성)를 골라주세요. 건너뛰면 자동이에요.',
  '마지막으로, 곡에 입힐 내 목소리를 골라주세요! 만들어둔 목소리가 없다면 새로 만들거나 건너뛸 수 있어요.',
];

interface ChatMessage {
  type: 'director' | 'user';
  text: string;
  /** v3.148 — 이 사용자 답변이 응답한 step. 있으면 말풍선 탭 → 그 단계부터 다시 선택(작사 디렉터와 동일 UX) */
  step?: number;
  /** v3.202(E/F) — director 메시지가 어느 step의 사용자 답변에 대한 응답(에코/다음 질문)인지.
   *  비파괴 되감기에서 "직후 에코 버블" 식별은 이 메타 매치로만 한다(암묵 idx+1·문자열 검색 금지). */
  echoOfStep?: number;
}

// v3.241 [ArtistSelect] P0-3: 계정 대표(is_default) 아티스트 — step 200 미리선택 대상.
// 대표가 없으면 null(미리선택 없음 = 기존 동작 유지). 순수 함수 — Node 하니스 검증용 export.
export function pickDefaultArtist(list: ServerArtist[] | null | undefined): ServerArtist | null {
  if (!list || list.length === 0) return null;
  return list.find((a) => a.is_default && !!a.character_id) || null;
}

// v3.241 [VoiceExpired] P0-4: 아티스트 클론 목소리 차단 사유 — ready면 null(통과).
// 만료(expired)와 그 외 사용 불가(missing 등)를 구분해 다이얼로그 문구에 쓴다.
export function artistVoiceBlockReason(
  artist: Pick<ServerArtist, 'persona_voice_id' | 'persona_status'> | null | undefined
): 'expired' | 'unavailable' | null {
  if (!artist) return null;
  if (!!artist.persona_voice_id && artist.persona_status === 'ready') return null;
  return artist.persona_status === 'expired' ? 'expired' : 'unavailable';
}

// v3.276 [RefLink]: 유튜브 링크 참조 → reference_style 병합 규칙(순수 함수 — Node 하니스 검증용 export).
// 기존 값(refStyle) 뒤에 ". "로 이어붙인다. 링크 문장(style_text)이 비면 서버가 고른 고정 어휘
// (분위기·장르)로 짧은 문장을 만들고, BPM을 직접 정하지 않았을 때만 템포 힌트(느림/빠름)를 덧붙인다.
// 실명(곡명·채널명)은 절대 넣지 않는다 — Suno가 실존 아티스트·곡명을 거부(서버도 style_text에서 제거).
export function mergeReferenceStyle(
  base: string,
  link: Pick<ReferenceLink, 'styleText' | 'genre' | 'mood' | 'tempoHint'> | null | undefined,
  bpmSet: boolean
): string {
  const head = (base || '').trim();
  if (!link) return head;
  let linkText = (link.styleText || '').trim();
  if (!linkText) {
    const words = [link.mood, link.genre].filter((w): w is string => !!w && !!w.trim());
    if (words.length > 0) linkText = `${words.join(' ')} 느낌의 곡`;
  }
  if (!bpmSet && (link.tempoHint === '느림' || link.tempoHint === '빠름')) {
    const tempo = link.tempoHint === '느림' ? '느린 템포' : '빠른 템포';
    linkText = linkText ? `${linkText.replace(/[.\s]+$/, '')}, ${tempo}` : tempo;
  }
  if (!linkText) return head;
  if (!head) return linkText;
  return `${head.replace(/[.\s]+$/, '')}. ${linkText}`;
}

type Props = NativeStackScreenProps<any, 'MusicGeneration'>;

// v3.219 [ComposeDraft]: 가사 신원 키(computeComposeLyricsKey)·draft 이어가기 판정은 v3.229에서
// utils/directorResume로 이동 — 작업실 맵 바로 가기와 같은 규칙을 쓴다(동작 불변).

export default function MusicGenerationScreen({ navigation }: Props) {
  // v3.341 [PolicyConsentGate]: 디렉터(AI) 작업 — 개정 처리방침 미동의면 동의 팝업, 거절 시 작업실로
  useAiConsentGate('MusicGeneration');
  const insets = useSafeAreaInsets();
  const miniVisible = useMiniPlayerVisible(); // v3.248 B2: 미니 떠 있으면 하단 영역 +70 들어올림
  // v3.248 B2(A-6): 미니플레이어 실노출 시 하단 입력영역을 미니 높이만큼 들어올림(가림 방지)
  const inputAreaStyle = [styles.inputArea, miniVisible && { marginBottom: MINI_PLAYER_HEIGHT }];
  // v3.281 [SectionLyrics]: 하단 입력 영역의 구성별 편집기 카드 목록 최대 높이(키보드가 올라와도 진행바·확인 버튼이 남게)
  const { height: windowHeight } = useWindowDimensions();
  const sectionLyricsMaxHeight = Math.round(Math.min(300, Math.max(170, windowHeight * 0.32)));
  const musicStore = useMusicStore();
  const lyricsStore = useLyricsStore();

  // v3.84: 아티스트 목소리(프리셋 XOR 클론) — 프리셋이면 보컬 성별/스타일 기본 선택
  // v3.292 [VoiceLegacy]: 휴대폰 전용 '아티스트 목소리'는 더 이상 읽지 않는다(서버 아티스트 목소리가 정본) —
  // 남아 있던 옛 값이 보컬 기본값·목소리 순서를 몰래 바꾸던 문제 차단.
  const artistVoice = null as ReturnType<typeof useVoiceStore.getState>['artistVoice'];
  const artistPreset = artistVoice?.type === 'preset' ? artistVoice : null;
  // v3.232 K14 [KidsGate]: 어린이 계정 — 내 목소리(클론)·참고 음원 업로드 숨김, 간편 목소리만. 성인은 false(기존 그대로)
  const isChildAccount = useIsChild();
  // v3.277 [GuestCompose]: 게스트도 같은 제한 UI(문구는 계정 유형별 — 어린이 전용 안내는 isChildAccount 로만)
  const isGuestUser = useAuthStore((s) => !s.user);
  const isRestricted = isChildAccount || isGuestUser;
  const voiceModePrompt = isRestricted
    ? '목소리는 간편 목소리(보컬 스타일 선택)로 만들어요! 아래에서 골라주세요.'
    : '목소리는 어떻게 할까요? 간편 목소리(보컬 스타일 선택) 또는 내 목소리(클로닝한 목소리)로 만들 수 있어요!';

  // v3.219 [ComposeDraft]: 마운트 시점 draft 판정(커버 v3.202 H-⑤ 패턴) — lyricsKey 일치 +
  // 사용자 진행(대화 2개 이상)이 있을 때만 hydrate. 불일치 draft는 아래 마운트 effect가 폐기.
  const [resumeDraft] = useState<ComposeDraft | null>(() => getResumableComposeDraft());
  const draftAnswers: ComposeDraftAnswers | null = resumeDraft ? resumeDraft.answers : null;
  // v3.219 [ComposeDraft]: 복원 안내 배너(+'처음부터' 액션) 노출 여부
  const [showResumeNotice, setShowResumeNotice] = useState(!!resumeDraft);

  const [step, setStep] = useState(resumeDraft ? resumeDraft.step : 0);
  // v3.451 [CreationPreview]: 키·BPM 미리 듣기 — 단계가 바뀌거나 화면을 떠나면 멈춤(듣던 곡은 이어 재생)
  const previewPlaying = useCreationPreviewStore((s) => s.playing);
  useEffect(() => { creationPreview.stop(); }, [step]);
  useFocusEffect(useCallback(() => () => creationPreview.stop(), []));
  // v3.135(대표): 가사 다음·보컬 전 아티스트 선택 단계(step 200) — 선택은 선택사항.
  // 목소리(persona) 연결 아티스트면 작곡에 자동 반영(보컬·내 목소리 단계 스킵).
  const [artists, setArtists] = useState<ServerArtist[] | null>(null);
  const [artistVoiceApplied, setArtistVoiceApplied] = useState(
    draftAnswers ? draftAnswers.artistVoiceApplied : false
  );
  const [selectedArtistId, setSelectedArtistId] = useState<string | null>(
    draftAnswers ? draftAnswers.selectedArtistId : null
  );
  // v3.241 [ArtistSelect] P0-3: step 200 대표(is_default) 미리선택 1회 가드 — draft 복원 시에는
  // 사용자 확정값(스킵=null 포함)을 존중해 재적용하지 않는다(personaDefaultAppliedRef 관행).
  const artistPreselectAppliedRef = useRef(!!resumeDraft);
  const [chatHistory, setChatHistory] = useState<ChatMessage[]>(
    resumeDraft
      ? (resumeDraft.chatHistory as ChatMessage[])
      : [{ type: 'director', text: DIRECTOR_MESSAGES[0] }]
  );

  // Local state for each step — v3.219 [ComposeDraft]: draft 복원 시 답변 스냅샷으로 hydrate
  const [editedTitle, setEditedTitle] = useState(
    draftAnswers ? draftAnswers.editedTitle : lyricsStore.generatedTitle || ''
  );
  const [editedLyrics, setEditedLyrics] = useState(
    draftAnswers ? draftAnswers.editedLyrics : lyricsStore.generatedLyrics || musicStore.lyrics || ''
  );
  const [fullEditOpen, setFullEditOpen] = useState(false); // v3.464 [LyricsFullEdit]
  const [selectedGenre, setSelectedGenre] = useState(
    draftAnswers ? draftAnswers.selectedGenre : lyricsStore.genre || musicStore.genre || ''
  );
  const [selectedMood, setSelectedMood] = useState(
    draftAnswers ? draftAnswers.selectedMood : lyricsStore.mood || musicStore.mood || ''
  );
  const [useVocal, setUseVocal] = useState(draftAnswers ? draftAnswers.useVocal : true);
  // v3.84: 프리셋 아티스트 목소리가 있으면 그 성별/스타일이 기본 선택(사용자 변경 가능)
  const [selectedVocalStyle, setSelectedVocalStyle] = useState(
    draftAnswers ? draftAnswers.selectedVocalStyle : musicStore.vocalStyle || artistPreset?.style || ''
  );
  const [selectedVocalGender, setSelectedVocalGender] = useState(
    draftAnswers
      ? draftAnswers.selectedVocalGender
      : artistPreset ? (artistPreset.gender === 'male' ? '남성' : '여성') : ''
  );
  const [subVocalGender, setSubVocalGender] = useState(draftAnswers ? draftAnswers.subVocalGender : '');
  const [subVocalStyle, setSubVocalStyle] = useState(draftAnswers ? draftAnswers.subVocalStyle : '');
  // v3.330 [VocalAge]: 목소리 나이(대표 나이 숫자, null=상관없음) — 아티스트 나이 자동 또는 step 230 답
  const [selectedVocalAge, setSelectedVocalAge] = useState<number | null>(draftAnswers?.selectedVocalAge ?? null);
  const [styleDesc, setStyleDesc] = useState('');
  const [refStyle, setRefStyle] = useState(draftAnswers ? draftAnswers.refStyle : '');
  const [negativeTags, setNegativeTags] = useState(draftAnswers ? draftAnswers.negativeTags : '');
  const [customVocalInput, setCustomVocalInput] = useState('');
  // Suno 상세 파라미터 (Switch 제거 → 각 단계에서 "적용"/"건너뛰기"로 반영 여부 결정)
  const [negativeTagsOn, setNegativeTagsOn] = useState(draftAnswers ? draftAnswers.negativeTagsOn : false);
  const [styleWeight, setStyleWeight] = useState(draftAnswers ? draftAnswers.styleWeight : 0.5);
  const [styleWeightOn, setStyleWeightOn] = useState(draftAnswers ? draftAnswers.styleWeightOn : false);
  const [weirdness, setWeirdness] = useState(draftAnswers ? draftAnswers.weirdness : 0.3);
  const [weirdnessOn, setWeirdnessOn] = useState(draftAnswers ? draftAnswers.weirdnessOn : false);
  const [audioWeight, setAudioWeight] = useState(draftAnswers ? draftAnswers.audioWeight : 0.5);
  const [audioWeightOn, setAudioWeightOn] = useState(draftAnswers ? draftAnswers.audioWeightOn : false);
  // v3.78: 내 목소리 페르소나 — personaModel은 적용 방식('voice'=목소리까지, 'style'=스타일만)
  const [personaModel, setPersonaModel] = useState<'' | 'style' | 'voice'>(
    draftAnswers ? draftAnswers.personaModel : 'voice'
  );
  const [personaModelOn, setPersonaModelOn] = useState(draftAnswers ? draftAnswers.personaModelOn : false);
  const [selectedPersonaId, setSelectedPersonaId] = useState<string | null>(
    draftAnswers ? draftAnswers.selectedPersonaId : null
  );
  // v3.219 [ComposeDraft]: 복원 시 클론 기본 선택 재적용 금지(사용자 확정값 우선)
  const personaDefaultAppliedRef = useRef(!!resumeDraft);
  // v3.145: 장르/분위기 재선택 모드 — 302에서 '아니요' 시 300→301 모두 다시 질문
  const repickRef = useRef(false);
  // v3.202(E/F): 비파괴 되감기 컨텍스트 — 탭한 버블 idx·되감은 step·복귀할 원래 step.
  // 활성 중에는 답변 핸들러가 대화를 덧붙이는 대신 해당 버블/에코만 치환하고 resumeStep으로 복귀.
  const rewindRef = useRef<{ idx: number; target: number; resumeStep: number } | null>(null);
  // v3.204(④): 선택지형 답변 편집 모달이 보여주는 스텝(null=닫힘) — setStep과 독립(입력 영역 유지)
  const [editStep, setEditStep] = useState<number | null>(null);
  // v3.202(J): 연주곡 진입 스냅샷 — ComposeLyricsPick '가사 없이 만들기' 경로(가사 공백 상태로 진입).
  // 마운트 시점에 고정해, 이후 보컬 스텝의 Instrumental 선택(가사 유지·무보컬)과 구분한다.
  const instrumentalEntryRef = useRef(
    useMusicStore.getState().instrumental && !useMusicStore.getState().lyrics.trim()
  );
  // v3.146(대표): 장르/분위기 직접 입력 — 작사 디렉터와 동일한 자유 입력 UI (step 300/301 공용)
  const [customPickInput, setCustomPickInput] = useState('');
  const [bpmValue, setBpmValue] = useState(draftAnswers ? draftAnswers.bpmValue : 120);
  const [bpmOn, setBpmOn] = useState(draftAnswers ? draftAnswers.bpmOn : false);
  const [musicalKey, setMusicalKey] = useState(draftAnswers ? draftAnswers.musicalKey : '');
  const [musicalKeyOn, setMusicalKeyOn] = useState(draftAnswers ? draftAnswers.musicalKeyOn : false);
  // v3.276 [RefLink]: step 5 유튜브 링크 입력 UI — 입력칸 열림·입력값·조회 중
  const [refLinkOpen, setRefLinkOpen] = useState(false);
  const [refLinkInput, setRefLinkInput] = useState('');
  const [refLinkLoading, setRefLinkLoading] = useState(false);

  // Recording state
  const [isRecording, setIsRecording] = useState(false);
  const [recordingDuration, setRecordingDuration] = useState(0);
  const recordingRef = useRef<Audio.Recording | null>(null);
  const timerRef = useRef<ReturnType<typeof setInterval> | null>(null);
  const scrollRef = useRef<ScrollView>(null);

  useEffect(() => {
    setTimeout(() => {
      scrollRef.current?.scrollToEnd({ animated: true });
    }, 100);
  }, [chatHistory, step]);

  // v3.156a: 작곡 대화는 마운트 시 처음부터 시작하므로 이전 작곡의 아티스트 선택이
  // store에 남아 새 곡에 오염되지 않도록 초기화 (musicStore.reset()은 호출처가 없음).
  // v3.202(J): instrumental은 여기서 리셋 금지 — ComposeLyricsPick 카드 경로가 직전에 세팅한
  // 플래그다. 잔존 방지는 가사 선택(handlePick)·ComposerSelect 정규화가 담당.
  // v3.219 [ComposeDraft]: 강제 초기화는 "새 대화" 분기에서만 — draft 복원(이어서) 시에는
  // 답변 스냅샷의 아티스트 선택을 되살린다(복원 충돌 해소). 새 대화면 lyricsKey 불일치
  // draft(다른 가사의 잔존분)도 함께 폐기한다.
  useEffect(() => {
    const music = useMusicStore.getState();
    if (resumeDraft) {
      music.setArtistCharacterId(draftAnswers?.artistCharacterId ?? null);
      // v3.242: 명시적 스킵 복원 — 스킵한 draft가 대표 미리선택·발매 대표 폴백으로 되살아나지 않게
      // (구 draft 스냅샷엔 필드가 없을 수 있음 → false = v3.241 동작 유지)
      music.setArtistExplicitSkip(draftAnswers?.artistExplicitSkip ?? false);
      // v3.276 [RefLink]: draft에 링크가 있으면 복원(구 draft=필드 없음 → 메모리 값 유지)
      if (draftAnswers?.referenceLink) music.setReferenceLink(draftAnswers.referenceLink);
      if (__DEV__) {
        console.info('[ComposeDraft] draft 복원 — 이어서 진행', {
          step: resumeDraft.step,
          chatLen: resumeDraft.chatHistory.length,
          lyricsKey: resumeDraft.lyricsKey,
        });
      }
      return;
    }
    if (music.composeDraft) {
      if (__DEV__) {
        console.info('[ComposeDraft] lyricsKey 불일치/무진행 — draft 폐기 후 새 대화', {
          draftKey: music.composeDraft.lyricsKey,
          currentKey: computeComposeLyricsKey(),
        });
      }
      music.clearComposeDraft();
    }
    music.setArtistCharacterId(null);
    music.setArtistExplicitSkip(false); // v3.242: 새 대화 = 이전 곡의 스킵 선택도 초기화
    music.clearReferenceLink(); // v3.276 [RefLink]: 새 대화 = 이전 곡의 링크 참조 비움
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // v3.219 [ComposeDraft]: 진행 대화·답변 스냅샷을 store에 미러링(커버 v3.202 H-⑤ 패턴) —
  // 재진입 복원 원천. 사용자 진행이 있을 때만 기록하고, 발매 성공(MusicResult)·'처음부터'에만
  // 지운다. 텍스트 입력(제목·가사)은 dep에 포함해 미확정 편집도 스냅샷에 실린다.
  useEffect(() => {
    if (!chatHistory.some((m) => m.type === 'user')) return;
    useMusicStore.getState().setComposeDraft({
      lyricsKey: computeComposeLyricsKey(),
      step,
      chatHistory,
      answers: {
        editedTitle,
        editedLyrics,
        selectedGenre,
        selectedMood,
        useVocal,
        selectedVocalStyle,
        selectedVocalGender,
        subVocalGender,
        subVocalStyle,
        refStyle,
        negativeTags,
        negativeTagsOn,
        styleWeight,
        styleWeightOn,
        weirdness,
        weirdnessOn,
        audioWeight,
        audioWeightOn,
        personaModel,
        personaModelOn,
        selectedPersonaId,
        bpmValue,
        bpmOn,
        musicalKey,
        musicalKeyOn,
        artistVoiceApplied,
        selectedArtistId,
        artistCharacterId: useMusicStore.getState().artistCharacterId,
        artistExplicitSkip: useMusicStore.getState().artistExplicitSkip, // v3.242
        referenceLink: useMusicStore.getState().referenceLink, // v3.276 [RefLink]
        selectedVocalAge, // v3.330 [VocalAge]
      },
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [chatHistory, step, editedTitle, editedLyrics, musicStore.referenceLink]);

  // v3.219 [ComposeDraft]: '처음부터' — draft 폐기 + 대화·답변 전부 초기 상태로(새 대화 마운트와 동치)
  const handleRestartCompose = () => {
    if (__DEV__) console.info('[ComposeDraft] 처음부터 — draft 폐기·대화 초기화');
    const music = useMusicStore.getState();
    music.clearComposeDraft();
    music.setArtistCharacterId(null); // v3.156a 마운트 초기화와 동치(새 대화)
    music.setArtistExplicitSkip(false); // v3.242: 처음부터 = 스킵 선택도 새로(대표 미리선택 복귀)
    music.clearReferenceLink(); // v3.276 [RefLink]: 처음부터 = 링크 참조도 비움
    setRefLinkOpen(false);
    setRefLinkInput('');
    rewindRef.current = null;
    repickRef.current = false;
    personaDefaultAppliedRef.current = false;
    artistPreselectAppliedRef.current = false; // v3.241 [ArtistSelect]: 처음부터 = 대표 미리선택도 새로
    setEditStep(null);
    setStep(0);
    setChatHistory([{ type: 'director', text: DIRECTOR_MESSAGES[0] }]);
    setArtistVoiceApplied(false);
    setSelectedArtistId(null);
    setEditedTitle(lyricsStore.generatedTitle || '');
    setEditedLyrics(lyricsStore.generatedLyrics || music.lyrics || '');
    setSelectedGenre(lyricsStore.genre || music.genre || '');
    setSelectedMood(lyricsStore.mood || music.mood || '');
    setUseVocal(true);
    setSelectedVocalStyle(music.vocalStyle || artistPreset?.style || '');
    setSelectedVocalGender(artistPreset ? (artistPreset.gender === 'male' ? '남성' : '여성') : '');
    setSubVocalGender('');
    setSubVocalStyle('');
    setSelectedVocalAge(null); // v3.330 [VocalAge]
    setRefStyle('');
    setNegativeTags('');
    setNegativeTagsOn(false);
    setStyleWeight(0.5);
    setStyleWeightOn(false);
    setWeirdness(0.3);
    setWeirdnessOn(false);
    setAudioWeight(0.5);
    setAudioWeightOn(false);
    setPersonaModel('voice');
    setPersonaModelOn(false);
    setSelectedPersonaId(null);
    setBpmValue(120);
    setBpmOn(false);
    setMusicalKey('');
    setMusicalKeyOn(false);
    setCustomPickInput('');
    setShowResumeNotice(false);
  };

  // v3.200: 작곡 플로우 진입 시 창작 세션 확보(1회, idempotent) — 가사 화면에서 이미
  // 시작된 세션이 있으면 그대로 잇는다(같은 곡 흐름). 실패해도 무해 — 생성 요청 시
  // 서버가 세션을 자동 생성한다(구버전 앱 호환, PLAN B2).
  useEffect(() => {
    if (isGuestNow()) return; // v3.277 [GuestCompose]: 게스트는 창작 기록 세션 없음(로그인 전용 API)
    ensureCreationSession().catch((err: any) => {
      console.error('[CreationLog] 작곡 진입 세션 확보 실패(진행 무영향):', err?.message);
    });
  }, []);

  // v3.94: 디렉터 피로/쿨다운 — GET /fatigue/status (사다리: 그날 1곡 2h/2곡 4h/3곡 8h/4곡+ 12h, 자정 리셋)
  const [fatigue, setFatigue] = useState<FatigueStatus | null>(null);
  const [fatigueRemainSec, setFatigueRemainSec] = useState(0);

  const applyFatigueStatus = useCallback((data: FatigueStatus) => {
    setFatigue(data);
    setFatigueRemainSec(Math.max(0, Math.floor(data?.cooldown_remaining_sec ?? 0)));
  }, []);

  const refreshFatigue = useCallback(async () => {
    if (isGuestNow()) return; // v3.277 [GuestCompose]: 게스트 체험은 피로 게이트 없음(서버도 미적용)
    try {
      const data = await getFatigueStatus();
      applyFatigueStatus(data);
    } catch (err: any) {
      // 조회 실패는 게이트 오픈 — 서버 게이트(429)가 최종 방어 (fatigue_service.py:144 check_gate 동일 정책)
      console.warn('[MusicGeneration] [fatigue] 상태 조회 실패:', err?.response?.status, err?.message);
    }
  }, [applyFatigueStatus]);

  // 진입/복귀 시 상태 갱신 (곡 완성으로 쿨다운이 새로 시작됐을 수 있음)
  useFocusEffect(
    useCallback(() => {
      refreshFatigue();
    }, [refreshFatigue])
  );

  // 쿨다운 1초 카운트다운 — 0 도달 시 서버 상태 재확인(해제 반영, MAIDOL StudioTab2 관행)
  useEffect(() => {
    if (fatigueRemainSec <= 0) return undefined;
    const timeout = setTimeout(() => {
      setFatigueRemainSec((s) => Math.max(0, s - 1));
      if (fatigueRemainSec === 1) refreshFatigue();
    }, 1000);
    return () => clearTimeout(timeout);
  }, [fatigueRemainSec, refreshFatigue]);

  // v3.102: 구 Voice Persona 목록(personas) 제거 — v216 서버 삭제. 내 목소리 후보는 클론(ready)만.
  // v3.84: 클론형 아티스트 목소리일 때만 클론 목록에서 매칭
  const artistCloneVoiceId = artistVoice?.type === 'clone' ? artistVoice.personaId : null;

  // v3.83: 정식 클로닝 목소리 — ready(voice_id 확보)만 후보에 포함.
  // 선택 시 persona_id=voice_id(Suno voice_id), 적용 방식은 'voice' 고정
  // (musicService가 'voice_persona'로 변환 — v216 권장 경로).
  const voiceClones = useVoiceStore((s) => s.clones);
  const clonesLoading = useVoiceStore((s) => s.clonesLoading);
  const fetchClones = useVoiceStore((s) => s.fetchClones);
  const readyClones = voiceClones.filter((c) => c.status === 'ready' && !!c.voice_id);
  const artistClone = artistCloneVoiceId
    ? readyClones.find((c) => c.voice_id === artistCloneVoiceId)
    : undefined;
  const otherClones = artistClone
    ? readyClones.filter((c) => c.voice_id !== artistClone.voice_id)
    : readyClones;

  // 내 목소리 스텝 진입 시(+VoiceManage에서 돌아왔을 때) 목록 갱신
  useFocusEffect(
    useCallback(() => {
      if (step === 12 || step === 210) {
        fetchClones();
      }
    }, [step, fetchClones])
  );

  // v3.202(G): 아티스트 목록 새로고침 — 아티스트 디렉터(Dialogue)에 다녀온 뒤 복귀 시
  // 방금 만든 아티스트가 선택지에 반영되도록.
  const refreshArtists = useCallback(async () => {
    try {
      const list = (await listArtists()).characters;
      setArtists(list);
      console.info('[MusicGeneration] 아티스트 목록 갱신', { count: list.length });
    } catch (err: any) {
      console.error('[MusicGeneration] 아티스트 목록 갱신 실패', { status: err?.response?.status });
    }
  }, []);

  // v3.202(G): 아티스트 단계에서 화면 복귀(focus) 시 목록 갱신 — Dialogue(artist)는 push라
  // 이 화면(chatHistory/step)이 스택에 보존되고, 뒤로가기로 돌아오면 여기서 이어진다.
  useFocusEffect(
    useCallback(() => {
      if (step === 200) refreshArtists();
    }, [step, refreshArtists])
  );

  // v3.254 [VoiceExpired]: 재학습 위저드에서 복귀(focus)하면 아티스트의 최신 클론 voice_id로
  // 전송값을 갱신 — 위저드가 patchArtist로 새 클론을 연결해도 selectedPersonaId에는 만료된
  // 옛 voice_id가 남아 생성 시 서버 400이 나는 문제 차단. 아티스트 경유 클론 적용 상태에서만
  // 검사하고, 조회 실패는 무시(기존 상태 유지 — 생성 직전 ensureArtistVoiceUsable이 최종 판정).
  useFocusEffect(
    useCallback(() => {
      if (!artistVoiceApplied || !personaModelOn || !selectedPersonaId) return;
      const cid = useMusicStore.getState().artistCharacterId;
      if (!cid) return;
      (async () => {
        try {
          const artist = await getArtist(cid);
          if (
            artist.persona_voice_id &&
            artist.persona_status === 'ready' &&
            artist.persona_voice_id !== selectedPersonaId
          ) {
            console.info('[Voice] focus — 아티스트 최신 목소리로 전송값 갱신', { cid });
            setSelectedPersonaId(artist.persona_voice_id);
            setPersonaModel('voice');
          }
        } catch (err: any) {
          console.warn('[Voice] focus 목소리 재검사 실패 — 무시', { status: err?.response?.status });
        }
      })();
      // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [artistVoiceApplied, personaModelOn, selectedPersonaId])
  );

  // v3.241 [ArtistSelect] P0-3 [25]: 아티스트 단계(200) 진입 시 계정 대표(is_default)를 초기값으로
  // 미리선택 — 미선택 생성이 실사 폴백으로 잘못 발매되는 문제의 FE 절반(결과 화면 폴백은 app-1).
  // 초기값일 뿐: 다른 아티스트 선택·'아티스트 없이 진행'(null 클리어)은 기존 그대로. 만료/미연결
  // 대표도 미리선택은 하되 확정 탭 시 기존 게이트(handleArtistPick)가 그대로 막는다.
  // 연주곡은 step 200에 진입하지 않으며(v3.203 재배선) 방어로도 제외.
  useEffect(() => {
    if (step !== 200 || artistPreselectAppliedRef.current) return;
    if (!artists || artists.length === 0) return;
    if (useMusicStore.getState().instrumental) return;
    artistPreselectAppliedRef.current = true;
    if (selectedArtistId) return; // 이미 선택돼 있으면 존중(되감기 재진입 등)
    const def = pickDefaultArtist(artists);
    if (!def) return; // 대표 없음(edge) → 미리선택 없음(기존 동작)
    setSelectedArtistId(def.character_id);
    useMusicStore.getState().setArtistCharacterId(def.character_id);
    useMusicStore.getState().setArtistExplicitSkip(false); // v3.242: 아티스트 선택 상태로 전환 = 스킵 아님
    if (__DEV__) console.info(`[ArtistSelect] 대표 미리선택 cid=${def.character_id} kind=${def.kind}`);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [step, artists]);

  // v3.84: 아티스트 목소리가 "클론"이면 기본 선택 (최초 1회만 — 사용자가 해제하면 존중).
  // "프리셋"이면 이 스텝은 건너뛰기 기본 — 스타일 태그는 성별/스타일 스텝에서 이미 반영됨.
  useEffect(() => {
    if (step === 12 && !personaDefaultAppliedRef.current && artistClone && !isRestricted) {
      personaDefaultAppliedRef.current = true;
      setSelectedPersonaId(artistClone.voice_id ?? null);
      setPersonaModel('voice'); // 클론은 목소리 적용 고정
    }
  }, [step, artistClone]);

  // v3.232 K14 [KidsGate]: 어린이 — 초안 복원 등으로 내 목소리 단계(12)·클론 목록(210)에 놓이면 건너뛴다(방어).
  // 복원된 내 목소리 적용값도 해제. 참고 음원(파일)도 비운다(서버가 거부). 성인은 조건 false.
  useEffect(() => {
    if (!isRestricted) return;
    if (personaModelOn || selectedPersonaId) {
      console.info('[KidsGate] voice hidden — 내 목소리 적용 해제');
      setPersonaModelOn(false);
      setSelectedPersonaId(null);
    }
    if (useMusicStore.getState().referenceFile) {
      console.info('[KidsGate] voice hidden — 참고 음원 제외');
      musicStore.setReferenceFile(null, null);
    }
    if (useMusicStore.getState().referenceLink) {
      console.info('[KidsGate] [RefLink] 어린이 — 링크 참조 제외');
      musicStore.clearReferenceLink();
    }
    if (rewindRef.current) return;
    if (step === 12 && !artistVoiceApplied) {
      console.info('[KidsGate] voice hidden — step12 건너뜀');
      setChatHistory((prev) => [
        ...prev,
        { type: 'user', text: '건너뛰기' },
        { type: 'director', text: '목소리는 간편 목소리로 부를게요! 이 단계는 건너뛸게요.' },
      ]);
      setStep(13);
    } else if (step === 210) {
      console.info('[KidsGate] voice hidden — step210 → 220');
      setStep(220);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isRestricted, step]);

  // v3.135: 아티스트 목소리가 이미 적용된 경우 내 목소리(step 12) 단계 자동 통과
  // v3.202(E/F): 되감기 중에는 자동 통과 금지 — 사용자가 이 스텝을 직접 다시 고르는 중
  useEffect(() => {
    if (rewindRef.current) return;
    if (step === 12 && artistVoiceApplied) {
      console.info('[MusicGeneration] step12 스킵 — 아티스트 목소리 적용됨');
      setChatHistory((prev) => [
        ...prev,
        { type: 'user', text: '목소리 결정 완료' },
        { type: 'director', text: '목소리는 이미 정해져 있어서 이 단계는 건너뛸게요!' },
      ]);
      setStep(13);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [step, artistVoiceApplied]);

  // ── v3.202(E/F): 대화 커밋 공용 헬퍼 — 모든 답변 핸들러가 이 함수로 대화를 기록한다 ──
  // 일반 모드: [user, directors...] append + setStep(nextStep) (기존 동작과 동일).
  // 되감기 모드(rewindRef 활성): prev.slice 파괴적 절단(v3.148) 폐기 → 비파괴 치환:
  //   ① 탭한 user 버블(idx)의 text만 새 값으로 교체(step 태그 보존)
  //   ② 직후 디렉터 에코 버블(구값 언급) 치환 — 식별은 echoOfStep === 되감은 step 메타 매치로만
  //      (암묵 idx+1 가정·문자열 검색 금지). 핸들러가 새 값 기준으로 재생성한 텍스트로 순서대로 덮어쓰고,
  //      새 메시지가 더 적으면 남는 기존 에코는 보존한다.
  //   ③ 이후 대화·다른 답변·진행 step 전부 보존 — 원래 위치(resumeStep)로 복귀.
  const commitExchange = (user: ChatMessage, directors: ChatMessage[], nextStep: number) => {
    // v3.219 [ComposeDraft]: 이어서 답변 시작 — 복원 안내 배너 접기
    setShowResumeNotice(false);
    const rw = rewindRef.current;
    if (rw) {
      rewindRef.current = null;
      console.info('[MusicGeneration] 되감기 커밋(비파괴 치환)', { idx: rw.idx, target: rw.target, resume: rw.resumeStep });
      setChatHistory((prev) => {
        const next = [...prev];
        if (next[rw.idx]?.type === 'user') next[rw.idx] = { ...next[rw.idx], text: user.text };
        let di = 0;
        for (let j = rw.idx + 1; j < next.length && di < directors.length; j++) {
          const m = next[j];
          if (m.type !== 'director' || m.echoOfStep !== rw.target) break;
          next[j] = { type: 'director', text: directors[di].text, echoOfStep: rw.target };
          di++;
        }
        return next;
      });
      setStep(rw.resumeStep);
      return;
    }
    setChatHistory((prev) => [
      ...prev,
      user,
      ...directors.map((d) => ({ ...d, echoOfStep: user.step })),
    ]);
    setStep(nextStep);
  };

  const advanceStep = (userAnswer: string, nextStep: number) => {
    const directorText =
      nextStep >= DIRECTOR_MESSAGES.length
        ? '모든 설정이 완료됐어요! 아래 버튼을 눌러 음악을 만들어볼까요?'
        : DIRECTOR_MESSAGES[nextStep];
    commitExchange(
      { type: 'user', text: userAnswer, step },
      [{ type: 'director', text: directorText }],
      nextStep
    );
  };

  // ── v3.148(대표): 작곡 대화도 작사처럼 내 답변 탭 → 그 단계부터 다시 선택 ──
  const questionForStep = (s: number): string => {
    switch (s) {
      case 3:
        return lyricsStore.isDuet ? '듀엣 곡이네요! 메인 보컬 성별을 선택해주세요.' : DIRECTOR_MESSAGES[3];
      case 100: return '서브 보컬 성별을 선택해주세요!';
      case 101: return '서브 보컬 스타일을 선택해주세요!';
      case 230: return VOICE_AGE_QUESTION;
      case 200: {
        // v3.301 [ArtistInfo]: 질문에 내 아티스트 이름을 함께(카드만으론 누가 있는지 한눈에 안 보였음 — 대표 10-07)
        const names = (artists || []).map((a) => (a.name || '').trim()).filter(Boolean);
        const list = names.length ? ` 내 아티스트: ${names.slice(0, 5).join(', ')}${names.length > 5 ? ` 외 ${names.length - 5}명` : ''}.` : '';
        return `함께할 아티스트를 선택해주세요!${list} 목소리가 연결된 아티스트라면 그 목소리로 노래해요. (건너뛰어도 괜찮아요)`;
      }
      case 210: return '어떤 목소리로 노래할까요? 만들어둔 목소리를 골라주세요!';
      case 220: return voiceModePrompt;
      case 300: return '이 곡은 어떤 장르로 만들까요?';
      case 301: return '분위기는 어떻게 할까요?';
      case 310: return '곡 길이는 어느 정도로 할까요? 최대 6분까지 만들 수 있어요. (자동 = 길이를 맡겨요)';
      case 302: {
        const g = lyricsStore.genre || selectedGenre;
        const m = lyricsStore.mood || selectedMood;
        return `이 가사는 작사할 때 장르 '${g}' · 분위기 '${m}'(으)로 만들어졌어요. 이 느낌 그대로 작곡할까요? 다른 장르로 바꿔서 만들 수도 있어요!`;
      }
      default:
        return DIRECTOR_MESSAGES[s] || '';
    }
  };

  // v3.202(E/F): 비파괴 되감기 — 대화 절단·파생 상태 초기화(v3.148) 전면 폐기.
  // 값 반영은 각 답변 핸들러가 "새 값으로 세팅"하고(commitExchange 경유), 이후 대화·선택은 보존된다.
  const performRewind = (idx: number, target: number) => {
    // 연쇄 되감기(되감기 중 다른 버블 탭) — 복귀 지점은 최초의 원래 진행 위치를 유지
    const resumeStep = rewindRef.current ? rewindRef.current.resumeStep : step;
    console.info('[MusicGeneration] 대화 되감기(비파괴)', { idx, target, resumeStep });
    repickRef.current = false;
    rewindRef.current = { idx, target, resumeStep };
    if (target === 210) fetchClones();
    if (target === 200) refreshArtists(); // v3.202(G): 아티스트 재선택 — 목록 최신화
    setStep(target);
  };

  // v3.204(④): 확인 팝업 삭제 — 선택지형은 즉시 편집 모달(setStep 금지), 복합형은 즉시
  // performRewind + 입력 영역 상단 수정 배너. 커밋·복귀는 기존 commitExchange 되감기 분기 재사용.
  const handleUserBubbleTap = (idx: number) => {
    const msg = chatHistory[idx];
    if (msg?.type !== 'user' || msg.step == null) return;
    // v3.219 [ComposeDraft]: 답변 수정 시작도 "이어서" — 복원 안내 배너 접기(되감기 배너와 중복 방지)
    setShowResumeNotice(false);
    const target = msg.step;
    if (CHOICE_EDIT_STEPS.has(target)) {
      // 연쇄 되감기(편집 중 다른 버블 탭) — 복귀 지점은 최초의 원래 진행 위치 유지
      const resumeStep = rewindRef.current ? rewindRef.current.resumeStep : step;
      repickRef.current = false;
      rewindRef.current = { idx, target, resumeStep };
      if (target === 300 || target === 301) setCustomPickInput('');
      console.info('[MusicGeneration] 답변 편집 모달 열기', { idx, target, resumeStep });
      setEditStep(target);
      return;
    }
    performRewind(idx, target);
  };

  // v3.204(④): 복합형 되감기 취소 — 배너 [취소] → 되감기 해제 + 원래 진행 위치 복귀
  const cancelRewind = () => {
    const rw = rewindRef.current;
    if (!rw) return;
    console.info('[MusicGeneration] 답변 수정 취소', { target: rw.target, resume: rw.resumeStep });
    rewindRef.current = null;
    setStep(rw.resumeStep);
  };

  // v3.204(④): 수정 배너용 스텝 라벨
  const stepEditLabel = (s: number): string => {
    switch (s) {
      case 0: return '제목';
      case 1: return '가사';
      case 3: return '보컬';
      case 4: return '보컬 스타일';
      case 5: return '참고 음악';
      case 6: return '제외 스타일';
      case 7: return '자유도';
      case 8: return '대중성·실험성';
      case 9: return '참고음 세기';
      case 10: return 'BPM';
      case 11: return '키';
      case 12: return '내 목소리';
      case 100: return '서브 보컬';
      case 101: return '서브 보컬 스타일';
      case 230: return '목소리 나이';
      case 200: return '아티스트';
      case 210: return '내 목소리';
      case 220: return '목소리 방식';
      case 300: return '장르';
      case 301: return '분위기';
      case 302: return '장르·분위기';
      case 310: return '곡 길이';
      default: return '이';
    }
  };

  // v3.204(④): 편집 모달 선택지 — 해당 스텝의 기존 선택지 배열 재사용
  const editChoicesForStep = (s: number): string[] => {
    switch (s) {
      case 3: return [...VOCAL_OPTIONS]; // v3.207(⑧): 편집 모달에서도 연주곡 선택지 제거
      case 100: return [...VOCAL_OPTIONS];
      case 4: return [...VOCAL_STYLES];
      case 101: return [...VOCAL_STYLES];
      case 230: return VOICE_AGE_OPTIONS.map((o) => o.label);
      case 220: return isRestricted ? ['간편 목소리 (보컬 스타일 선택)'] : ['간편 목소리 (보컬 스타일 선택)', '내 목소리 (클로닝한 목소리)'];
      case 300: return [...GENRE_OPTIONS];
      case 301: return [...MOOD_OPTIONS];
      case 310: return [...DURATION_OPTIONS.map((m) => `${m}분`), DURATION_AUTO_LABEL];
      case 11: return [...KEY_OPTIONS, KEY_AUTO_LABEL];
      case 302: return ['네, 이대로 갈게요', '아니요, 다른 장르·분위기로 만들래요'];
      default: return [];
    }
  };

  // v3.204(④): 편집 모달 onPick — 기존 스텝 핸들러를 그대로 호출 → commitExchange 되감기
  // 분기(비파괴 치환 + resumeStep 복귀)가 자동 수행. 연쇄(setStep)는 아래 effect가 모달을 갱신.
  const invokeEditPick = (s: number, choice: string) => {
    switch (s) {
      case 3: handleVocalSelect(choice); break;
      case 100: handleSubVocalSelect(choice); break;
      case 4: handleVocalStyleSelect(choice); break;
      case 101: handleSubVocalStyleSelect(choice); break;
      case 230: handleVoiceAgeSelect(choice); break;
      case 220:
        if (choice.startsWith('내 목소리')) handleMyVoiceEntry();
        else handleVoiceModeQuick();
        break;
      case 300: handleGenrePick(choice.slice(0, 30)); break; // 자유 입력 30자 제한(handleCustomPickSubmit 동일)
      case 301: handleMoodPick(choice.slice(0, 30)); break;
      case 310: {
        if (choice === DURATION_AUTO_LABEL) handleDurationPick(null);
        else {
          const min = parseInt(choice, 10);
          handleDurationPick(Number.isFinite(min) ? min : null);
        }
        break;
      }
      case 11: {
        // handleKeyConfirm은 musicalKey state를 읽어 편집 경로에선 stale — 값 명시 재현(동일 시맨틱)
        if (choice === KEY_AUTO_LABEL) {
          setMusicalKeyOn(false);
          advanceStep('자동 키', musicStore.instrumental || isRestricted ? 13 : 12); // v3.232: 어린이는 내 목소리(12) 스킵
        } else {
          setMusicalKey(choice);
          setMusicalKeyOn(true);
          advanceStep(`키: ${choice}`, musicStore.instrumental || isRestricted ? 13 : 12);
        }
        break;
      }
      case 302:
        if (choice.startsWith('네')) handleGenreConfirmYes();
        else handleGenreConfirmNo();
        break;
    }
  };

  const handleEditPick = (choice: string) => {
    const s = editStep;
    if (s == null) return;
    console.info('[MusicGeneration] 답변 편집', { step: s, choice });
    // 커밋/연쇄 여부와 무관하게 일단 닫기 — 연쇄(setStep)면 아래 effect가 다음 스텝 모달을 다시 연다
    setEditStep(null);
    invokeEditPick(s, choice);
  };

  const handleEditCancel = () => {
    const rw = rewindRef.current;
    rewindRef.current = null;
    setEditStep(null);
    // 연쇄 도중 취소(302→300 등에서 step이 이동한 상태) — 원래 진행 위치로 복귀
    if (rw && rw.resumeStep !== step) setStep(rw.resumeStep);
  };

  // v3.204(④): 편집 모달 연쇄/종료 동기화 — 되감기 중 핸들러가 setStep으로 연쇄하면
  // 새 스텝이 선택지형일 때 모달을 이어서 연다(302 '다시 고르기'→300, 300→301 등).
  // 복합 스텝 연쇄(220 '내 목소리'→210)는 모달 대신 배너+입력 영역 경로.
  // 커밋(rewindRef 해제) 후에는 항상 닫는다.
  useEffect(() => {
    const rw = rewindRef.current;
    if (!rw) {
      if (editStep != null) setEditStep(null);
      return;
    }
    if (CHOICE_EDIT_STEPS.has(step)) {
      if (editStep !== step) setEditStep(step);
    } else if (editStep != null) {
      setEditStep(null);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [step]);

  // v3.229 V1: 참고 음원 유무 ↔ "참고 음원의 세기"(step 9) 정합 — 되감기로 step 5(참고 음원)의
  // 업로드를 취소/추가해도 step 9 문답은 참고 음원이 있을 때만 존재한다. 스텝 번호는 불변이고
  // 대화(질문·답변 버블·echoOfStep 태그)만 정리한다. 되감기/편집 중에는 커밋·취소 후 판정.
  const hasReferenceFile = !!musicStore.referenceFile;
  useEffect(() => {
    if (rewindRef.current) return;
    if (musicStore.instrumental) return; // v3.203 연주곡 체인(참고 → BPM 직행)은 step 9를 쓰지 않음
    if (!hasReferenceFile) {
      if (chatHistory.some((m) => m.type === 'user' && m.step === 9)) {
        // 이미 답한 step 9 문답 제거: [디렉터 q9(echo 8)] [사용자 step 9] → 삭제,
        // 그 뒤 디렉터(BPM 질문, echo 9)는 echo 8로 재태깅(대중성 되감기 시 치환 대상 유지)
        console.info('[MusicGeneration] V1 참고 음원 없음 — 참고음 세기 문답 정리');
        setAudioWeightOn(false);
        setChatHistory((prev) => {
          const u9 = prev.findIndex((m) => m.type === 'user' && m.step === 9);
          if (u9 < 0) return prev;
          const q9 =
            u9 > 0 && prev[u9 - 1].type === 'director' && prev[u9 - 1].text === DIRECTOR_MESSAGES[9]
              ? u9 - 1
              : -1;
          const next: ChatMessage[] = [];
          prev.forEach((m, j) => {
            if (j === u9 || j === q9) return;
            if (j > u9 && m.type === 'director' && m.echoOfStep === 9) {
              next.push({ ...m, echoOfStep: 8 });
              return;
            }
            next.push(m);
          });
          return next;
        });
        return;
      }
      if (step === 9) {
        // 세기 질문 대기 중 참고 음원이 사라짐 → 대기 질문을 BPM(10)으로 교체
        console.info('[MusicGeneration] V1 참고음 세기 생략(참고 음원 없음) — 9 → 10');
        setAudioWeightOn(false);
        setChatHistory((prev) => {
          const last = prev[prev.length - 1];
          if (last?.type !== 'director' || last.text !== DIRECTOR_MESSAGES[9]) return prev;
          return [...prev.slice(0, -1), { ...last, text: DIRECTOR_MESSAGES[10] }];
        });
        setStep(10);
      }
      return;
    }
    // 참고 음원을 되감기로 새로 올렸고 BPM(10) 질문 대기 중이면 세기 질문(9)을 먼저 묻는다.
    // (이미 10을 지나간 경우는 audio_weight 미전송 = 서버 기본에 맡김)
    if (step === 10 && !chatHistory.some((m) => m.type === 'user' && m.step === 9)) {
      const last = chatHistory[chatHistory.length - 1];
      if (last?.type === 'director' && last.text === DIRECTOR_MESSAGES[10] && last.echoOfStep === 8) {
        console.info('[MusicGeneration] V1 참고 음원 추가 — 참고음 세기 질문(9) 복원');
        setChatHistory((prev) => {
          const l = prev[prev.length - 1];
          if (l?.type !== 'director' || l.text !== DIRECTOR_MESSAGES[10]) return prev;
          return [...prev.slice(0, -1), { ...l, text: DIRECTOR_MESSAGES[9] }];
        });
        setStep(9);
      }
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [step, hasReferenceFile]);

  // Step 0: Title confirm → step 1(가사 확인)
  // 편집한 제목을 lyricsStore에 반영 (이걸 안 하면 MyMusic / LyricsResult에서 원본만 보임)
  const handleTitleConfirm = () => {
    lyricsStore.setGeneratedTitle(editedTitle.trim());
    if (instrumentalEntryRef.current) {
      // v3.202(J): 연주곡(가사 없음) — 가사 확인(step 1) 스킵, 장르/분위기는 항상 새로 질문.
      // 이전 작사 세션의 잔존 장르/분위기로 "이 가사는..." 확인 문구(step 302)를 타지 않게 한다.
      console.info('[MusicGeneration] 연주곡 진입 — 가사 확인 스킵, 장르 질문으로');
      if (!rewindRef.current) repickRef.current = true; // 장르 선택 후 분위기도 질문
      commitExchange(
        { type: 'user', text: `제목: ${editedTitle || '(없음)'}`, step: 0 },
        [{ type: 'director', text: '연주곡으로 가볼게요! 이 곡은 어떤 장르로 만들까요?' }],
        300
      );
      return;
    }
    advanceStep(`제목: ${editedTitle || '(없음)'}`, 1);
  };

  // Step 1: Lyrics confirm → step 2(장르/분위기/스타일 안내, 자동)
  // 편집한 가사를 lyricsStore와 musicStore 양쪽에 즉시 반영
  const handleLyricsConfirm = () => {
    if (!editedLyrics.trim()) {
      showAlert('알림', '가사를 입력해주세요.');
      return;
    }
    lyricsStore.setGeneratedLyrics(editedLyrics.trim());
    musicStore.setLyrics(editedLyrics.trim());
    // v3.200: 가사 확인('적용') = 버전 커밋 시점(§7.4) — 수정 없으면 서비스가 중복 제거.
    // 최종본은 생성 요청 직전(musicService.generateWithSuno)에서 한 번 더 커밋·동봉된다.
    commitLyricsVersion('user_edit', editedLyrics.trim())
      .catch((err: any) => {
        console.error('[CreationLog] 작곡 대화 가사 커밋 실패(진행 무영향):', err?.message);
      });
    const preview = editedLyrics.trim().split('\n').slice(0, 2).join(' ');
    const displayText = preview.length > 40 ? preview.substring(0, 40) + '...' : preview;

    const genreInfo = lyricsStore.genre || selectedGenre;
    const moodInfo = lyricsStore.mood || selectedMood;
    const styleInfo = lyricsStore.style || '';
    // v3.137(대표): '자동' 표기 폐지 — 값이 없으면 디렉터가 장르(step 300)/분위기(step 301)를
    // 직접 질문해 실값을 받는다. 둘 다 있으면 실값 안내 후 진행.
    // v3.202(E/F): 아래 분기 전부 commitExchange 경유 — 되감기(가사 재수정) 시 비파괴 치환
    if (!genreInfo) {
      console.warn('[MusicGeneration] 장르 없음 — 선택 질문으로 전환');
      commitExchange(
        { type: 'user', text: `가사 확인: "${displayText}"`, step: 1 },
        [{ type: 'director', text: '이 가사에는 장르 정보가 없네요. 어떤 장르로 작곡할까요?' }],
        300
      );
      return;
    }
    if (!moodInfo) {
      console.warn('[MusicGeneration] 분위기 없음 — 선택 질문으로 전환');
      commitExchange(
        { type: 'user', text: `가사 확인: "${displayText}"`, step: 1 },
        [{ type: 'director', text: `장르는 ${genreInfo}(으)로 갈게요. 분위기는 어떻게 할까요?` }],
        301
      );
      return;
    }
    // v3.145(대표): 장르/분위기가 있어도 자동 확정하지 않고 확인 질문 — 같은 가사를
    // 완전히 다른 장르의 곡으로 만들 수 있어야 함. 아니오 → 작곡 디렉터 선택이 우선.
    commitExchange(
      { type: 'user', text: `가사 확인: "${displayText}"`, step: 1 },
      [{ type: 'director', text: `이 가사는 작사할 때 장르 '${genreInfo}' · 분위기 '${moodInfo}'(으)로 만들어졌어요. 이 느낌 그대로 작곡할까요? 다른 장르로 바꿔서 만들 수도 있어요!` }],
      302
    );
  };

  // v3.145: 장르/분위기 확정 공통 — 안내 후 아티스트 단계(구 자동 확정 후반부)
  const announceAndProceed = (genreInfo: string, moodInfo: string, styleInfo: string) => {
    const infoText = [genreInfo, moodInfo, styleInfo].filter(Boolean).join(', ');
    proceedToArtistStep(`확인! (${infoText})`, 302);
  };

  // v3.145: step 302 — 작사 장르/분위기 그대로 갈지 확인
  // v3.202(E/F): '네' 답변 버블(step 302)은 별도 커밋 없이 announce(=proceedToArtistStep 커밋)에
  // 흡수 — 되감기 치환이 한 버블에 대해 한 번만 일어나도록 단일 커밋 유지.
  const handleGenreConfirmYes = () => {
    const genreInfo = lyricsStore.genre || selectedGenre;
    const moodInfo = lyricsStore.mood || selectedMood;
    console.info('[MusicGeneration] 작사 장르/분위기 유지', { genre: genreInfo, mood: moodInfo });
    announceAndProceed(genreInfo, moodInfo, lyricsStore.style || '');
  };

  const handleGenreConfirmNo = () => {
    console.info('[MusicGeneration] 장르/분위기 재선택 진입 (작곡 선택 우선)');
    repickRef.current = true;
    if (rewindRef.current) {
      // v3.202(E/F): 되감기 중 전환 답변 — 커밋(치환)은 장르→분위기 확정 시 1회만 수행
      setStep(300);
      return;
    }
    commitExchange(
      { type: 'user', text: '아니요, 다르게 고를게요', step: 302 },
      [{ type: 'director', text: '좋아요! 이 곡은 어떤 장르로 만들까요?' }],
      300
    );
  };

  // v3.137: 장르/분위기 확정 후 아티스트 스텝으로 — handleLyricsConfirm 후반부와 동일 로직
  // v3.148: originStep — announce 말풍선이 응답한 step(되감기 태그)
  // v3.202(G): list.length>0 게이트 제거 — 아티스트 0명(조회 실패 포함)이어도 아티스트 단계를
  // 항상 노출한다(0명이면 '아티스트로 만들기' CTA → 아티스트 디렉터 안내). 스텝 번호 체계는
  // 유지하고 조건 분기로만 처리(재선택 idx 매핑 보존).
  const proceedToArtistStep = async (announce: string, originStep?: number) => {
    // v3.277 [GuestCompose]: 게스트 — 아티스트(로그인 전용)는 '아티스트 없이 진행'과 같은 상태로 건너뛰고 보컬 질문으로
    if (isGuestNow()) {
      console.info('[GuestCompose] 아티스트 단계 생략(게스트)');
      setSelectedArtistId(null);
      musicStore.setArtistCharacterId(null);
      musicStore.setArtistExplicitSkip(true);
      commitExchange(
        { type: 'user', text: announce, step: originStep },
        [{ type: 'director', text: musicStore.instrumental ? DIRECTOR_MESSAGES[5] : (lyricsStore.isDuet ? '듀엣 곡이네요! 메인 보컬 성별을 선택해주세요.' : DIRECTOR_MESSAGES[3]) }],
        musicStore.instrumental ? 5 : 3
      );
      return;
    }
    let list: ServerArtist[] = [];
    try {
      console.info('[MusicGeneration] calling listArtists (아티스트 선택 단계)');
      list = (await listArtists()).characters;
    } catch (err: any) {
      console.error('[MusicGeneration] listArtists failed — 0명 취급으로 아티스트 단계 계속', { status: err?.response?.status });
    }
    setArtists(list);
    commitExchange(
      { type: 'user', text: announce, step: originStep },
      [{ type: 'director', text: '함께할 아티스트를 선택해주세요! 목소리가 연결된 아티스트라면 그 목소리로 노래해요. (건너뛰어도 괜찮아요)' }],
      200
    );
  };

  // v3.137: step 300 — 장르 선택 (가사에 장르 정보 없거나 v3.145 재선택)
  const handleGenrePick = (genre: string) => {
    setSelectedGenre(genre);
    lyricsStore.setGenre(genre);
    const mood = lyricsStore.mood || selectedMood;
    // v3.145: 재선택 모드면 분위기도 무조건 다시 질문 (작곡 디렉터 선택이 우선)
    if (!mood || repickRef.current) {
      if (rewindRef.current) {
        // v3.202(E/F): 되감기 중 장르→분위기 체인 — 커밋(치환)은 분위기 확정 시 1회만
        setStep(301);
        return;
      }
      commitExchange(
        { type: 'user', text: genre, step: 300 },
        [{ type: 'director', text: '분위기는 어떻게 할까요?' }],
        301
      );
      return;
    }
    // v3.203: 연주곡(되감기 조합 방어 — mood 보유 && !repick 경로) — 아티스트(200) 대신 곡 길이(310)로
    if (musicStore.instrumental) {
      console.info('[MusicGeneration] 연주곡 — 장르 확정(분위기 보유), 곡 길이 질문(310)으로');
      commitExchange(
        { type: 'user', text: `장르: ${genre}`, step: 300 },
        [{ type: 'director', text: questionForStep(310) }],
        310
      );
      return;
    }
    proceedToArtistStep(`장르: ${genre}`, 300);
  };

  // v3.137: step 301 — 분위기 선택
  const handleMoodPick = (mood: string) => {
    repickRef.current = false;
    setSelectedMood(mood);
    lyricsStore.setMood(mood);
    // v3.203: 연주곡은 아티스트(200)·보컬 계열 질문을 모두 생략 — 분위기 다음은 곡 길이(310)
    if (musicStore.instrumental) {
      console.info('[MusicGeneration] 연주곡 — 분위기 확정, 곡 길이 질문(310)으로');
      commitExchange(
        { type: 'user', text: `분위기: ${mood}`, step: 301 },
        [{ type: 'director', text: questionForStep(310) }],
        310
      );
      return;
    }
    proceedToArtistStep(`분위기: ${mood}`, 301);
  };

  // v3.203: step 310 — 연주곡 곡 길이 선택(분 단위, null=자동). 분→초 환산해 store에 저장하면
  // MusicLoading→musicService가 body.duration(Suno V6 10~360초)으로 전송한다.
  // commitExchange 경유 — 되감기 재선택 시 유저 버블·직후 에코가 echoOfStep(310) 메타 매치로
  // 비파괴 치환된다(일반 커밋 시 user.step=310이 에코에 자동 태깅됨).
  const handleDurationPick = (min: number | null) => {
    musicStore.setDurationSec(min ? min * 60 : null);
    console.info('[MusicGeneration] 연주곡 곡 길이 선택', { min, durationSec: min ? min * 60 : null });
    commitExchange(
      { type: 'user', text: min ? `곡 길이: ${min}분` : '자동', step: 310 },
      [{ type: 'director', text: DIRECTOR_MESSAGES[5] }],
      5
    );
  };

  // v3.146: 장르/분위기 직접 입력 제출 — 선택 버튼과 동일 경로 재사용 (30자 제한)
  const handleCustomPickSubmit = (kind: 'genre' | 'mood') => {
    const v = customPickInput.trim().slice(0, 30);
    if (!v) return;
    console.info('[MusicGeneration] 직접 입력', { kind, value: v });
    setCustomPickInput('');
    if (kind === 'genre') handleGenrePick(v);
    else handleMoodPick(v);
  };

  // v3.137: 아티스트 gender 자유 문자열 → 보컬 성별 매핑 (미확정이면 null)
  const mapArtistGender = (g?: string | null): '남성' | '여성' | null => {
    const v = (g || '').toLowerCase();
    if (!v) return null;
    if (v.includes('남') || v.includes('male') && !v.includes('female')) return '남성';
    if (v.includes('여') || v.includes('female')) return '여성';
    return null;
  };

  // v3.135: 아티스트 선택 (null = 건너뛰기)
  const handleArtistPick = (artist: ServerArtist | null) => {
    // v3.202(J)→v3.203: 연주곡 체인이 장르→분위기→곡 길이(310)→참고(5)로 재배선되어 아티스트
    // 단계(200)를 지나지 않는다. 아래 instrumental 분기는 정상 흐름에선 도달 불가지만, 되감기
    // 조합 등 예외 유입 대비 방어로 잔존(삭제 금지).
    const instrumental = musicStore.instrumental;
    const vocalQuestion = lyricsStore.isDuet
      ? '듀엣 곡이네요! 메인 보컬 성별을 선택해주세요.'
      : DIRECTOR_MESSAGES[3];
    if (!artist) {
      console.info('[MusicGeneration] 아티스트 건너뛰기', { instrumental });
      setSelectedArtistId(null); // v3.202(E/F): 되감기로 아티스트→건너뛰기 전환 시 새 값 세팅
      musicStore.setArtistCharacterId(null); // v3.156: 미선택 곡은 기획사명 폴백
      // v3.242(대표 확정): 명시적 스킵 표시 — 발매 시 계정 대표 폴백(v3.241 P0-3) 주입을 차단해
      // v3.156 설계대로 기획사명 폴백으로 내보낸다(단순 미선택 레거시 경로는 대표 폴백 유지).
      musicStore.setArtistExplicitSkip(true);
      setSelectedVocalAge(null); // v3.330 [VocalAge]: 무아티스트는 목소리 나이 질문(230)에서 새로 받는다
      commitExchange(
        { type: 'user', text: '아티스트 없이 진행', step: 200 },
        [{ type: 'director', text: instrumental ? DIRECTOR_MESSAGES[5] : vocalQuestion }],
        instrumental ? 5 : 3
      );
      return;
    }
    if (instrumental) {
      // v3.202(J): 연주곡 — 보컬을 쓰지 않으므로 목소리 연결 여부 무관(게이트 미적용),
      // 아티스트 명의(발매 아티스트명·착장 근거)만 승계하고 보컬 설정 없이 다음으로.
      // (v3.203: 연주곡 체인 재배선으로 도달 불가 — 방어 잔존)
      setSelectedArtistId(artist.character_id);
      musicStore.setArtistCharacterId(artist.character_id || null);
      musicStore.setArtistExplicitSkip(false); // v3.242: 스킵→선택 전환(되감기 포함) 시 해제
      console.info('[MusicGeneration] 아티스트 선택(연주곡 — 목소리 미사용)', { cid: artist.character_id });
      commitExchange(
        { type: 'user', text: `아티스트: ${artist.name || '이름 없음'}`, step: 200 },
        [
          { type: 'director', text: `${artist.name || '아티스트'} 이름으로 연주곡을 준비할게요! 보컬 설정은 없으니 바로 다음으로 갈게요.` },
          { type: 'director', text: DIRECTOR_MESSAGES[5] },
        ],
        5
      );
      return;
    }
    // v3.143(대표): 아티스트 목소리 필수 — 미연결 아티스트는 선택 차단 + 연결 안내.
    // (동일 아티스트 = 동일 목소리 보장. 성별·목소리 질문은 아티스트 선택 시 전부 생략)
    const cloneReady = !!artist.persona_voice_id && artist.persona_status === 'ready';
    const preset = parseVoicePreset(artist.voice_preset);
    // v3.232 K14 [KidsGate]: 어린이는 연결된 내 목소리(클론)를 자동 적용하지 않는다 — 간편 목소리가 있으면 그것으로,
    // 클론만 연결된 아티스트는 선택 안내(성인은 cloneReady 그대로)
    const hasClone = cloneReady && !isRestricted;
    if (isRestricted && cloneReady && !preset) {
      console.info('[KidsGate] voice hidden — 클론 전용 아티스트 선택 차단', { cid: artist.character_id });
      showAlert(
        '간편 목소리가 필요해요',
        `${isChildAccount ? KIDS_TEXT.voiceBlocked : '체험에서는 간편 목소리만 쓸 수 있어요.'}\n${artist.name || '이 아티스트'}에게 간편 목소리를 연결하면 선택할 수 있어요.`
      );
      return;
    }
    if (!hasClone && !preset) {
      console.warn('[MusicGeneration] 목소리 미연결 아티스트 선택 차단', { cid: artist.character_id, status: artist.persona_status });
      // v3.147: 만료(Suno측 사정)면 재학습 안내로 구분
      // v3.241 [VoiceExpired] P0-4 [27]: 만료는 [확인]뿐인 막다른 팝업 대신 행동 다이얼로그로 —
      // [다시 학습하기]=VoiceCloneWizard 이동 / [아티스트 없이 진행]=무아티스트 계속 / [닫기]
      if (artist.persona_status === 'expired') {
        showVoiceExpiredDialog(artist.name, artist.character_id, 'pick', 'expired');
        return;
      }
      showAlert(
        '목소리 연결이 필요해요',
        `${artist.name || '이 아티스트'}에게 아직 연결된 목소리가 없어요.\n내 아티스트 화면에서 간편 목소리 또는 내 목소리를 연결하면 선택할 수 있어요.\n지금까지 진행한 대화는 자동 저장돼요 — 다녀와서 이어서 하면 돼요.`
      );
      return;
    }
    setSelectedArtistId(artist.character_id);
    // v3.156: 선택 아티스트를 store로 승계 — 생성 body character_id → 발매 시 곡 아티스트명·착장 근거
    musicStore.setArtistCharacterId(artist.character_id || null);
    musicStore.setArtistExplicitSkip(false); // v3.242: 스킵→선택 전환(되감기 포함) 시 해제
    console.info('[MusicGeneration] 아티스트 선택', { cid: artist.character_id, hasClone, preset: preset ? `${preset.gender}·${preset.style}` : null });
    if (preset && !hasClone) {
      // v3.143: 간편 목소리 아티스트 — 성별·스타일 프리셋 자동 반영, 보컬/내 목소리 단계 전부 스킵
      setUseVocal(true);
      setSelectedVocalGender(preset.gender);
      setSelectedVocalStyle(preset.style);
      // v3.330 [VocalAge]: 아티스트 나이(자유 입력)를 목소리 나이로 — 해석 불가면 태그 없음
      const artistAge = parseArtistAge(artist.age);
      setSelectedVocalAge(artistAge);
      console.info('[MusicGeneration] [VocalAge] 아티스트 나이 반영', { cid: artist.character_id, raw: artist.age, age: artistAge });
      setArtistVoiceApplied(true);
      commitExchange(
        { type: 'user', text: `아티스트: ${artist.name || '이름 없음'}`, step: 200 },
        [
          { type: 'director', text: `${artist.name || '아티스트'}의 간편 목소리(${preset.gender} · ${preset.style})를 자동으로 반영할게요! 보컬 설정은 건너뛰고 다음으로 갈게요.` },
          { type: 'director', text: DIRECTOR_MESSAGES[5] },
        ],
        5
      );
      return;
    }
    if (hasClone) {
      // 목소리 자동 반영 — 보컬 성별/스타일·내 목소리(step 12) 단계 스킵
      setSelectedPersonaId(artist.persona_voice_id);
      setPersonaModel('voice');
      setPersonaModelOn(true);
      personaDefaultAppliedRef.current = true;
      setArtistVoiceApplied(true);
      commitExchange(
        { type: 'user', text: `아티스트: ${artist.name || '이름 없음'}`, step: 200 },
        [
          { type: 'director', text: `${artist.name || '아티스트'}의 목소리를 자동으로 반영할게요! 보컬 설정은 건너뛰고 다음으로 갈게요.` },
          { type: 'director', text: DIRECTOR_MESSAGES[5] },
        ],
        5
      );
    }
    // v3.143: 목소리 미연결 아티스트는 위에서 선택 차단 — 성별 추정 폴백(v3.137) 제거
  };

  // v3.241 [VoiceExpired]: 이번 생성에서 아티스트·클론 목소리 선택 해제 — 만료 다이얼로그의
  // '아티스트 없이 진행'용. store는 동기 반영(artistCharacterId), React state는 다음 렌더 반영이라
  // 즉시 이어지는 생성은 proceedGenerate의 skipArtistVoice 오버라이드가 확정 제외를 담당한다.
  const clearArtistVoiceSelection = () => {
    setSelectedArtistId(null);
    setArtistVoiceApplied(false);
    setSelectedPersonaId(null);
    setPersonaModelOn(false);
    musicStore.setArtistCharacterId(null); // v3.156: 미선택 곡은 기획사명 폴백
    // v3.242: 유일 호출처가 만료 다이얼로그 '아티스트 없이 진행'(generate 컨텍스트) — 명시적 스킵
    // 확정. 발매 대표 폴백을 차단해 무캐릭터(기획사명) 발매로 잇는다(handleArtistPick(null)과 동일 계약).
    musicStore.setArtistExplicitSkip(true);
  };

  // v3.241 [VoiceExpired] P0-4 [27]: 만료 팝업 막다른 길 제거 — 단일 다이얼로그(중복 표시 없음,
  // v3.232 이중 팝업 금지 유지). pick=아티스트 선택 시 차단, generate=생성 직전 차단(선택 당시
  // ready였던 목소리가 이후 만료된 경우 — 서버 400 반복 사전 차단). 재학습 ⭐ 비용 문구 유지.
  // v3.254: artistCharacterId — '다시 학습하기'가 위저드에 넘겨 학습 완료 시 자동 연결·복귀에 쓴다.
  const showVoiceExpiredDialog = (
    artistName: string | null,
    artistCharacterId: string | null,
    context: 'pick' | 'generate',
    reason: 'expired' | 'unavailable'
  ) => {
    const who = artistName || '이 아티스트';
    showAlert(
      reason === 'expired' ? '목소리가 만료됐어요' : '목소리 연결이 필요해요',
      reason === 'expired'
        ? `${who}에 연결된 목소리가 만료됐어요. 보관함의 샘플로 다시 학습해서 연결해주세요 — 파일을 다시 올릴 필요는 없어요. (재학습 ⭐${getPointCostSync('voice_clone')})\n지금까지 진행한 대화는 자동 저장돼요.`
        : `${who}에 연결된 목소리를 지금 사용할 수 없어요. 다시 학습해서 연결하거나, 아티스트 없이 진행할 수 있어요. (재학습 ⭐${getPointCostSync('voice_clone')})\n지금까지 진행한 대화는 자동 저장돼요 — 다녀와서 이어서 하면 돼요.`,
      [
        {
          text: '닫기',
          style: 'cancel',
          onPress: () => {
            if (__DEV__) console.info(`[VoiceExpired] dialog action=close ctx=${context}`);
          },
        },
        {
          text: '아티스트 없이 진행',
          onPress: () => {
            if (__DEV__) console.info(`[VoiceExpired] dialog action=skip ctx=${context}`);
            if (context === 'pick') {
              handleArtistPick(null); // 기존 스킵 선택지와 동일 경로(대화 진행 포함)
              return;
            }
            clearArtistVoiceSelection();
            void confirmThenProceed('button', { skipArtistVoice: true });
          },
        },
        {
          text: '다시 학습하기',
          onPress: () => {
            if (__DEV__) console.info(`[VoiceExpired] dialog action=retrain ctx=${context}`);
            // 재학습 = 새 클론 학습(만료 클론 재개 불가).
            // v3.254: returnTo/artistCharacterId 전달 — 학습 완료 시 위저드가 새 클론을 이
            // 아티스트에 자동 연결(patchArtist)하고 이 화면으로 goBack 복귀한다(navigate라
            // 이 화면이 스택에 보존 — 복귀 focus에서 아티스트 목록·전송 목소리 갱신).
            navigation.navigate(
              'VoiceCloneWizard' as any,
              { returnTo: 'compose', artistCharacterId: artistCharacterId ?? undefined } as any
            );
          },
        },
      ]
    );
  };

  // v3.202(G): 아티스트 0명 CTA — 앱 내 다이얼로그(showAlert 규칙)로 아티스트 디렉터 안내.
  // '이동'은 같은 StudioStack에 Dialogue(artist)를 push하는 방식 — MusicGeneration이 스택에
  // 남아 작곡 대화 상태(chatHistory/step=200)가 그대로 보존되고, 뒤로가기로 돌아오면
  // useFocusEffect(step 200)의 refreshArtists가 새 아티스트를 반영해 이어서 진행된다.
  const handleNoArtistCta = () => {
    console.info('[MusicGeneration] 아티스트 0명 — 디렉터 이동 안내');
    showAlert('아티스트가 아직 없어요', '아티스트 디렉터에게 먼저 만들어달라고 할까요?', [
      { text: '취소', style: 'cancel' },
      {
        text: '이동',
        onPress: () =>
          navigation.navigate('Dialogue' as any, {
            directorType: 'artist',
            directorName: '아티스트 디렉터', // MapScreen DIRECTOR_NAMES.artist와 동일 값
            directorRole: '아티스트 캐릭터를 생성하고 관리합니다',
            directorY: 340, // MapScreen DIRECTORS artist 좌표(대화 배경 연출용)
          }),
      },
    ]);
  };

  // v3.139: 성별 선택지의 '내 목소리로 만들기' 진입 → 클론 선택(step 210)
  const handleMyVoiceEntry = () => {
    if (isRestrictedNow()) {
      // v3.232 K14: 어린이는 내 목소리 선택지 숨김 — 방어
      console.info('[KidsGate] voice hidden — 내 목소리 진입 차단', { guest: isGuestNow() });
      if (isGuestNow()) {
        // v3.277 [GuestCompose]: 게스트 — 어린이 안내 대신 가입 안내(버튼은 숨김 — 방어 경로)
        showAlert('가입하면 쓸 수 있어요', '내 목소리로 만들기는 가입 후 이용할 수 있어요.', [
          { text: '닫기', style: 'cancel' },
          { text: '가입하기', onPress: () => openLoginModal({ reason: 'guest_compose_my_voice' }) },
        ]);
        return;
      }
      showAlert(KIDS_TEXT.restrictedTitle, KIDS_TEXT.voiceBlocked);
      return;
    }
    console.info('[MusicGeneration] 내 목소리 진입 (step 210)');
    fetchClones();
    if (rewindRef.current) {
      // v3.202(E/F): 되감기 중 전환 답변 — 커밋(치환)은 목소리 확정(handleMyVoicePick) 시 1회만
      setStep(210);
      return;
    }
    commitExchange(
      { type: 'user', text: '내 목소리', step: 220 },
      [{ type: 'director', text: '어떤 목소리로 노래할까요? 만들어둔 목소리를 골라주세요!' }],
      210
    );
  };

  const handleMyVoicePick = (clone: any) => {
    if (!clone?.voice_id || isRestrictedNow()) return; // v3.232 K14: 어린이 방어
    console.info('[MusicGeneration] 내 목소리 선택', { name: clone.voice_name });
    setSelectedPersonaId(clone.voice_id);
    setPersonaModel('voice');
    setPersonaModelOn(true);
    personaDefaultAppliedRef.current = true;
    setArtistVoiceApplied(true); // step 12 자동 통과 재사용
    commitExchange(
      { type: 'user', text: `내 목소리: ${clone.voice_name || '선택한 목소리'}`, step: 210 },
      [
        { type: 'director', text: `${clone.voice_name || '내 목소리'}(으)로 노래할게요! 보컬 설정은 건너뛰고 다음으로 갈게요.` },
        { type: 'director', text: DIRECTOR_MESSAGES[5] },
      ],
      5
    );
  };

  // v3.143: 내 목소리 목록에서 돌아가면 목소리 방식 질문(step 220)으로 복귀
  const handleMyVoiceBack = () => {
    if (rewindRef.current) {
      // v3.202(E/F): 되감기 중 전환 답변 — 커밋 없이 방식 질문으로만 복귀
      setStep(220);
      return;
    }
    commitExchange(
      { type: 'user', text: '돌아가기', step: 210 },
      [{ type: 'director', text: voiceModePrompt }],
      220
    );
  };

  // Step 3: Vocal select (메인 보컬) — v3.143: 성별 다음은 목소리 방식 질문(step 220)
  // v3.207(⑧): Instrumental(연주곡) 선택 분기 제거 — 선택지가 남성/여성 2개뿐이라 도달 불가.
  // 연주곡은 ComposeLyricsPickScreen '가사 없이 만들기' 카드(setInstrumental) 경로만 사용.
  const handleVocalSelect = (vocal: string) => {
    // v3.202(J): 되감기로 Instrumental → 성별 재선택 시 연주곡 해제(새 값 세팅) — v3.207에도 유지
    if (musicStore.instrumental) {
      musicStore.setInstrumental(false);
      // v3.203: 연주곡 전용 곡 길이도 함께 해제 — 일반곡에 duration이 실리는 끈적 방지
      musicStore.setDurationSec(null);
      console.info('[MusicGeneration] 연주곡 해제(성별 재선택) — durationSec 초기화');
    }
    setUseVocal(true);
    setSelectedVocalGender(vocal);
    commitExchange(
      { type: 'user', text: lyricsStore.isDuet ? `메인 보컬: ${vocal}` : vocal, step: 3 },
      [{ type: 'director', text: voiceModePrompt }],
      220
    );
  };

  // v3.143: step 220 — 목소리 방식 선택 (아티스트 없이 작곡할 때 필수)
  const handleVoiceModeQuick = () => {
    console.info('[MusicGeneration] 목소리 방식: 간편 목소리');
    setArtistVoiceApplied(true); // 목소리 결정 완료 — step 12 자동 통과
    // v3.202(E/F): "새 값 세팅" — 되감기로 내 목소리→간편 목소리 전환 시 페르소나 해제
    setPersonaModelOn(false);
    setSelectedPersonaId(null);
    if (rewindRef.current) {
      // v3.202(E/F): 되감기 중 전환 답변 — 보컬 스타일(step 4)까지 받은 뒤 1회 커밋
      setStep(4);
      return;
    }
    commitExchange(
      { type: 'user', text: '간편 목소리', step: 220 },
      [{ type: 'director', text: DIRECTOR_MESSAGES[4] }],
      4
    );
  };

  // Step 4: Vocal style select (메인 보컬 스타일)
  const handleVocalStyleSelect = (style: string) => {
    setSelectedVocalStyle(style);
    if (lyricsStore.isDuet) {
      // 듀엣: 메인 스타일 선택 후 서브 보컬 질문
      commitExchange(
        { type: 'user', text: `메인 보컬 스타일: ${style}`, step: 4 },
        [{ type: 'director', text: '서브 보컬 성별을 선택해주세요!' }],
        100 // 서브 보컬 성별 선택 임시 step
      );
    } else {
      // v3.330 [VocalAge]: 보컬 스타일 다음 = 목소리 나이(230) → 참고 곡(5)
      commitExchange(
        { type: 'user', text: style, step: 4 },
        [{ type: 'director', text: VOICE_AGE_QUESTION }],
        230
      );
    }
  };

  // 듀엣 서브 보컬 성별 선택
  const handleSubVocalSelect = (vocal: string) => {
    setSubVocalGender(vocal);
    commitExchange(
      { type: 'user', text: `서브 보컬: ${vocal}`, step: 100 },
      [{ type: 'director', text: '서브 보컬 스타일을 선택해주세요!' }],
      101 // 서브 보컬 스타일 선택 임시 step
    );
  };

  // 듀엣 서브 보컬 스타일 선택
  const handleSubVocalStyleSelect = (style: string) => {
    setSubVocalStyle(style);
    // v3.330 [VocalAge]: 듀엣도 서브 스타일 다음 = 목소리 나이(230)
    commitExchange(
      { type: 'user', text: `서브 스타일: ${style}`, step: 101 },
      [{ type: 'director', text: VOICE_AGE_QUESTION }],
      230
    );
  };

  // v3.330 [VocalAge]: step 230 — 목소리 나이 선택 → 참고 곡(5)
  const handleVoiceAgeSelect = (label: string) => {
    const age = voiceAgeFromLabel(label);
    setSelectedVocalAge(age);
    console.info('[MusicGeneration] [VocalAge] 목소리 나이 선택', { label, age });
    advanceStep(label, 5);
  };

  // Step 5: Reference artist/song
  const handleRefStyleConfirm = () => {
    advanceStep(refStyle.trim() ? refStyle.trim() : '건너뛰기', 6);
  };

  // Step 6~11: 세밀 설정 각 단계별 핸들러 (Switch 대신 "적용"/"건너뛰기" 2-버튼)
  const handleNegativeConfirm = (apply: boolean) => {
    setNegativeTagsOn(apply && !!negativeTags.trim());
    advanceStep(apply && negativeTags.trim() ? `제외: ${negativeTags.trim()}` : '건너뛰기', 7);
  };
  const handleStyleWeightConfirm = (apply: boolean) => {
    setStyleWeightOn(apply);
    advanceStep(apply ? `자유도 ${styleWeight.toFixed(1)}` : '자동으로 맡길게요', 8);
  };
  const handleWeirdnessConfirm = (apply: boolean) => {
    setWeirdnessOn(apply);
    // v3.229 V1: "참고 음원의 세기"(step 9)는 참고 음원을 실제로 올렸을 때만 묻는다.
    // 없으면 8 → 10(BPM) 직행 + audio_weight 미전송(서버 기본에 맡김). 스텝 번호 체계는 불변.
    const hasReference = !!useMusicStore.getState().referenceFile;
    if (!hasReference) {
      setAudioWeightOn(false);
      console.info('[MusicGeneration] V1 참고음 세기 생략(참고 음원 없음) — 8 → 10');
    }
    advanceStep(
      apply
        ? weirdness < 0.4
          ? '대중적으로 갈게요'
          : weirdness > 0.6
            ? '실험적으로 갈게요'
            : '반반 섞을게요'
        : '자동으로 맡길게요',
      hasReference ? 9 : 10
    );
  };
  const handleAudioWeightConfirm = (apply: boolean) => {
    setAudioWeightOn(apply);
    advanceStep(apply ? `참고음 세기 ${audioWeight.toFixed(1)}` : '자동으로 맡길게요', 10);
  };
  const handleBpmConfirm = (apply: boolean) => {
    setBpmOn(apply);
    // v3.203: 연주곡은 키(11)·내 목소리(12) 스킵 — BPM이 5문항 체인의 마지막 질문(완료 13 직행)
    if (musicStore.instrumental) console.info('[MusicGeneration] 연주곡 — BPM 확정 후 완료(13)로');
    advanceStep(apply ? `BPM ${Math.round(bpmValue)}` : '자동 템포', musicStore.instrumental ? 13 : 11);
  };
  // v3.78: 내 목소리 확정 — v3.102: 후보는 클론(ready)만, 적용 방식은 'voice' 고정
  const handlePersonaConfirm = (apply: boolean) => {
    const usePersona = apply && !!selectedPersonaId;
    setPersonaModelOn(usePersona);
    if (usePersona) {
      const c = readyClones.find((x) => x.voice_id === selectedPersonaId);
      const name = c?.voice_name;
      setPersonaModel('voice'); // 클론은 voice_persona 고정
      console.log('[MusicGeneration] 내 목소리 적용:', selectedPersonaId, name, 'voice(클론)');
      advanceStep(`내 목소리: ${name || '선택한 목소리'} (목소리까지)`, 13);
    } else {
      advanceStep('건너뛰기', 13);
    }
  };

  const handleKeyConfirm = (apply: boolean) => {
    setMusicalKeyOn(apply && !!musicalKey);
    // v3.202(J): 연주곡은 내 목소리(step 12) 스킵 — 바로 완료(13). 스텝 번호 체계는 유지.
    // v3.232 K14: 어린이는 내 목소리(step 12)를 쓰지 않는다 — 연주곡과 같은 방식으로 완료(13) 직행
    advanceStep(apply && musicalKey ? `키: ${musicalKey}` : '자동 키', musicStore.instrumental || isRestricted ? 13 : 12);
  };
  // 참고: handlePersonaConfirm은 위에 정의됨 (case 12에서 호출)

  // v3.91: 선택 단계에서 참고 음악 길이 판독 — 백엔드 upload-reference 제한(480초=8분)을 선반영.
  // 판독 실패(null)면 통과시키고 서버 검증(400)에 위임한다.
  const probeAudioDurationSec = async (uri: string): Promise<number | null> => {
    try {
      const { sound, status } = await Audio.Sound.createAsync({ uri }, { shouldPlay: false });
      const durationMillis = status.isLoaded ? status.durationMillis : undefined;
      try { await sound.unloadAsync(); } catch {}
      return typeof durationMillis === 'number' && isFinite(durationMillis)
        ? durationMillis / 1000
        : null;
    } catch {
      return null;
    }
  };

  // Step 6: Reference - file upload
  const handlePickReference = async () => {
    if (isRestrictedNow()) return; // v3.232 K14: 어린이 — 버튼 숨김(방어)
    try {
      const result = await DocumentPicker.getDocumentAsync({ type: 'audio/*' });
      if (!result.canceled && result.assets && result.assets.length > 0) {
        const file = result.assets[0];
        // v3.91: 8분(480초) 초과는 선택 단계에서 거부 (backend generate.py MAX_REFERENCE_DURATION=480)
        const durationSec = await probeAudioDurationSec(file.uri);
        if (durationSec != null && durationSec > 480) {
          console.log('[MusicGeneration] 참고 음악 길이 초과 거부:', Math.round(durationSec), '초');
          showAlert('참고 음악', '참고 음악은 최대 8분(480초)까지 사용할 수 있어요. 더 짧은 파일을 선택해주세요.');
          return;
        }
        musicStore.setReferenceFile(file.uri, file.name);
        // v3.203: 연주곡은 세부 스타일 질문(6~9: 제외/자유도/대중·실험/참고음 세기) 스킵 — BPM(10) 직행
        if (musicStore.instrumental) console.info('[MusicGeneration] 연주곡 — 참고 업로드 후 BPM(10) 직행');
        advanceStep(`파일 업로드: ${file.name}`, musicStore.instrumental ? 10 : 6);
      }
    } catch {
      showAlert('오류', '파일 선택에 실패했습니다.');
    }
  };

  // Step 6: Reference - recording
  const handleStartRecording = async () => {
    if (!(await ensureVoiceAiConsent('MusicGeneration.referenceRecord'))) return; // v3.334 [VoiceConsent]
    try {
      const permission = await Audio.requestPermissionsAsync();
      if (!permission.granted) {
        showAlert('권한 필요', '녹음을 위해 마이크 권한이 필요합니다.');
        return;
      }
      await pauseGlobalPlaybackFor('reference-record'); // v3.392: 노래가 녹음에 섞이지 않게
      await Audio.setAudioModeAsync({
        allowsRecordingIOS: true,
        playsInSilentModeIOS: true,
      });
      const { recording } = await Audio.Recording.createAsync(
        Audio.RecordingOptionsPresets.HIGH_QUALITY
      );
      recordingRef.current = recording;
      setIsRecording(true);
      setRecordingDuration(0);
      timerRef.current = setInterval(() => {
        setRecordingDuration((prev) => prev + 1);
      }, 1000);
    } catch {
      showAlert('오류', '녹음을 시작할 수 없습니다.');
    }
  };

  const handleStopRecording = async () => {
    if (!recordingRef.current) return;
    try {
      if (timerRef.current) clearInterval(timerRef.current);
      setIsRecording(false);
      await recordingRef.current.stopAndUnloadAsync();
      await restorePlaybackAudioModeAfterRecording(); // v3.392: 백그라운드·무음 모드 재생 설정까지 복원(웹은 종전 그대로)
      const uri = recordingRef.current.getURI();
      recordingRef.current = null;
      if (uri) {
        // v3.91: 녹음도 백엔드 참고 음악 제한(480초=8분)을 선택 단계에서 선반영
        if (recordingDuration > 480) {
          showAlert('참고 음악', '참고 음악은 최대 8분(480초)까지 사용할 수 있어요. 더 짧게 녹음해주세요.');
          return;
        }
        const fileName = `녹음_${new Date().toLocaleTimeString()}.m4a`;
        musicStore.setReferenceFile(uri, fileName);
        advanceStep(`녹음 완료: ${fileName}`, 9);
      }
    } catch {
      showAlert('오류', '녹음 저장에 실패했습니다.');
    }
  };

  const handleSkipReference = () => {
    advanceStep('건너뛰기', 9);
  };

  // v3.276 [RefLink]: Step 5 — 유튜브 링크 참조(메타데이터 전용). 대표 결정: 음원은 다운로드하지
  // 않는다(약관·저작권). 서버가 oEmbed 제목·채널명에서 뽑은 스타일 힌트만 저장 → 생성 직전
  // reference_style 에 병합(mergeReferenceStyle). 파일 업로드와 상호 배타(store setter가 보장).
  // 참고음 세기(step 9)는 파일 전용 — 링크만 있으면 hasReferenceFile=false라 기존 V1 로직대로 스킵.
  const handleSubmitReferenceLink = async () => {
    if (isRestrictedNow()) return; // 어린이 — 버튼 숨김(방어)
    if (refLinkLoading) return;
    const url = refLinkInput.trim();
    if (!url) {
      showAlert('유튜브 링크', '참고할 유튜브 영상 링크를 붙여넣어 주세요.');
      return;
    }
    setRefLinkLoading(true);
    try {
      const r = await lookupReferenceLink(url);
      const link: ReferenceLink = {
        url,
        title: (r.title || '').trim(),
        author: (r.author || '').trim(),
        genre: r.genre || null,
        mood: r.mood || null,
        tempoHint: r.tempo_hint || null,
        styleText: (r.style_text || '').trim(),
      };
      musicStore.setReferenceLink(link); // 파일 업로드 선택은 비워진다(상호 배타)
      setRefLinkOpen(false);
      setRefLinkInput('');
      const weak = !link.styleText && !link.genre && !link.mood;
      console.info('[MusicGeneration] [RefLink] 링크 참조 확정', {
        titleLen: link.title.length, genre: link.genre, mood: link.mood,
        styleLen: link.styleText.length, fallback: !!r.fallback,
      });
      const nextStep = musicStore.instrumental ? 10 : 6;
      if (musicStore.instrumental) console.info('[MusicGeneration] 연주곡 — 링크 참조 후 BPM(10) 직행');
      const label = `'${link.title}'${link.author ? ` (${link.author})` : ''}`;
      const notice =
        `${label} 정보를 참고할게요 — 음원은 가져오지 않고 곡 정보만 참고해요.` +
        (weak ? ' 다만 이 영상은 곡 정보만으로 스타일을 읽기 어려워서 반영이 약할 수 있어요.' : '');
      const nextQuestion =
        nextStep >= DIRECTOR_MESSAGES.length ? '' : DIRECTOR_MESSAGES[nextStep];
      // 안내+다음 질문을 한 버블로 — 되감기(비파괴 치환)가 에코 1개 기준으로 정확히 맞물리게
      commitExchange(
        { type: 'user', text: `유튜브 링크: ${link.title}`, step },
        [{ type: 'director', text: nextQuestion ? `${notice}\n\n${nextQuestion}` : notice }],
        nextStep
      );
    } catch (err: any) {
      const status = err?.response?.status;
      console.warn('[MusicGeneration] [RefLink] 링크 조회 실패', { status });
      const msg =
        status === 400
          ? '유튜브 영상 링크만 사용할 수 있어요. 링크를 다시 확인해주세요.'
          : status === 404
            ? '영상 정보를 찾을 수 없어요. 공개된 영상 링크인지 확인해주세요.'
            : status === 429
              ? '잠시 후 다시 시도해주세요.'
              : '영상 정보를 불러오지 못했어요. 잠시 후 다시 시도해주세요.';
      showAlert('유튜브 링크', msg);
    } finally {
      setRefLinkLoading(false);
    }
  };

  const formatDuration = (sec: number) => {
    const m = Math.floor(sec / 60).toString().padStart(2, '0');
    const s = (sec % 60).toString().padStart(2, '0');
    return `${m}:${s}`;
  };

  // v3.241 [VoiceExpired]: 생성 옵션 — 만료 다이얼로그 '아티스트 없이 진행'이 React state 반영
  // (다음 렌더)을 기다리지 않고 이번 생성에서 클론 목소리를 확정 제외하기 위한 오버라이드.
  type ProceedOpts = { skipArtistVoice?: boolean };

  // Final generate — 실제 시작 처리 (v3.94: 피로 게이트 통과 후에만 호출)
  const proceedGenerate = (opts?: ProceedOpts) => {
    // v3.202(J): 연주곡 처리 —
    //  · 가사 없이 진입(카드)한 곡은 잔존 드래프트(editedLyrics 초기값)가 실리지 않게 공백 고정.
    //    가사 버전 커밋(v3.200)은 빈 가사라 musicService에서 자연 스킵된다.
    //  · Instrumental 선택 곡(가사 유지)은 보컬/페르소나 파라미터만 전부 비운다.
    const instrumental = musicStore.instrumental;
    musicStore.setLyrics(instrumentalEntryRef.current ? '' : editedLyrics.trim());
    // v3.276 [RefLink]: 링크 참조 — 어린이는 제외(방어). 장르·분위기가 사용자 미지정일 때만
    // 링크 힌트로 선답(기존 선택지 목록과 정확히 일치할 때만 — 서버도 같은 어휘로 정규화).
    const refLink = isRestrictedNow() ? null : useMusicStore.getState().referenceLink;
    const userGenre = lyricsStore.genre || selectedGenre;
    const userMood = lyricsStore.mood || selectedMood;
    const linkGenre = !userGenre && refLink?.genre && GENRE_OPTIONS.includes(refLink.genre) ? refLink.genre : '';
    const linkMood = !userMood && refLink?.mood && MOOD_OPTIONS.includes(refLink.mood) ? refLink.mood : '';
    if (linkGenre || linkMood) {
      console.info('[MusicGeneration] [RefLink] 장르/분위기 미지정 — 링크 힌트로 선답', { linkGenre, linkMood });
    }
    musicStore.setGenre(userGenre || linkGenre);
    musicStore.setMood(userMood || linkMood);
    musicStore.setTempo(lyricsStore.tempo || musicStore.tempo || '보통');
    musicStore.setVocal(instrumental ? '' : (selectedVocalGender || ''));
    musicStore.setVocalStyle(instrumental ? '' : selectedVocalStyle);
    musicStore.setStyle(lyricsStore.style || '');
    // v3.276 [RefLink]: 기존 참고 스타일 뒤에 링크 스타일 문장을 ". "로 병합(실명 미포함)
    const mergedRefStyle = mergeReferenceStyle(refStyle.trim(), refLink, bpmOn);
    if (refLink) {
      console.info('[MusicGeneration] [RefLink] reference_style 병합', {
        baseLen: refStyle.trim().length, mergedLen: mergedRefStyle.length,
      });
    }
    musicStore.setReferenceStyle(mergedRefStyle);
    musicStore.setBpm(bpmOn ? String(bpmValue) : '');
    musicStore.setMusicalKey(musicalKeyOn ? musicalKey : '');
    musicStore.setNegativeTags(negativeTagsOn ? negativeTags.trim() : '');
    // v3.91: 참고음 세기(audio_weight) — "적용"을 골랐을 때만 body에 실림(자동=null)
    // v3.229 V1: 참고 음원이 없으면 세기 값이 목소리 비중으로 새지 않도록 항상 미전송(null)
    // v3.232 K14 [KidsGate]: 어린이 — 참고 음원(업로드)·내 목소리(voice_persona)는 서버가 거부 → 생성 직전 제외(방어)
    const kidsNow = isRestrictedNow();
    if (kidsNow && useMusicStore.getState().referenceFile) {
      console.info('[KidsGate] voice hidden — 생성 직전 참고 음원 제외');
      musicStore.setReferenceFile(null, null);
    }
    if (kidsNow && useMusicStore.getState().referenceLink) {
      console.info('[KidsGate] [RefLink] 생성 직전 링크 참조 제외');
      musicStore.clearReferenceLink();
    }
    const hasReferenceAtGen = !!useMusicStore.getState().referenceFile;
    if (audioWeightOn && !hasReferenceAtGen) {
      console.info('[MusicGeneration] V1 audio_weight 미전송(참고 음원 없음)', { audioWeight });
    }
    musicStore.setAudioWeight(audioWeightOn && hasReferenceAtGen ? audioWeight : null);
    // v3.241 [VoiceExpired]: skipArtistVoice — 만료 목소리 제외 생성(클로저 state가 아직 이전
    // 값이어도 persona 미전송 확정 — 400 재발 차단)
    const personaOn = personaModelOn && !opts?.skipArtistVoice;
    musicStore.setPersonaModel(!instrumental && personaOn && personaModel ? personaModel : '');
    musicStore.setPersonaId(!instrumental && personaOn && selectedPersonaId ? selectedPersonaId : null);
    if (kidsNow && (personaModelOn || selectedPersonaId)) {
      console.info('[KidsGate] voice hidden — 생성 직전 내 목소리 제외');
      musicStore.setPersonaModel('');
      musicStore.setPersonaId(null);
    }
    musicStore.setSubVocal(instrumental ? '' : subVocalGender);
    musicStore.setSubVocalStyle(instrumental ? '' : subVocalStyle);
    // v3.330 [VocalAge]: 목소리 나이 — 연주곡·내 목소리(클론)는 제외(그 목소리 그대로)
    const ageOn = !instrumental && !(personaOn && selectedPersonaId && !kidsNow);
    musicStore.setVocalAge(ageOn ? selectedVocalAge : null);
    // v3.203: 곡 길이(duration)는 연주곡 전용(step 310) — 일반곡은 명시적으로 비워
    // 직전 연주곡 흐름의 값이 body.duration으로 새는 끈적 상태를 차단.
    if (!instrumental) musicStore.setDurationSec(null);
    setChatHistory((prev) => [
      ...prev,
      { type: 'director', text: '작곡을 시작할게요! 곧 결과를 보여드릴게요.' },
    ]);
    // v3.134(대표): 작곡 중 수정한 제목/가사를 가사 DB(자산)에 동기화 — 출처가 내 자산일 때만.
    // best-effort(실패해도 작곡 진행 무영향), track_/로컬 출처는 대상 아님.
    const src = musicStore.lyricsSource;
    if (!isGuestNow() && src?.lyrics_id && src.is_mine !== false && isLyricsAssetId(src.lyrics_id)) {
      const syncTitle = (editedTitle || lyricsStore.generatedTitle || '').trim();
      const syncLyrics = editedLyrics.trim();
      console.info('[MusicGeneration] 가사 자산 동기화 PATCH', { lyricsId: src.lyrics_id, titleLen: syncTitle.length, lyricsLen: syncLyrics.length });
      patchLyricsAsset(src.lyrics_id, {
        ...(syncTitle ? { title: syncTitle } : {}),
        ...(syncLyrics ? { content: syncLyrics } : {}),
      }).catch((err: any) => {
        console.error('[MusicGeneration] 가사 자산 동기화 실패(작곡은 계속)', { status: err?.response?.status });
      });
    }
    // v3.107: 대기열 타이머 폐지 — 요청 즉시 MusicLoading으로 직행(폴링·진행 표시는 그쪽이 보유).
    // 재요청 제한은 피로도(서버 429 게이트 + 위 fatigueRemainSec 게이트)가 담당한다.
    // v3.277 [GuestCompose]: 게스트는 guest 플래그로 — MusicLoading 이 게스트 엔드포인트·폴링을 쓴다
    const guest = isGuestNow();
    console.log('[MusicGeneration] 작곡 생성 시작 — MusicLoading 직행', { guest });
    navigation.navigate('MusicLoading' as any, guest ? { guest: true } : undefined);
  };

  // v3.94: 생성 버튼 — 디렉터 쿨다운 중이면 앱 내 다이얼로그(남은 시간 + ⭐스킵/광고권/취소)로 게이트.
  // 서버도 POST /generate/(start_music_gen=true)에서 429로 게이트하므로(과금 전 — generate.py:444)
  // 레이스는 MusicLoadingScreen의 429 분기가 처리한다.
  // v3.230 A5-2/A5-4: 작곡 ⭐ 차감 직전 확인 1회 — 순서: 진행 중 차단(guardGeneration) → 휴식 게이트 → 확인.
  // 휴식 단축 해제(onCleared)도 이 확인을 거친다(확인 없는 자동 생성 연쇄 금지).
  const composeConfirmingRef = useRef(false);
  const confirmThenProceed = async (via: 'button' | 'fatigue-chain', opts?: ProceedOpts) => {
    if (composeConfirmingRef.current) return;
    composeConfirmingRef.current = true;
    try {
      // v3.241 [VoiceExpired] P0-4: ⭐ 확인·요청 전에 만료 목소리 차단 — 서버 400 루프 사전 차단.
      // 차단 시 다이얼로그만 띄우고 종료(중복 팝업 없음 — v3.232 이중 팝업 금지 유지).
      if (!opts?.skipArtistVoice && !(await ensureArtistVoiceUsable())) return;
      const ok = await confirmStarSpend({ source: 'MusicGeneration', costKey: 'compose', action: '곡 만들기' });
      console.info('[MusicGeneration] ⭐ 확인 결과', { via, ok });
      if (ok) proceedGenerate(opts);
    } finally {
      composeConfirmingRef.current = false;
    }
  };

  // v3.241 [VoiceExpired] P0-4 [27]: 생성 직전 아티스트 목소리 유효성 확인 — 선택 당시 ready였던
  // 클론이 이후 만료(수명 2h)되면 서버가 400을 반복하므로 요청 전에 최신 상태로 판정해 차단한다.
  // 아티스트 경유 클론을 실제로 보낼 때만 검사(간편 프리셋·연주곡·무아티스트·어린이 제외).
  // 조회 실패 시에는 통과 — 서버 판정에 위임(생성을 막는 오탐 금지).
  const ensureArtistVoiceUsable = async (): Promise<boolean> => {
    const cid = useMusicStore.getState().artistCharacterId;
    if (!cid || musicStore.instrumental || isRestrictedNow()) return true;
    if (!personaModelOn || !selectedPersonaId) return true; // 클론 목소리 미전송 경로
    let artist: ServerArtist | null = null;
    try {
      artist = await getArtist(cid);
    } catch (err: any) {
      console.error('[MusicGeneration] 생성 전 아티스트 조회 실패 — 서버 판정에 위임', { status: err?.response?.status });
      return true;
    }
    // 보낼 페르소나가 이 아티스트의 목소리일 때만 아티스트 상태로 판정(별도 내 목소리 선택은 통과)
    const usingArtistVoice = artistVoiceApplied || artist.persona_voice_id === selectedPersonaId;
    if (!usingArtistVoice) return true;
    const reason = artistVoiceBlockReason(artist);
    if (!reason) return true;
    console.warn(`[VoiceExpired] generate blocked cid=${cid}`, { status: artist.persona_status });
    showVoiceExpiredDialog(artist.name, cid, 'generate', reason);
    return false;
  };

  // v3.277 [GuestCompose]: 게스트 생성 — 별 차감 확인·피로 게이트·진행 중 추적기 없음(무과금 체험 1회).
  // 체험을 이미 쓴 기기면 로그인 유도(서버 429 가 최종 방어).
  const guestGeneratingRef = useRef(false);
  const handleGuestGenerate = async () => {
    if (guestGeneratingRef.current) return;
    guestGeneratingRef.current = true;
    try {
      if (await isGuestComposeUsed()) {
        console.info('[GuestCompose] 작곡 체험 사용 완료 — 로그인 유도');
        const t = guestComposeDenyText('guest_trial_used');
        showAlert(t.title, t.body, [
          { text: '닫기', style: 'cancel' },
          { text: '가입하고 계속', onPress: () => openLoginModal({ reason: 'guest_compose_used' }) },
        ]);
        return;
      }
      proceedGenerate();
    } finally {
      guestGeneratingRef.current = false;
    }
  };

  const handleGenerate = () => {
    if (isGuestNow()) {
      void handleGuestGenerate();
      return;
    }
    // v3.228 W1: 사용자당 진행 중 1곡(결정 4) — 과금·피로 게이트보다 먼저. 미확인 완성본은 막지 않음.
    if (guardGeneration('music', { navigation, where: 'MusicGeneration' })) return;
    if (fatigueRemainSec > 0) {
      console.log('[MusicGeneration] [fatigue] 게이트 — 남은', fatigueRemainSec, '초');
      showFatigueCooldownDialog({
        status: fatigue,
        remainingSec: fatigueRemainSec,
        onStatusUpdate: applyFatigueStatus,
        onCleared: () => { void confirmThenProceed('fatigue-chain'); },
      });
      return;
    }
    void confirmThenProceed('button');
  };

  const isComplete = step >= DIRECTOR_MESSAGES.length && step < 100;

  // Render the current step's input area
  const renderInputArea = () => {
    if (isComplete) {
      return (
        <View style={inputAreaStyle}>
          <TouchableOpacity style={styles.generateButton} onPress={handleGenerate}>
            <AppText style={styles.generateButtonText}>음악 생성 시작</AppText>
          </TouchableOpacity>
        </View>
      );
    }

    switch (step) {
      case 0:
        // Title editing
        return (
          <View style={inputAreaStyle}>
            <TextInput
              style={styles.advancedInput}
              value={editedTitle}
              onChangeText={setEditedTitle}
              placeholder="곡 제목을 입력하세요"
              placeholderTextColor={colors.text.muted}
            />
            <TouchableOpacity style={styles.confirmButton} onPress={handleTitleConfirm}>
              <AppText style={styles.confirmButtonText}>제목 확인</AppText>
            </TouchableOpacity>
          </View>
        );

      case 1:
        // Lyrics editing
        return (
          <View style={inputAreaStyle}>
            {/* v3.281 [SectionLyrics]: 구성별(벌스·후렴·브릿지) 아코디언 편집 — 하단 입력 영역이라 고정 높이(내부 스크롤).
                태그 없는 가사는 기존 단일 입력(styles.lyricsInput) 폴백. 확정 로직(handleLyricsConfirm)은 그대로. */}
            {/* v3.464b [LyricsFullEdit] (대표 12-08 "완전히 하나로"): 칸 안 편집 없앰 — 가사 미리보기 + [가사 수정] = 전체 화면 편집기 하나 */}
            <View style={styles.sectionLyricsWrap}>
              <ScrollView
                style={[styles.lyricsPreviewBox, { maxHeight: sectionLyricsMaxHeight }]}
                nestedScrollEnabled
              >
                <AppText style={[styles.lyricsPreviewText, !editedLyrics.trim() && { color: colors.text.muted }]}>
                  {editedLyrics.trim() ? editedLyrics : '가사가 비어 있어요. [가사 수정]을 눌러 적어 주세요.'}
                </AppText>
              </ScrollView>
              <TouchableOpacity
                style={styles.lyricsEditOpenBtn}
                onPress={() => setFullEditOpen(true)}
                activeOpacity={0.7}
                accessibilityLabel="가사 수정"
              >
                <AppText style={styles.lyricsEditOpenText}>가사 수정</AppText>
              </TouchableOpacity>
            </View>
            <TouchableOpacity
              style={[styles.confirmButton, !editedLyrics.trim() && styles.confirmButtonDisabled]}
              onPress={handleLyricsConfirm}
              disabled={!editedLyrics.trim()}
            >
              <AppText style={styles.confirmButtonText}>가사 확인 완료</AppText>
            </TouchableOpacity>
          </View>
        );

      case 2:
        // 장르/분위기/스타일 안내 (자동 넘김)
        return null;

      case 3:
        // Vocal selection
        return (
          <View style={inputAreaStyle}>
            <ScrollView
              style={styles.choicesScroll}
              contentContainerStyle={styles.choicesContainer}
              showsVerticalScrollIndicator={false}
            >
              {/* v3.207(⑧): 연주곡 선택지 제거 — 남성/여성 2개만. 연주곡 진입은
                  ComposeLyricsPick '가사 없이 만들기' 카드로 일원화 */}
              {VOCAL_OPTIONS.map((vocal, idx) => (
                <TouchableOpacity
                  key={vocal}
                  style={[styles.choiceButton, selectedVocalGender === vocal && styles.choiceButtonSelected]}
                  onPress={() => handleVocalSelect(vocal)}
                >
                  <AppText style={styles.choiceNumber}>{idx + 1}</AppText>
                  <AppText style={[styles.choiceText, selectedVocalGender === vocal && styles.choiceTextSelected]}>
                    {vocal}
                  </AppText>
                </TouchableOpacity>
              ))}
              {/* v3.143(대표): 성별과 목소리는 분리 질문 — 내 목소리 진입은 step 220으로 이동 */}
            </ScrollView>
          </View>
        );

      case 220:
        // v3.143: 목소리 방식 선택 — 간편 목소리(스타일) / 내 목소리(클론)
        return (
          <View style={inputAreaStyle}>
            <ScrollView style={styles.choicesScroll} contentContainerStyle={styles.choicesContainer} showsVerticalScrollIndicator={false}>
              {/* v3.268 [피드백2-32a]: 210과 동일 — 조용한 진입 시 문맥 캡션 */}
              <AppText variant="footnote" tone="secondary" style={{ marginBottom: 8 }}>
                🎤 목소리 방식을 고르는 중이에요
              </AppText>
              <TouchableOpacity style={styles.choiceButton} onPress={handleVoiceModeQuick}>
                <AppText style={styles.choiceNumber}>1</AppText>
                <AppText style={styles.choiceText}>간편 목소리 (보컬 스타일 선택)</AppText>
              </TouchableOpacity>
              {!isRestricted && (
              <TouchableOpacity style={styles.choiceButton} onPress={handleMyVoiceEntry}>
                <AppText style={styles.choiceNumber}>2</AppText>
                <AppText style={styles.choiceText}>내 목소리 (클로닝한 목소리)</AppText>
              </TouchableOpacity>
              )}
            </ScrollView>
          </View>
        );

      case 210:
        // v3.139: 내 목소리(클론) 선택 — ready 클론 목록 / 없으면 만들기 안내
        return (
          <View style={inputAreaStyle}>
            <ScrollView style={styles.choicesScroll} contentContainerStyle={styles.choicesContainer} showsVerticalScrollIndicator={false}>
              {/* v3.268 [피드백2-32a]: 되감기·위저드 복귀로 이 픽커에 조용히 진입하면(커밋 없음 —
                  v3.202 E/F 설계) 마지막 디렉터 말풍선(예: "서브 보컬 성별을…")과 선택지가 어긋나
                  보인다(실사고 캡처). 지금 뭘 고르는 중인지 캡션으로 명시해 혼란 차단. */}
              <AppText variant="footnote" tone="secondary" style={{ marginBottom: 8 }}>
                🎤 노래할 목소리를 고르는 중이에요
              </AppText>
              {clonesLoading && readyClones.length === 0 ? (
                <ActivityIndicator size="small" color={colors.accent.primary} style={{ marginVertical: 16 }} />
              ) : (
                <>
                  {readyClones.map((c, idx) => (
                    <TouchableOpacity
                      key={c.clone_id || c.voice_id || String(idx)}
                      style={styles.choiceButton}
                      onPress={() => handleMyVoicePick(c)}
                    >
                      <AppText style={styles.choiceNumber}>{idx + 1}</AppText>
                      <AppText style={styles.choiceText}>{c.voice_name || '내 목소리'}</AppText>
                    </TouchableOpacity>
                  ))}
                  {/* v3.139.1: 생성 중인 클론도 표시 — 위저드 직후 복귀 시 빈 목록 혼란 방지 */}
                  {voiceClones.filter((c) => c.status === 'generating' || c.status === 'pending').map((c, idx) => (
                    <View key={`gen_${c.clone_id || idx}`} style={[styles.choiceButton, { opacity: 0.55 }]}>
                      <AppText style={styles.choiceNumber}>⏳</AppText>
                      <AppText style={styles.choiceText}>{(c.voice_name || '내 목소리') + ' — 생성 중이에요 (완성되면 선택 가능)'}</AppText>
                    </View>
                  ))}
                  {readyClones.length === 0 && !isRestricted && (
                    <TouchableOpacity
                      style={styles.choiceButton}
                      onPress={() => {
                        console.info('[MusicGeneration] 클론 없음 — VoiceCloneWizard 이동');
                        navigation.navigate('VoiceCloneWizard' as any);
                      }}
                    >
                      <AppText style={styles.choiceNumber}>1</AppText>
                      <AppText style={styles.choiceText}>목소리 만들러 가기 (⭐{getPointCostSync('voice_clone')})</AppText>
                    </TouchableOpacity>
                  )}
                  <TouchableOpacity style={styles.choiceButton} onPress={handleMyVoiceBack}>
                    <AppText style={styles.choiceNumber}>{(readyClones.length || 1) + 1}</AppText>
                    <AppText style={styles.choiceText}>돌아가기 (목소리 다시 선택)</AppText>
                  </TouchableOpacity>
                </>
              )}
            </ScrollView>
          </View>
        );

      case 4:
        // Vocal style selection + free input
        return (
          <View style={inputAreaStyle}>
            <ScrollView
              horizontal
              showsHorizontalScrollIndicator={false}
              style={styles.vocalStyleScroll}
              contentContainerStyle={styles.vocalStyleContainer}
            >
              {VOCAL_STYLES.map((style) => (
                <TouchableOpacity
                  key={style}
                  style={[styles.vocalChip, selectedVocalStyle === style && styles.vocalChipSelected]}
                  onPress={() => handleVocalStyleSelect(style)}
                >
                  <AppText style={[styles.vocalChipText, selectedVocalStyle === style && styles.vocalChipTextSelected]}>
                    {style}
                  </AppText>
                </TouchableOpacity>
              ))}
            </ScrollView>
          </View>
        );

      case 200:
        // v3.135: 아티스트 선택 (가사 다음·보컬 전) — 선택 없이 진행 가능
        return (
          <View style={inputAreaStyle}>
            <ScrollView style={styles.choicesScroll} contentContainerStyle={styles.choicesContainer} showsVerticalScrollIndicator={false}>
              {(artists || []).map((a, idx) => {
                // v3.143: 클론(ready) 또는 간편 프리셋 연결 여부 — 미연결은 탭 시 차단(필수 안내)
                const hasVoice = artistHasVoice(a);
                const preset = parseVoicePreset(a.voice_preset);
                return (
                  <TouchableOpacity
                    key={a.character_id || String(idx)}
                    style={[styles.choiceButton, selectedArtistId === a.character_id && styles.choiceButtonSelected]}
                    onPress={() => handleArtistPick(a)}
                  >
                    {/* v3.137: 아티스트 시트 썸네일 — 텍스트만으로는 식별 어려움(대표) */}
                    {(a.sheet_object_name || a.sheet_url) ? (
                      <Image
                        source={{ uri: a.sheet_object_name ? artistSheetUrl(a.sheet_object_name) : (a.sheet_url as string) }}
                        style={artistCardStyles.thumb}
                      />
                    ) : (
                      <AppText style={styles.choiceNumber}>{idx + 1}</AppText>
                    )}
                    <View style={{ flex: 1 }}>
                      <AppText style={[styles.choiceText, { fontWeight: '700' }]} numberOfLines={1}>{a.name || '이름 없는 아티스트'}</AppText>
                      {/* v3.301 [ArtistInfo]: 기본 정보(성별·나이) */}
                      {artistBasicLine(a) ? <AppText style={artistCardStyles.voiceTag} numberOfLines={1}>{artistBasicLine(a)}</AppText> : null}
                      <AppText style={artistCardStyles.voiceTag}>
                        {hasVoice
                          ? preset
                            ? `간편 목소리 · ${preset.gender} ${preset.style}`
                            : '내 목소리 연결됨'
                          : a.persona_status === 'expired'
                            ? '목소리 만료 — 다시 학습이 필요해요'
                            : '목소리 미연결 — 연결해야 선택할 수 있어요'}
                      </AppText>
                    </View>
                  </TouchableOpacity>
                );
              })}
              {/* v3.202(G): 아티스트 0명이어도 단계 상시 노출 — 만들러 가기 CTA(디렉터 이동 안내) */}
              {(artists || []).length === 0 && (
                <TouchableOpacity style={styles.choiceButton} onPress={handleNoArtistCta}>
                  <AppText style={styles.choiceNumber}>1</AppText>
                  <AppText style={styles.choiceText}>아티스트로 만들기 (아직 없어요 — 만들러 가기)</AppText>
                </TouchableOpacity>
              )}
              <TouchableOpacity style={styles.choiceButton} onPress={() => handleArtistPick(null)}>
                <AppText style={styles.choiceNumber}>{((artists || []).length || 1) + 1}</AppText>
                <AppText style={styles.choiceText}>아티스트 없이 진행 (건너뛰기)</AppText>
              </TouchableOpacity>
            </ScrollView>
          </View>
        );

      case 302:
        // v3.145: 작사 장르/분위기 유지 여부 확인 — 아니오면 작곡 선택 우선
        return (
          <View style={inputAreaStyle}>
            <ScrollView style={styles.choicesScroll} contentContainerStyle={styles.choicesContainer} showsVerticalScrollIndicator={false}>
              <TouchableOpacity style={styles.choiceButton} onPress={handleGenreConfirmYes}>
                <AppText style={styles.choiceNumber}>1</AppText>
                <AppText style={styles.choiceText}>네, 이대로 갈게요</AppText>
              </TouchableOpacity>
              <TouchableOpacity style={styles.choiceButton} onPress={handleGenreConfirmNo}>
                <AppText style={styles.choiceNumber}>2</AppText>
                <AppText style={styles.choiceText}>아니요, 다른 장르·분위기로 만들래요</AppText>
              </TouchableOpacity>
            </ScrollView>
          </View>
        );

      case 300:
        // v3.137: 장르 선택 (가사에 장르 정보 없음)
        return (
          <View style={inputAreaStyle}>
            <ScrollView style={styles.choicesScroll} contentContainerStyle={styles.choicesContainer} showsVerticalScrollIndicator={false}>
              {GENRE_OPTIONS.map((g, idx) => (
                <TouchableOpacity key={g} style={styles.choiceButton} onPress={() => handleGenrePick(g)}>
                  <AppText style={styles.choiceNumber}>{idx + 1}</AppText>
                  <AppText style={styles.choiceText}>{g}</AppText>
                </TouchableOpacity>
              ))}
            </ScrollView>
            {/* v3.146: 직접 입력 — 작사 디렉터와 동일 UX */}
            <View style={styles.customPickRow}>
              <TextInput
                style={styles.customPickInput}
                placeholder="직접 입력... (예: 신스팝)"
                placeholderTextColor={colors.text.muted}
                value={customPickInput}
                onChangeText={setCustomPickInput}
                returnKeyType="send"
                onSubmitEditing={() => handleCustomPickSubmit('genre')}
              />
              <TouchableOpacity
                style={[styles.customPickSend, !customPickInput.trim() && styles.customPickSendDisabled]}
                onPress={() => handleCustomPickSubmit('genre')}
                disabled={!customPickInput.trim()}
              >
                <AppText style={styles.customPickSendText}>확인</AppText>
              </TouchableOpacity>
            </View>
          </View>
        );

      case 301:
        // v3.137: 분위기 선택 (가사에 분위기 정보 없음)
        return (
          <View style={inputAreaStyle}>
            <ScrollView style={styles.choicesScroll} contentContainerStyle={styles.choicesContainer} showsVerticalScrollIndicator={false}>
              {MOOD_OPTIONS.map((m, idx) => (
                <TouchableOpacity key={m} style={styles.choiceButton} onPress={() => handleMoodPick(m)}>
                  <AppText style={styles.choiceNumber}>{idx + 1}</AppText>
                  <AppText style={styles.choiceText}>{m}</AppText>
                </TouchableOpacity>
              ))}
            </ScrollView>
            {/* v3.146: 직접 입력 — 작사 디렉터와 동일 UX */}
            <View style={styles.customPickRow}>
              <TextInput
                style={styles.customPickInput}
                placeholder="직접 입력... (예: 쓸쓸한 새벽 감성)"
                placeholderTextColor={colors.text.muted}
                value={customPickInput}
                onChangeText={setCustomPickInput}
                returnKeyType="send"
                onSubmitEditing={() => handleCustomPickSubmit('mood')}
              />
              <TouchableOpacity
                style={[styles.customPickSend, !customPickInput.trim() && styles.customPickSendDisabled]}
                onPress={() => handleCustomPickSubmit('mood')}
                disabled={!customPickInput.trim()}
              >
                <AppText style={styles.customPickSendText}>확인</AppText>
              </TouchableOpacity>
            </View>
          </View>
        );

      case 310:
        // v3.203: 연주곡 곡 길이(분) 선택 — Suno V6 duration(10~360초, 최대 6분) 직접 지원.
        // 분 버튼 6개 + '자동'(길이를 맡김 = durationSec null). 기존 choiceButton 스타일 재사용.
        return (
          <View style={inputAreaStyle}>
            <ScrollView style={styles.choicesScroll} contentContainerStyle={styles.choicesContainer} showsVerticalScrollIndicator={false}>
              {DURATION_OPTIONS.map((min, idx) => (
                <TouchableOpacity
                  key={min}
                  style={[styles.choiceButton, musicStore.durationSec === min * 60 && styles.choiceButtonSelected]}
                  onPress={() => handleDurationPick(min)}
                >
                  <AppText style={styles.choiceNumber}>{idx + 1}</AppText>
                  <AppText style={[styles.choiceText, musicStore.durationSec === min * 60 && styles.choiceTextSelected]}>
                    {min}분
                  </AppText>
                </TouchableOpacity>
              ))}
              <TouchableOpacity style={styles.choiceButton} onPress={() => handleDurationPick(null)}>
                <AppText style={styles.choiceNumber}>{DURATION_OPTIONS.length + 1}</AppText>
                <AppText style={styles.choiceText}>자동 (길이를 맡겨요)</AppText>
              </TouchableOpacity>
            </ScrollView>
          </View>
        );

      case 100:
        // 듀엣: 서브 보컬 성별 선택
        return (
          <View style={inputAreaStyle}>
            <ScrollView style={styles.choicesScroll} contentContainerStyle={styles.choicesContainer} showsVerticalScrollIndicator={false}>
              {['남성', '여성'].map((vocal, idx) => (
                <TouchableOpacity
                  key={vocal}
                  style={[styles.choiceButton, subVocalGender === vocal && styles.choiceButtonSelected]}
                  onPress={() => handleSubVocalSelect(vocal)}
                >
                  <AppText style={styles.choiceNumber}>{idx + 1}</AppText>
                  <AppText style={[styles.choiceText, subVocalGender === vocal && styles.choiceTextSelected]}>{vocal}</AppText>
                </TouchableOpacity>
              ))}
            </ScrollView>
          </View>
        );

      case 101:
        // 듀엣: 서브 보컬 스타일 선택
        return (
          <View style={inputAreaStyle}>
            <ScrollView horizontal showsHorizontalScrollIndicator={false} style={styles.vocalStyleScroll} contentContainerStyle={styles.vocalStyleContainer}>
              {VOCAL_STYLES.map((style) => (
                <TouchableOpacity
                  key={style}
                  style={[styles.vocalChip, subVocalStyle === style && styles.vocalChipSelected]}
                  onPress={() => handleSubVocalStyleSelect(style)}
                >
                  <AppText style={[styles.vocalChipText, subVocalStyle === style && styles.vocalChipTextSelected]}>{style}</AppText>
                </TouchableOpacity>
              ))}
            </ScrollView>
          </View>
        );

      case 230:
        // v3.330 [VocalAge]: 목소리 나이
        return (
          <View style={inputAreaStyle}>
            <ScrollView horizontal showsHorizontalScrollIndicator={false} style={styles.vocalStyleScroll} contentContainerStyle={styles.vocalStyleContainer}>
              {VOICE_AGE_OPTIONS.map((o) => {
                const on = voiceAgeLabel(selectedVocalAge) === o.label;
                return (
                  <TouchableOpacity
                    key={o.label}
                    style={[styles.vocalChip, on && styles.vocalChipSelected]}
                    onPress={() => handleVoiceAgeSelect(o.label)}
                  >
                    <AppText style={[styles.vocalChipText, on && styles.vocalChipTextSelected]}>{o.label}</AppText>
                  </TouchableOpacity>
                );
              })}
            </ScrollView>
          </View>
        );

      case 5:
        // Reference - file upload
        return (
          <View style={inputAreaStyle}>
            {/* v3.232 K14: 어린이는 참고 음원 파일 업로드 없음(건너뛰기 유지) */}
            {!isRestricted && (
            <TouchableOpacity
              style={styles.uploadButton}
              onPress={handlePickReference}
            >
              <AppText style={styles.uploadButtonText}>파일 업로드</AppText>
            </TouchableOpacity>
            )}
            {/* v3.276 [RefLink]: 유튜브 링크 붙여넣기 — 음원은 가져오지 않고 곡 정보(제목·채널명)만 참고.
                어린이는 파일 업로드와 동일하게 숨김 */}
            {!isRestricted && !refLinkOpen && (
              <TouchableOpacity
                style={[styles.uploadButton, styles.refLinkButton]}
                onPress={() => {
                  console.info('[MusicGeneration] [RefLink] 링크 입력 열기');
                  setRefLinkOpen(true);
                }}
              >
                <AppText style={styles.uploadButtonText}>유튜브 링크 붙여넣기</AppText>
              </TouchableOpacity>
            )}
            {!isRestricted && refLinkOpen && (
              <View style={styles.refLinkBox}>
                <TextInput
                  style={styles.advancedInput}
                  value={refLinkInput}
                  onChangeText={setRefLinkInput}
                  placeholder="https://youtu.be/... 유튜브 링크를 붙여넣어 주세요"
                  placeholderTextColor={colors.text.muted}
                  autoCapitalize="none"
                  autoCorrect={false}
                  keyboardType="url"
                  editable={!refLinkLoading}
                  onSubmitEditing={() => { void handleSubmitReferenceLink(); }}
                />
                <AppText style={styles.refLinkHint}>음원은 가져오지 않고 곡 정보(제목·채널명)만 참고해요.</AppText>
                <View style={styles.twoBtnRow}>
                  <TouchableOpacity
                    style={styles.skipBtn}
                    disabled={refLinkLoading}
                    onPress={() => { setRefLinkOpen(false); setRefLinkInput(''); }}
                  >
                    <AppText style={styles.skipBtnText}>취소</AppText>
                  </TouchableOpacity>
                  <TouchableOpacity
                    style={[styles.applyBtn, (!refLinkInput.trim() || refLinkLoading) && { opacity: 0.4 }]}
                    disabled={!refLinkInput.trim() || refLinkLoading}
                    onPress={() => { void handleSubmitReferenceLink(); }}
                  >
                    {refLinkLoading ? (
                      <ActivityIndicator size="small" color={colors.text.primary} />
                    ) : (
                      <AppText style={styles.applyBtnText}>확인</AppText>
                    )}
                  </TouchableOpacity>
                </View>
              </View>
            )}
            {musicStore.referenceFileName && (
              <View style={styles.fileInfo}>
                <AppText style={styles.fileInfoText}>선택됨: {musicStore.referenceFileName}</AppText>
                <TouchableOpacity onPress={() => musicStore.setReferenceFile(null, null)}>
                  <AppText style={styles.removeFileText}>제거</AppText>
                </TouchableOpacity>
              </View>
            )}
            {!isRestricted && musicStore.referenceLink && (
              <View style={styles.fileInfo}>
                <AppText style={styles.fileInfoText} numberOfLines={1}>
                  유튜브 참고: {musicStore.referenceLink.title}
                </AppText>
                <TouchableOpacity
                  onPress={() => {
                    console.info('[MusicGeneration] [RefLink] 링크 참조 제거');
                    musicStore.clearReferenceLink();
                  }}
                >
                  <AppText style={styles.removeFileText}>제거</AppText>
                </TouchableOpacity>
              </View>
            )}
            {!refLinkOpen && (
            <TouchableOpacity
              style={styles.skipButton}
              onPress={() => {
                // v3.203: 연주곡은 세부 스타일 질문(6~9) 스킵 — 참고 다음이 BPM(10)
                if (musicStore.instrumental) console.info('[MusicGeneration] 연주곡 — 참고 확인/건너뛰기 후 BPM(10) 직행');
                const linkTitle = !isRestricted && musicStore.referenceLink ? `유튜브 링크: ${musicStore.referenceLink.title}` : '';
                advanceStep(musicStore.referenceFileName || linkTitle || '건너뛰기', musicStore.instrumental ? 10 : 6);
              }}
            >
              <AppText style={styles.skipButtonText}>
                {musicStore.referenceFileName || (!isRestricted && musicStore.referenceLink) ? '확인' : '건너뛰기'}
              </AppText>
            </TouchableOpacity>
            )}
          </View>
        );

      case 6:
        // 제외 스타일
        return (
          <View style={inputAreaStyle}>
            <TextInput
              style={styles.advancedInput}
              value={negativeTags}
              onChangeText={setNegativeTags}
              placeholder="예: 헤비메탈, 디스토션 (없으면 건너뛰기)"
              placeholderTextColor={colors.text.muted}
            />
            <View style={styles.twoBtnRow}>
              <TouchableOpacity style={styles.skipBtn} onPress={() => handleNegativeConfirm(false)}>
                <AppText style={styles.skipBtnText}>건너뛰기</AppText>
              </TouchableOpacity>
              <TouchableOpacity
                style={[styles.applyBtn, !negativeTags.trim() && { opacity: 0.4 }]}
                onPress={() => handleNegativeConfirm(true)}
                disabled={!negativeTags.trim()}
              >
                <AppText style={styles.applyBtnText}>적용</AppText>
              </TouchableOpacity>
            </View>
          </View>
        );

      case 7:
        // 자유도 (스타일 강도): 0 자유 ~ 1 엄격
        return (
          <View style={inputAreaStyle}>
            <View style={styles.sliderRow}>
              <AppText style={styles.sliderEndLabel}>자유롭게</AppText>
              <Slider
                style={{ flex: 1 }}
                minimumValue={0}
                maximumValue={1}
                step={0.1}
                value={styleWeight}
                onValueChange={setStyleWeight}
                minimumTrackTintColor={colors.accent.primary}
                maximumTrackTintColor={colors.border.subtle}
                thumbTintColor={colors.accent.primary}
              />
              <AppText style={styles.sliderEndLabel}>엄격하게</AppText>
            </View>
            <AppText style={styles.sliderValueCenter}>{styleWeight.toFixed(1)}</AppText>
            <View style={styles.twoBtnRow}>
              <TouchableOpacity style={styles.skipBtn} onPress={() => handleStyleWeightConfirm(false)}>
                <AppText style={styles.skipBtnText}>건너뛰기</AppText>
              </TouchableOpacity>
              <TouchableOpacity style={styles.applyBtn} onPress={() => handleStyleWeightConfirm(true)}>
                <AppText style={styles.applyBtnText}>이대로 갈게요</AppText>
              </TouchableOpacity>
            </View>
          </View>
        );

      case 8:
        // 대중성 ↔ 실험성 (weirdness)
        return (
          <View style={inputAreaStyle}>
            <View style={styles.sliderRow}>
              <AppText style={styles.sliderEndLabel}>대중적</AppText>
              <Slider
                style={{ flex: 1 }}
                minimumValue={0}
                maximumValue={1}
                step={0.1}
                value={weirdness}
                onValueChange={setWeirdness}
                minimumTrackTintColor={colors.accent.primary}
                maximumTrackTintColor={colors.border.subtle}
                thumbTintColor={colors.accent.primary}
              />
              <AppText style={styles.sliderEndLabel}>실험적</AppText>
            </View>
            <AppText style={styles.sliderValueCenter}>{weirdness.toFixed(1)}</AppText>
            <View style={styles.twoBtnRow}>
              <TouchableOpacity style={styles.skipBtn} onPress={() => handleWeirdnessConfirm(false)}>
                <AppText style={styles.skipBtnText}>건너뛰기</AppText>
              </TouchableOpacity>
              <TouchableOpacity style={styles.applyBtn} onPress={() => handleWeirdnessConfirm(true)}>
                <AppText style={styles.applyBtnText}>이대로 갈게요</AppText>
              </TouchableOpacity>
            </View>
          </View>
        );

      case 9:
        // 참고 오디오 세기
        return (
          <View style={inputAreaStyle}>
            <View style={styles.sliderRow}>
              <AppText style={styles.sliderEndLabel}>약하게</AppText>
              <Slider
                style={{ flex: 1 }}
                minimumValue={0}
                maximumValue={1}
                step={0.1}
                value={audioWeight}
                onValueChange={setAudioWeight}
                minimumTrackTintColor={colors.accent.primary}
                maximumTrackTintColor={colors.border.subtle}
                thumbTintColor={colors.accent.primary}
              />
              <AppText style={styles.sliderEndLabel}>강하게</AppText>
            </View>
            <AppText style={styles.sliderValueCenter}>{audioWeight.toFixed(1)}</AppText>
            <View style={styles.twoBtnRow}>
              <TouchableOpacity style={styles.skipBtn} onPress={() => handleAudioWeightConfirm(false)}>
                <AppText style={styles.skipBtnText}>건너뛰기</AppText>
              </TouchableOpacity>
              <TouchableOpacity style={styles.applyBtn} onPress={() => handleAudioWeightConfirm(true)}>
                <AppText style={styles.applyBtnText}>이대로 갈게요</AppText>
              </TouchableOpacity>
            </View>
          </View>
        );

      case 10:
        // BPM
        return (
          <View style={inputAreaStyle}>
            <View style={styles.sliderRow}>
              <AppText style={styles.sliderEndLabel}>60</AppText>
              <Slider
                style={{ flex: 1 }}
                minimumValue={60}
                maximumValue={200}
                step={5}
                value={bpmValue}
                onValueChange={setBpmValue}
                // v3.451: 미리 듣는 중에 막대를 옮기면 새 빠르기로 바로 다시 들려준다
                onSlidingComplete={(v: number) => { if (previewPlaying?.startsWith('bpm:')) void creationPreview.playBpm(v); }}
                minimumTrackTintColor={colors.accent.primary}
                maximumTrackTintColor={colors.border.subtle}
                thumbTintColor={colors.accent.primary}
              />
              <AppText style={styles.sliderEndLabel}>200</AppText>
            </View>
            <AppText style={styles.sliderValueCenter}>{Math.round(bpmValue)} BPM</AppText>
            {/* v3.451 [CreationPreview] 오리쟁이 11-25 제안 — 고른 빠르기를 박자로 들어 보기 */}
            <TouchableOpacity
              style={styles.previewBtn}
              onPress={() => (previewPlaying?.startsWith('bpm:') ? creationPreview.stop() : void creationPreview.playBpm(bpmValue))}
              accessibilityLabel="BPM 미리 듣기"
            >
              <AppText style={styles.previewBtnText}>{previewPlaying?.startsWith('bpm:') ? '■ 멈추기' : '▶ 이 빠르기 들어 보기'}</AppText>
            </TouchableOpacity>
            <AppText style={styles.previewHint}>박자 예시예요. 실제 곡은 느낌을 참고해서 만들어져요.</AppText>
            <View style={styles.twoBtnRow}>
              <TouchableOpacity style={styles.skipBtn} onPress={() => handleBpmConfirm(false)}>
                <AppText style={styles.skipBtnText}>자동 템포</AppText>
              </TouchableOpacity>
              <TouchableOpacity style={styles.applyBtn} onPress={() => handleBpmConfirm(true)}>
                <AppText style={styles.applyBtnText}>이 BPM으로</AppText>
              </TouchableOpacity>
            </View>
          </View>
        );

      case 11:
        // Key (조성)
        return (
          <View style={inputAreaStyle}>
            <ScrollView horizontal showsHorizontalScrollIndicator={false} style={{ marginBottom: 10 }}>
              {KEY_OPTIONS.map((k) => (
                <TouchableOpacity
                  key={k}
                  style={[styles.keyChip, musicalKey === k && styles.keyChipSelected]}
                  onPress={() => {
                    // v3.451 [CreationPreview]: 고르면 그 키 화음을 바로 들려줌, 다시 누르면 선택 해제·멈춤
                    if (musicalKey === k) {
                      setMusicalKey('');
                      creationPreview.stop();
                    } else {
                      setMusicalKey(k);
                      void creationPreview.playKey(k);
                    }
                  }}
                >
                  <AppText style={[styles.keyChipText, musicalKey === k && styles.keyChipTextSelected]}>
                    {previewPlaying === `key:${k}` ? '♪ ' : ''}{k} · {keyMood(k)}
                  </AppText>
                </TouchableOpacity>
              ))}
            </ScrollView>
            <AppText style={styles.previewHint}>키를 누르면 화음으로 미리 들어 볼 수 있어요. 실제 곡은 느낌을 참고해서 만들어져요.</AppText>
            <View style={styles.twoBtnRow}>
              <TouchableOpacity style={styles.skipBtn} onPress={() => handleKeyConfirm(false)}>
                <AppText style={styles.skipBtnText}>자동 키</AppText>
              </TouchableOpacity>
              <TouchableOpacity
                style={[styles.applyBtn, !musicalKey && { opacity: 0.4 }]}
                onPress={() => handleKeyConfirm(true)}
                disabled={!musicalKey}
              >
                <AppText style={styles.applyBtnText}>적용</AppText>
              </TouchableOpacity>
            </View>
          </View>
        );

      case 12:
        // v3.78: 내 목소리 선택 — v3.102: 클론(ready) + 프리셋만 (구 persona 칩 제거, 'voice' 고정)
        // v3.84: 프리셋형이면 이 스텝은 건너뛰기 기본 — 안내만 표시
        return (
          <View style={inputAreaStyle}>
            {artistPreset && (
              <AppText style={styles.presetNotice}>
                아티스트 목소리(간편: {artistVoiceLabel(artistPreset)})가 설정되어 있어요.
                건너뛰면 그 스타일로 불러요.
              </AppText>
            )}
            {clonesLoading && readyClones.length === 0 ? (
              <ActivityIndicator size="small" color={colors.accent.primary} style={{ marginBottom: 10 }} />
            ) : (
              <ScrollView style={{ maxHeight: 180 }} showsVerticalScrollIndicator={false}>
                {artistClone && (
                  <TouchableOpacity
                    style={[
                      styles.personaChip,
                      selectedPersonaId === artistClone.voice_id && styles.personaChipSelected,
                    ]}
                    onPress={() => {
                      const next = selectedPersonaId === artistClone.voice_id ? null : artistClone.voice_id;
                      setSelectedPersonaId(next);
                      if (next) setPersonaModel('voice');
                    }}
                  >
                    <AppText
                      style={[
                        styles.personaChipText,
                        selectedPersonaId === artistClone.voice_id && styles.personaChipTextSelected,
                      ]}
                    >
                      내 아티스트 목소리 · {artistClone.voice_name}
                    </AppText>
                  </TouchableOpacity>
                )}
                {/* v3.83: 정식 클로닝(ready) 목소리 후보 — 선택 시 voice 적용 고정 */}
                {otherClones.map((c) => (
                  <TouchableOpacity
                    key={c.voice_id ?? c.clone_id}
                    style={[styles.personaChip, selectedPersonaId === c.voice_id && styles.personaChipSelected]}
                    onPress={() => {
                      const next = selectedPersonaId === c.voice_id ? null : c.voice_id;
                      setSelectedPersonaId(next);
                      if (next) setPersonaModel('voice');
                    }}
                  >
                    <AppText
                      style={[
                        styles.personaChipText,
                        selectedPersonaId === c.voice_id && styles.personaChipTextSelected,
                      ]}
                    >
                      {c.voice_name}
                    </AppText>
                  </TouchableOpacity>
                ))}
                {readyClones.length === 0 && (
                  <AppText style={styles.personaEmptyText}>
                    아직 사용할 수 있는 내 목소리가 없어요. 새로 만들거나 건너뛸 수 있어요.
                  </AppText>
                )}
                {!isRestricted && (
                <TouchableOpacity
                  style={styles.personaManageBtn}
                  onPress={() => navigation.navigate('VoiceManage' as any, { mode: 'voices' })}
                >
                  <AppText style={styles.personaManageBtnText}>내 목소리 만들기/관리</AppText>
                </TouchableOpacity>
                )}
              </ScrollView>
            )}

            {/* v3.102: 적용 방식 토글 제거 — 후보가 클론뿐이라 목소리(voice_persona) 고정 */}

            <View style={styles.twoBtnRow}>
              <TouchableOpacity style={styles.skipBtn} onPress={() => handlePersonaConfirm(false)}>
                <AppText style={styles.skipBtnText}>건너뛰기</AppText>
              </TouchableOpacity>
              <TouchableOpacity
                style={[styles.applyBtn, !selectedPersonaId && { opacity: 0.4 }]}
                onPress={() => handlePersonaConfirm(true)}
                disabled={!selectedPersonaId}
              >
                <AppText style={styles.applyBtnText}>적용</AppText>
              </TouchableOpacity>
            </View>
          </View>
        );

      default:
        return null;
    }
  };

  // 진행도 (step 100/101은 sub-vocal 임시 step → 표시상 마지막으로 처리)
  const totalSteps = DIRECTOR_MESSAGES.length;
  // v3.330 [VocalAge]: 230(목소리 나이)은 보컬 스타일(4) 다음 칸으로 표시
  const displayedStep = step === 230 ? 5 : step >= 100 ? totalSteps : Math.min(step + 1, totalSteps);
  const progressPct = (displayedStep / totalSteps) * 100;

  // v3.464 [LyricsFullEdit]: [전체 편집] = 전체 화면 편집기(화면 본문 대신, 키보드 피하기는 화면 기본값)
  if (fullEditOpen) {
    return (
      <KeyboardAvoid style={styles.container}>
        <LyricsFullEditor
          value={editedLyrics}
          draftKey="compose"
          onCancel={() => setFullEditOpen(false)}
          onSave={(text) => { setEditedLyrics(text); setFullEditOpen(false); }}
        />
      </KeyboardAvoid>
    );
  }

  return (
    <KeyboardAvoid style={styles.container} iosOffset={140}>
      {/* 진행도 바 */}
      <View style={{ paddingTop: insets.top + 8, paddingHorizontal: 16, paddingBottom: 6, backgroundColor: colors.bg.deepest }}>
        <View style={{ flexDirection: 'row', justifyContent: 'space-between', marginBottom: 4 }}>
          <AppText style={{ fontSize: 11, color: colors.text.secondary, fontWeight: '600' }}>작곡 진행</AppText>
          <AppText style={{ fontSize: 11, color: colors.accent.primary, fontWeight: '700' }}>
            {displayedStep} / {totalSteps}
          </AppText>
        </View>
        <View style={{ height: 4, backgroundColor: colors.border.subtle, borderRadius: 2, overflow: 'hidden' }}>
          <View style={{ width: `${progressPct}%`, height: 4, backgroundColor: colors.accent.primary }} />
        </View>
      </View>

      {/* v3.94: 디렉터 휴식(쿨다운) 배지 — 남은 시간 카운트다운, 탭하면 단축 다이얼로그 */}
      {fatigueRemainSec > 0 && (
        <TouchableOpacity
          style={styles.fatigueBadge}
          activeOpacity={0.8}
          onPress={() =>
            showFatigueCooldownDialog({
              status: fatigue,
              remainingSec: fatigueRemainSec,
              onStatusUpdate: applyFatigueStatus,
              onCleared: refreshFatigue, // 배지 경유는 해제만 반영 (자동 생성 시작 없음)
            })
          }
        >
          <AppText style={styles.fatigueBadgeText}>
            디렉터 휴식 중 · 남은 시간 {formatCooldown(fatigueRemainSec)}
            {fatigue ? ` · 오늘 완성 ${fatigue.today_completed}곡` : ''}
          </AppText>
          <AppText style={styles.fatigueBadgeAction}>단축</AppText>
        </TouchableOpacity>
      )}

      {/* Chat history */}
      <ScrollView
        ref={scrollRef}
        style={styles.chatArea}
        contentContainerStyle={[styles.chatContent, { paddingTop: 8 }]}
        showsVerticalScrollIndicator={false}
      >
        {chatHistory.map((msg, idx) => (
          <View
            key={idx}
            style={[
              styles.messageBubbleRow,
              msg.type === 'user' ? styles.userRow : styles.directorRow,
            ]}
          >
            {msg.type === 'director' && (
              <View style={styles.directorPortraitContainer}>
                <Image source={COMPOSER_PORTRAIT} style={styles.directorPortraitImage} />
              </View>
            )}
            {/* v3.148: step 태그가 있는 내 답변은 탭 → 그 단계부터 다시 선택 (작사 디렉터 UX) */}
            <TouchableOpacity
              style={[
                styles.messageBubble,
                msg.type === 'user' ? styles.userBubble : styles.directorBubble,
              ]}
              activeOpacity={msg.type === 'user' && msg.step != null ? 0.6 : 1}
              disabled={!(msg.type === 'user' && msg.step != null)}
              onPress={() => handleUserBubbleTap(idx)}
            >
              <AppText
                style={[
                  styles.messageText,
                  msg.type === 'user' ? styles.userText : styles.directorText,
                ]}
              >
                {msg.text}
              </AppText>
              {msg.type === 'user' && msg.step != null && (
                <AppText style={styles.editHint}>탭해서 수정</AppText>
              )}
            </TouchableOpacity>
          </View>
        ))}
      </ScrollView>

      {/* v3.219 [ComposeDraft]: 복원 안내 배너 — 이어가기 기본 + '처음부터' 액션 */}
      {showResumeNotice && (
        <View style={styles.rewindBanner}>
          <AppText style={styles.rewindBannerText}>
            진행하던 작곡 대화를 이어서 할게요!
          </AppText>
          <TouchableOpacity onPress={handleRestartCompose} hitSlop={{ top: 8, bottom: 8, left: 8, right: 8 }}>
            <AppText style={styles.rewindBannerCancel}>처음부터</AppText>
          </TouchableOpacity>
        </View>
      )}

      {/* v3.204(④): 복합형 답변 수정 배너 — 되감기 중(모달 비노출 시)에만. [취소] = 원위치 복귀 */}
      {rewindRef.current != null && editStep == null && (
        <View style={styles.rewindBanner}>
          <AppText style={styles.rewindBannerText}>
            {stepEditLabel(rewindRef.current.target)} 답변을 수정 중이에요
          </AppText>
          <TouchableOpacity onPress={cancelRewind} hitSlop={{ top: 8, bottom: 8, left: 8, right: 8 }}>
            <AppText style={styles.rewindBannerCancel}>취소</AppText>
          </TouchableOpacity>
        </View>
      )}

      {/* Current step input */}
      {renderInputArea()}

      {/* v3.204(④): 선택지형 답변 편집 모달 — 작사 디렉터 재선택 모달과 동일 규격(공용 컴포넌트) */}
      <AnswerEditModal
        visible={editStep != null}
        choices={editStep != null ? editChoicesForStep(editStep) : []}
        freeText={editStep != null && EDIT_FREETEXT_STEPS.has(editStep)}
        onPick={handleEditPick}
        onCancel={handleEditCancel}
        // v3.290 [ParamEdit]: 지금 답변 표시·직접 입력 복원
        currentValue={
          editStep != null
            ? [...chatHistory].reverse().find((m) => m.type === 'user' && m.step === editStep)?.text ?? null
            : null
        }
      />
    </KeyboardAvoid>
  );
}

const styles = StyleSheet.create({
  // v3.148: 내 답변 말풍선 수정 힌트
  editHint: { fontSize: 10, color: 'rgba(255,255,255,0.55)', marginTop: 4, textAlign: 'right' },
  // v3.204(④): 복합형 답변 수정 배너 (입력 영역 상단)
  rewindBanner: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    marginHorizontal: 16,
    marginBottom: 6,
    paddingVertical: 8,
    paddingHorizontal: 12,
    borderRadius: 10,
    borderWidth: 1,
    borderColor: colors.accent.primary,
    backgroundColor: colors.bg.surface1,
  },
  rewindBannerText: { flex: 1, color: colors.accent.primary, fontSize: 12, fontWeight: '700' },
  rewindBannerCancel: { color: colors.text.secondary, fontSize: 12, fontWeight: '700', paddingHorizontal: 8 },
  container: {
    flex: 1,
    backgroundColor: colors.bg.deepest,
  },
  // v3.94: 디렉터 휴식(쿨다운) 배지
  fatigueBadge: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    marginHorizontal: 16,
    marginTop: 6,
    paddingVertical: 8,
    paddingHorizontal: 12,
    borderRadius: 10,
    borderWidth: 1,
    borderColor: colors.accent.primary,
    backgroundColor: colors.bg.surface1,
  },
  fatigueBadgeText: {
    flex: 1,
    fontSize: 12,
    fontWeight: '600',
    color: colors.text.secondary,
  },
  fatigueBadgeAction: {
    fontSize: 12,
    fontWeight: '700',
    color: colors.accent.primary,
    marginLeft: 8,
  },
  chatArea: {
    flex: 1,
  },
  chatContent: {
    padding: 16,
    paddingTop: 16,
    paddingBottom: 16,
  },
  messageBubbleRow: {
    flexDirection: 'row',
    marginBottom: 12,
    alignItems: 'flex-end',
  },
  directorRow: {
    justifyContent: 'flex-start',
    paddingRight: 50,
  },
  userRow: {
    justifyContent: 'flex-end',
    paddingLeft: 50,
  },
  directorPortraitContainer: {
    width: 36,
    height: 36,
    borderRadius: 18,
    overflow: 'hidden',
    borderWidth: 1.5,
    borderColor: colors.accent.primary,
    marginRight: 8,
  },
  directorPortraitImage: {
    width: 36,
    height: 108,
    resizeMode: 'cover',
    position: 'absolute',
    top: 0,
    left: 0,
  },
  messageBubble: {
    borderRadius: 16,
    padding: 12,
    maxWidth: '80%',
  },
  directorBubble: {
    backgroundColor: colors.text.primary,
    borderBottomLeftRadius: 4,
  },
  userBubble: {
    backgroundColor: colors.accent.primary,
    borderBottomRightRadius: 4,
    alignSelf: 'flex-end',
  },
  messageText: {
    fontSize: 15,
    lineHeight: 22,
  },
  directorText: {
    color: colors.bg.deepest,
  },
  userText: {
    color: colors.text.primary,
  },
  inputArea: {
    borderTopWidth: 1,
    borderTopColor: colors.bg.surface1,
    paddingBottom: 30,
    paddingHorizontal: 12,
    paddingTop: 10,
  },
  // v3.281 [SectionLyrics]: 편집기 래퍼가 하단 간격 담당(폴백 단일 입력의 marginBottom 중복 제거)
  sectionLyricsWrap: {
    marginBottom: 10,
  },
  lyricsPreviewBox: {
    backgroundColor: colors.bg.surface1,
    borderWidth: 1,
    borderColor: colors.border.subtle,
    borderRadius: 12,
    paddingHorizontal: 14,
    paddingVertical: 12,
  },
  lyricsPreviewText: {
    color: colors.text.primary,
    fontSize: 14,
    lineHeight: 22,
  },
  lyricsEditOpenBtn: {
    marginTop: 8,
    alignSelf: 'stretch',
    alignItems: 'center',
    paddingVertical: 10,
    borderRadius: 12,
    borderWidth: 1,
    borderColor: colors.accent.primary,
  },
  lyricsEditOpenText: {
    color: colors.accent.primary,
    fontSize: 14,
    fontWeight: '700',
  },
  // Lyrics input (step 0)
  lyricsInput: {
    backgroundColor: colors.bg.surface1,
    borderWidth: 1,
    borderColor: colors.border.subtle,
    borderRadius: 12,
    padding: 14,
    color: colors.text.primary,
    fontSize: 14,
    minHeight: 120,
    maxHeight: 200,
    lineHeight: 22,
    marginBottom: 10,
  },
  confirmButton: {
    backgroundColor: colors.accent.primary,
    borderRadius: 12,
    paddingVertical: 14,
    alignItems: 'center',
  },
  confirmButtonDisabled: {
    backgroundColor: colors.border.subtle,
  },
  confirmButtonText: {
    color: colors.text.primary,
    fontSize: 15,
    fontWeight: 'bold',
  },
  // Choices (genre/mood)
  choicesScroll: {
    maxHeight: 220,
  },
  choicesContainer: {
    gap: 6,
    paddingBottom: 4,
  },
  choiceButton: {
    flexDirection: 'row',
    alignItems: 'center',
    backgroundColor: colors.bg.surface1,
    borderWidth: 1,
    borderColor: colors.border.subtle,
    borderRadius: 12,
    paddingVertical: 10,
    paddingHorizontal: 14,
  },
  choiceButtonSelected: {
    borderColor: colors.accent.primary,
    // TODO: 테마화 검토 (선택된 상태의 어두운 보라 배경)
    backgroundColor: '#2a1020',
  },
  choiceNumber: {
    color: colors.accent.primary,
    fontWeight: 'bold',
    fontSize: 14,
    marginRight: 10,
    width: 20,
  },
  choiceText: {
    color: colors.text.secondary,
    fontSize: 14,
  },
  choiceTextSelected: {
    color: colors.accent.primary,
    fontWeight: '600',
  },
  // Vocal (step 3)
  vocalSection: {
    marginBottom: 10,
  },
  toggleRow: {
    flexDirection: 'row',
    justifyContent: 'space-between',
    alignItems: 'center',
    paddingVertical: 8,
  },
  toggleLabel: {
    color: colors.text.primary,
    fontSize: 15,
    fontWeight: '600',
  },
  vocalStyleScroll: {
    marginTop: 10,
    flexGrow: 0,
  },
  vocalStyleContainer: {
    gap: 8,
  },
  vocalChip: {
    backgroundColor: colors.bg.surface1,
    borderWidth: 1,
    borderColor: colors.border.subtle,
    borderRadius: 20,
    paddingHorizontal: 16,
    paddingVertical: 8,
  },
  vocalChipSelected: {
    backgroundColor: colors.accent.primary,
    borderColor: colors.accent.primary,
  },
  vocalChipText: {
    color: colors.text.secondary,
    fontSize: 14,
  },
  vocalChipTextSelected: {
    color: colors.text.primary,
    fontWeight: 'bold',
  },
  // v3.146: 장르/분위기 직접 입력 행 (LyricsInput inputRow/textInput/sendButton 미러)
  customPickRow: {
    flexDirection: 'row',
    alignItems: 'flex-end',
    paddingHorizontal: 12,
    paddingTop: 10,
    gap: 8,
  },
  customPickInput: {
    flex: 1,
    backgroundColor: colors.bg.surface1,
    borderWidth: 1,
    borderColor: colors.border.subtle,
    borderRadius: 20,
    paddingHorizontal: 16,
    paddingVertical: 10,
    color: colors.text.primary,
    fontSize: 14,
    maxHeight: 100,
  },
  customPickSend: {
    backgroundColor: colors.accent.primary,
    borderRadius: 20,
    paddingHorizontal: 16,
    paddingVertical: 10,
  },
  customPickSendDisabled: {
    backgroundColor: colors.border.subtle,
  },
  customPickSendText: {
    color: colors.text.primary,
    fontSize: 14,
    fontWeight: '700',
  },
  // Free text input (steps 5, 6)
  freeTextInput: {
    backgroundColor: colors.bg.surface1,
    borderWidth: 1,
    borderColor: colors.border.subtle,
    borderRadius: 12,
    padding: 14,
    color: colors.text.primary,
    fontSize: 14,
    minHeight: 60,
    lineHeight: 22,
    marginBottom: 10,
  },
  // Advanced settings (step 7)
  advancedSection: { marginBottom: 12 },
  advancedLabel: { color: colors.text.secondary, fontSize: 13, marginBottom: 6, fontWeight: '600' },
  paramRow: {
    backgroundColor: colors.bg.deepest,
    borderRadius: 12,
    borderWidth: 1,
    borderColor: colors.bg.surface1,
    padding: 12,
    marginBottom: 8,
  },
  paramHeader: {
    flexDirection: 'row' as const,
    justifyContent: 'space-between' as const,
    alignItems: 'center' as const,
  },
  paramTitle: { color: colors.text.primary, fontSize: 14, fontWeight: 'bold' as const },
  paramDesc: { color: colors.text.muted, fontSize: 11, marginTop: 2 },
  sliderRow: {
    flexDirection: 'row' as const,
    alignItems: 'center' as const,
    marginTop: 8,
  },
  sliderValue: { color: colors.accent.primary, fontSize: 14, fontWeight: 'bold' as const, minWidth: 30, textAlign: 'right' as const },
  sliderEndLabel: { color: colors.text.muted, fontSize: 11, paddingHorizontal: 4 },
  sliderValueCenter: { color: colors.accent.primary, fontSize: 16, fontWeight: 'bold' as const, textAlign: 'center' as const, marginTop: 6, marginBottom: 8 },
  twoBtnRow: { flexDirection: 'row' as const, gap: 10, marginTop: 8 },
  skipBtn: {
    flex: 1,
    paddingVertical: 13,
    borderRadius: 12,
    alignItems: 'center' as const,
    backgroundColor: colors.bg.surface2,
    borderWidth: 1,
    borderColor: colors.border.subtle,
  },
  skipBtnText: { color: colors.text.secondary, fontSize: 14, fontWeight: '600' as const },
  applyBtn: {
    flex: 1,
    paddingVertical: 13,
    borderRadius: 12,
    alignItems: 'center' as const,
    backgroundColor: colors.accent.primary,
  },
  applyBtnText: { color: colors.text.primary, fontSize: 14, fontWeight: '700' as const },
  advancedInput: {
    backgroundColor: colors.bg.surface1,
    borderWidth: 1,
    borderColor: colors.border.subtle,
    borderRadius: 12,
    padding: 12,
    color: colors.text.primary,
    fontSize: 14,
  },
  keyScroll: { flexGrow: 0, marginBottom: 4 },
  keyChip: {
    backgroundColor: colors.bg.surface1,
    borderWidth: 1,
    borderColor: colors.border.subtle,
    borderRadius: 16,
    paddingHorizontal: 12,
    paddingVertical: 6,
    marginRight: 6,
  },
  keyChipSelected: { backgroundColor: colors.accent.primary, borderColor: colors.accent.primary },
  keyChipText: { color: colors.text.secondary, fontSize: 12 },
  // v3.451 [CreationPreview] 키·BPM 미리 듣기
  previewBtn: {
    alignSelf: 'center' as const,
    paddingHorizontal: 16,
    paddingVertical: 8,
    borderRadius: 16,
    borderWidth: 1,
    borderColor: colors.accent.primary,
    marginBottom: 6,
  },
  previewBtnText: { color: colors.accent.primary, fontSize: 13, fontWeight: '600' as const },
  previewHint: { color: colors.text.muted, fontSize: 11, textAlign: 'center' as const, marginBottom: 4 },
  keyChipTextSelected: { color: colors.text.primary, fontWeight: 'bold' },
  // v3.78: 내 목소리 페르소나 선택 (case 12)
  personaChip: {
    backgroundColor: colors.bg.surface1,
    borderWidth: 1,
    borderColor: colors.border.subtle,
    borderRadius: 12,
    paddingVertical: 12,
    paddingHorizontal: 14,
    marginBottom: 6,
  },
  personaChipSelected: {
    borderColor: colors.accent.primary,
    // 선택된 상태의 어두운 보라 배경 (choiceButtonSelected 관행)
    backgroundColor: '#2a1020',
  },
  personaChipText: { color: colors.text.secondary, fontSize: 14 },
  personaChipTextSelected: { color: colors.accent.primary, fontWeight: '700' },
  personaEmptyText: {
    color: colors.text.muted,
    fontSize: 12,
    lineHeight: 17,
    marginBottom: 8,
    paddingHorizontal: 2,
  },
  // v3.84: 프리셋 아티스트 목소리 안내 (case 12)
  presetNotice: {
    color: colors.accent.primary,
    fontSize: 12,
    lineHeight: 17,
    fontWeight: '600' as const,
    marginBottom: 8,
    paddingHorizontal: 2,
  },
  personaManageBtn: {
    backgroundColor: colors.bg.surface2,
    borderWidth: 1,
    borderColor: colors.accent.primary,
    borderRadius: 12,
    paddingVertical: 12,
    alignItems: 'center' as const,
    marginBottom: 4,
  },
  personaManageBtnText: { color: colors.accent.primary, fontSize: 13, fontWeight: '700' as const },
  // Reference (step 8)
  refButtonRow: {
    flexDirection: 'row',
    marginBottom: 8,
  },
  uploadButton: {
    backgroundColor: colors.bg.surface1,
    borderWidth: 1,
    borderColor: colors.border.subtle,
    borderRadius: 12,
    borderStyle: 'dashed',
    paddingVertical: 20,
    alignItems: 'center',
  },
  uploadButtonText: {
    color: colors.text.secondary,
    fontSize: 14,
  },
  // v3.276 [RefLink]: 유튜브 링크 버튼·입력 박스
  refLinkButton: { marginTop: 8, paddingVertical: 14 },
  refLinkBox: { marginTop: 8 },
  refLinkHint: { color: colors.text.muted, fontSize: 12, marginTop: 6, paddingHorizontal: 4 },
  recordingActive: {
    borderColor: colors.accent.primary,
    // TODO: 테마화 검토 (녹음 중 표시 배경)
    backgroundColor: '#1a0a10',
  },
  recordingContent: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 8,
  },
  recordingText: {
    color: colors.accent.primary,
    fontSize: 13,
    fontWeight: '600',
  },
  fileInfo: {
    flexDirection: 'row',
    justifyContent: 'space-between',
    alignItems: 'center',
    marginTop: 4,
    paddingHorizontal: 4,
  },
  fileInfoText: {
    color: colors.text.secondary,
    fontSize: 12,
    flex: 1,
  },
  removeFileText: {
    color: colors.accent.primary,
    fontSize: 12,
    fontWeight: '600',
    marginLeft: 8,
  },
  noteText: {
    color: colors.text.muted,
    fontSize: 11,
    marginTop: 6,
    fontStyle: 'italic',
  },
  skipButton: {
    marginTop: 10,
    backgroundColor: colors.bg.surface1,
    borderWidth: 1,
    borderColor: colors.text.muted,
    borderRadius: 12,
    paddingVertical: 12,
    alignItems: 'center',
  },
  skipButtonText: {
    color: colors.text.secondary,
    fontSize: 14,
    fontWeight: '600',
  },
  // Generate button
  generateButton: {
    backgroundColor: colors.accent.primary,
    borderRadius: 16,
    paddingVertical: 16,
    alignItems: 'center',
  },
  generateButtonText: {
    color: colors.text.primary,
    fontSize: 17,
    fontWeight: 'bold',
  },
});

// v3.137 — 아티스트 카드 전용 스타일
// v3.301 [ArtistInfo] 아티스트 기본 정보 한 줄(성별·나이)
function artistBasicLine(a: { gender?: string | null; age?: string | null }): string {
  const age = a.age ? (/^\d+$/.test(String(a.age)) ? `${a.age}세` : String(a.age)) : null;
  return [a.gender || null, age].filter(Boolean).join(' · ');
}

const artistCardStyles = StyleSheet.create({
  thumb: {
    width: 44, height: 60, borderRadius: 8, marginRight: 10,
    backgroundColor: colors.bg.surface2,
    resizeMode: 'cover',
  } as any,
  voiceTag: { fontSize: 11, color: colors.text.secondary, marginTop: 2 },
});

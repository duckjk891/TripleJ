// [FeedDetail] 피드 단건 착지 — GET /feeds/{id} (MAIDOL FeedDetailPage 이식, 공유/딥링크 목적지). v3.95(A-21)
// 딥링크: aidol://feed/{id} · {BACKEND_BASE_URL}/feed/{id} → App.tsx linking 설정에서 이 화면으로 매핑.
// 렌더는 기존 FeedCard 재사용(좋아요·댓글·답글·신고·공유 상호작용 그대로).
// 블록 렌더(텍스트/트랙/[item] 마커)는 FeedScreen과 동일 규칙.
import { useState, useCallback, useEffect, useRef } from 'react';
import { useNakseoFont } from '../utils/nakseoFont'; // v3.400
import { useFocusEffect, useNavigation, useRoute } from '@react-navigation/native';
import { View, ScrollView, TouchableOpacity, Image, ActivityIndicator, StyleSheet, Linking } from 'react-native';
import { Feather } from '@expo/vector-icons';
import api, { BACKEND_BASE_URL } from '../services/api';
import { useAuthStore } from '../stores/authStore';
import { usePlayerStore } from '../stores/playerStore';
import { useLikesStore } from '../stores/likesStore';
import { showAlert } from '../utils/appAlert';
import { colors } from '../theme/colors';
import { spacing, radius } from '../theme/spacing';
import { AppText, EmptyState } from '../components/ui';
import FeedCard, { feedTheme } from '../components/feed/FeedCard';
import FeedBody from '../components/feed/FeedBody'; // v3.446 글·사진 순서대로
import TrackRow, { RowTrack } from '../components/TrackRow';
import TrackActionSheet from '../components/TrackActionSheet';
import { playTrackNow } from '../services/playback';
import { diaryPreview, useDiaryPreviewStore } from '../services/diaryPreview'; // v3.456 [DiaryChorus]
import { needsChorusClip } from '../utils/diaryPreviewLogic';
import ReleaseRequestLine from '../components/feed/ReleaseRequestLine'; // v3.474 발매 요청
import { maybePromptReleaseRequest, syncReleaseRequests } from '../services/releaseRequest';
import { useIsChild } from '../utils/kidsMode';
import { startStorySongFromFeed } from '../utils/makeLike'; // v3.410 [StorySong] 이 낙서로 노래 만들기
import { DIARY_SONG_ENABLED } from '../utils/diary';
import { useStorySongAvailable } from '../utils/storySong';

interface FeedTrack {
  id: string;
  title?: string;
  artist_name?: string;
  cover_image?: string;
  duration_sec?: number;
  play_count?: number;
  like_count?: number;
  is_public?: boolean;   // v3.456 [DiaryChorus] false = 발매 전 곡
  artist_id?: string;
}
interface FeedBlock {
  type: string; // 'text' | 'track' | 'image'(v3.111)
  text?: string;
  track_id?: string;
  track?: FeedTrack | null;
  object_name?: string; // image 블록 — MinIO 오브젝트명
  image_url?: string;   // image 블록 — 서버 하이드레이션 URL(상대/절대)
}

// v3.70과 짝: 텍스트 블록의 [item]{JSON} 마커 → 아이템 카드. 파싱 실패 시 일반 텍스트 폴백.
interface FeedItemAttach { name?: string; category?: string; url?: string; img?: string }
const parseItemMarker = (text?: string): FeedItemAttach | null => {
  if (!text || !text.startsWith('[item]')) return null;
  try { return JSON.parse(text.slice(6)); } catch { return null; }
};

export default function FeedDetailScreen() {
  const nakseoFont = useNakseoFont(); // v3.400 [NakseoFont] 낙서 본문 손글씨
  const navigation = useNavigation<any>();
  const route = useRoute<any>();
  const feedId = String(route.params?.feedId ?? '');
  const user = useAuthStore((s) => s.user);
  const storySongOn = useStorySongAvailable(); // v3.410 [StorySong]
  const isChild = useIsChild(); // v3.232 K8(D2): 어린이 아이템 카드 구매 링크 비활성
  const [feed, setFeed] = useState<any>(null);
  const [loading, setLoading] = useState(true);
  const [notFound, setNotFound] = useState(false);
  const [trackStats, setTrackStats] = useState<Record<string, { play_count?: number; like_count?: number }>>({});
  const [actionTrack, setActionTrack] = useState<RowTrack | null>(null);
  const likedMap = useLikesStore((s) => s.liked);
  const syncLikes = useLikesStore((s) => s.sync);
  const nowId = usePlayerStore((s) => s.track?.id);
  const isPlaying = usePlayerStore((s) => s.isPlaying);

  const load = useCallback(async () => {
    if (!feedId) { setNotFound(true); setLoading(false); return; }
    if (__DEV__) console.info('[FeedDetail] getFeed 시작', { feedId });
    try {
      setLoading(true);
      const res = await api.get(`/feeds/${feedId}`);
      const data = res.data?.feed ?? res.data;
      setFeed(data);
      setNotFound(!data);
      // 트랙 블록 스탯(재생수·좋아요) 병합 — FeedScreen v3.69 관행
      // v3.474: 발매 전(비공개) 곡은 상세 조회 생략(남에겐 404 — 숨은 오류만 쌓였다), 내 발매 요청 여부만 맞춘다
      const trackBlocksAll = ((data?.blocks || []) as FeedBlock[]).filter((b) => b.type === 'track' && b.track?.id);
      const ids = [...new Set(trackBlocksAll.filter((b) => b.track!.is_public !== false).map((b) => String(b.track!.id)))].slice(0, 20);
      const meNow = useAuthStore.getState().user;
      if (meNow) {
        const locked = trackBlocksAll.filter((b) => needsChorusClip(b.track, meNow.id)).map((b) => String(b.track!.id));
        if (locked.length) void syncReleaseRequests(locked);
      }
      if (ids.length) {
        if (useAuthStore.getState().user) syncLikes(ids);
        const results = await Promise.allSettled(ids.map((id) => api.get(`/tracks/${id}`)));
        const next: Record<string, { play_count?: number; like_count?: number }> = {};
        results.forEach((r, i) => {
          if (r.status === 'fulfilled') next[ids[i]] = { play_count: r.value.data?.play_count, like_count: r.value.data?.like_count };
        });
        setTrackStats((prev) => ({ ...prev, ...next }));
      }
    } catch (err: any) {
      console.error('[FeedDetail] getFeed 실패', { feedId, status: err?.response?.status });
      setNotFound(true);
    } finally {
      setLoading(false);
    }
  }, [feedId, syncLikes]);

  useFocusEffect(useCallback(() => { load(); }, [load]));

  const requireLogin = (): boolean => {
    if (!user) {
      showAlert('로그인 필요', '로그인 후 이용할 수 있습니다.', [
        { text: '취소', style: 'cancel' },
        { text: '로그인', onPress: () => navigation.navigate('Settings') },
      ]);
      return false;
    }
    return true;
  };

  const feedTracks = (): FeedTrack[] =>
    ((feed?.blocks || []) as FeedBlock[]).filter((b) => b.type === 'track' && b.track?.id).map((b) => b.track as FeedTrack);

  // v3.414 [DiaryBGM] 낙서 상세 = 그 낙서에 붙은 노래(대표 10-26, 오리쟁이 요청) — 아무것도 안 듣고 있을 때만 자동 재생,
  // 듣던 곡이 있으면 끊지 않고 위쪽에 '이 낙서의 노래 듣기' 버튼. 같은 낙서에서는 한 번만.
  const autoPlayedFor = useRef<string | null>(null);
  const diarySong: FeedTrack | null = (feed && (feed.kind || 'feed') === 'feed' && feed.diary_date)
    ? (feedTracks()[0] || (feed.bgm_track?.id && !feed.bgm_track.deleted ? (feed.bgm_track as FeedTrack) : null))
    : null;
  useEffect(() => {
    if (!diarySong?.id || !feed?.id || autoPlayedFor.current === String(feed.id)) return;
    autoPlayedFor.current = String(feed.id);
    const s = usePlayerStore.getState();
    if (s.isPlaying) {
      console.info('[DiaryBGM] 듣던 곡 있음 — 자동 재생 안 함', { feed: String(feed.id).slice(-6) });
      return;
    }
    console.info('[DiaryBGM] 낙서 노래 자동 재생', { feed: String(feed.id).slice(-6), track: String(diarySong.id).slice(-6) });
    playDiaryTrack(diarySong);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [feed?.id, diarySong?.id]);

  // v3.456 [DiaryChorus] 남의 발매 전 곡 = 후렴 30초 조각(메인 플레이어로는 못 들음). 화면을 떠나면 멈추고 듣던 곡 이어 재생.
  const chorusTrackId = useDiaryPreviewStore((s) => s.activeTrackId);
  const isLocked = (t: FeedTrack | null | undefined) => needsChorusClip(t, user?.id);
  function playDiaryTrack(t: FeedTrack) {
    if (isLocked(t) && feed?.id != null) diaryPreview.playChorus(String(feed.id), t);
    else playTrackNow(t);
  }
  useFocusEffect(useCallback(() => () => diaryPreview.stopChorus(), []));

  // 재생 토글 — 현재 곡이면 일시정지/재개, 아니면 그 곡부터 재생(FeedScreen과 동일)
  const handleTrackTap = async (track: FeedTrack) => {
    if (!track?.id) return;
    if (isLocked(track)) {
      if (String(chorusTrackId) === String(track.id)) diaryPreview.stopChorus();
      else { playDiaryTrack(track); void maybePromptReleaseRequest(String(track.id)); } // v3.474 같은 곡엔 한 번만
      return;
    }
    const s = usePlayerStore.getState();
    if (String(s.track?.id) === String(track.id) && s.sound) {
      if (__DEV__) console.info('[FeedDetail] 트랙 토글', { id: track.id, pause: s.isPlaying });
      try {
        if (s.isPlaying) { await s.sound.pauseAsync(); s.setIsPlaying(false); }
        else { await s.sound.playAsync(); s.setIsPlaying(true); }
      } catch (err: any) {
        console.error('[FeedDetail] 토글 실패', { id: track.id, message: err?.message });
      }
      return;
    }
    if (__DEV__) console.info('[FeedDetail] play track inline', { id: track.id });
    // v3.223 ①: 곡 단위 탭 = append(기본) — 피드 트랙 리스트로 큐를 교체하지 않는다(재생목록 보존)
    playTrackNow(track);
  };

  const renderTrackBlock = (track: FeedTrack, key: string) => {
    const stats = trackStats[String(track.id)] || {};
    const rowTrack: RowTrack = { ...track, ...stats } as RowTrack;
    const isCurrent = String(nowId) === String(track.id);
    return (
      <View key={key} style={styles.trackBlockWrap}>
        <TrackRow
          track={rowTrack}
          liked={!!likedMap[String(track.id)]}
          playBadge={(isCurrent && isPlaying) || String(chorusTrackId) === String(track.id) ? 'pause' : 'play'}
          onPress={() => { if (requireLogin()) handleTrackTap(track); }}
          onMore={() => { if (requireLogin()) setActionTrack(rowTrack); }}
        />
        {needsChorusClip(track, user?.id) ? (
          <ReleaseRequestLine trackId={track.id} requireLogin={requireLogin} />
        ) : null}
      </View>
    );
  };

  // v3.232 K8(D2): 어린이는 링크 없는 카드처럼(탭 무반응·'자세히 보기' 숨김) — 카드·이미지는 유지
  const renderItemBlock = (it: FeedItemAttach, key: string) => (
    <TouchableOpacity
      key={key}
      style={styles.itemCard}
      activeOpacity={it.url && !isChild ? 0.7 : 1}
      accessibilityLabel={`아이템 ${it.name || ''}`}
      onPress={() => {
        if (!it.url || isChild) return;
        if (__DEV__) console.info('[FeedDetail] 아이템 링크 열기', { name: it.name });
        Linking.openURL(it.url).catch((err) => console.error('[FeedDetail] 아이템 링크 실패', { url: it.url, message: err?.message }));
      }}
    >
      {it.img
        ? <Image source={{ uri: `${BACKEND_BASE_URL}/api/character/preview/${it.img}` }} style={styles.itemImg} />
        : <View style={[styles.itemImg, styles.itemImgEmpty]}><Feather name="shopping-bag" size={18} color={feedTheme.sub} /></View>}
      <View style={{ flex: 1 }}>
        <AppText variant="caption" tone="accent">{it.category || '아이템'}</AppText>
        <AppText variant="footnote" numberOfLines={2} style={{ color: feedTheme.sub }}>{it.name || ''}</AppText>
      </View>
      {it.url && !isChild ? (
        <View style={styles.itemLink}>
          <AppText variant="caption" tone="accent">자세히 보기</AppText>
          <Feather name="external-link" size={12} color={colors.accent.primary} />
        </View>
      ) : null}
    </TouchableOpacity>
  );

  const renderBlocks = () => {
    const blocks: FeedBlock[] = feed?.blocks || [];
    const rawText = blocks.filter((b) => b.type === 'text' && b.text);
    const itemBlocks = rawText.map((b) => parseItemMarker(b.text)).filter(Boolean) as FeedItemAttach[];
    const trackBlocks = blocks.filter((b) => b.type === 'track' && b.track?.id);
    // v3.389 [Diary]: 일기(서버 diary_date 동반)는 공책 종이 위에 — FeedScreen 과 같은 모양
    // ('이 일기로 노래 만들기' 버튼은 대표 결정 ④A — 기능이 나오면 이 아래에 켠다)
    const isDiary = (feed?.kind || 'feed') === 'feed' && !!feed?.diary_date;
    const otherPlaying = !!diarySong && isPlaying && String(nowId) !== String(diarySong.id) && String(chorusTrackId) !== String(diarySong.id);
    return (
      <View>
        {otherPlaying ? (
          <TouchableOpacity style={styles.diarySongBtn} activeOpacity={0.85} onPress={() => playDiaryTrack(diarySong as FeedTrack)}
            accessibilityLabel="이 낙서의 노래 듣기">
            <Feather name="play-circle" size={18} color="#fff" />
            <AppText style={styles.storySongText} numberOfLines={1}>이 낙서의 노래 듣기 · {diarySong?.title || ''}</AppText>
          </TouchableOpacity>
        ) : null}
        {/* v3.446 [DiaryInline] 글·사진을 쓴 순서대로 — 낙서는 줄 노트 전체 */}
        <FeedBody blocks={blocks} variant="detail" diary={isDiary} fontFamily={nakseoFont} textStyle={[styles.body, { color: feedTheme.sub }]} />
        {trackBlocks.map((b, i) => renderTrackBlock(b.track as FeedTrack, `tr${i}`))}
        {itemBlocks.map((it, i) => renderItemBlock(it, `it${i}`))}
        {/* v3.410 [StorySong] 내 낙서 → 재료 담기(글·사진·기분·날짜 그대로, 완성곡은 이 낙서에 붙는다) */}
        {DIARY_SONG_ENABLED && storySongOn && isDiary && user?.id && feed?.author_id === user.id && !trackBlocks.length ? (
          <TouchableOpacity
            style={styles.storySongBtn}
            activeOpacity={0.85}
            accessibilityLabel="이 낙서로 노래 만들기"
            onPress={() => startStorySongFromFeed(navigation, feed, { fromRootModal: true })}
          >
            <Feather name="music" size={16} color="#fff" />
            <View style={{ flex: 1 }}>
              <AppText style={styles.storySongText}>이 낙서로 노래 만들기</AppText>
              <AppText style={styles.storySongSub}>먼저 내 마음을 들여다봐요 · 무료</AppText>
            </View>
            <Feather name="chevron-right" size={16} color="#fff" />
          </TouchableOpacity>
        ) : null}
      </View>
    );
  };

  return (
    <View style={styles.container}>
      {loading ? (
        <ActivityIndicator size="large" color={colors.accent.primary} style={styles.spinner} />
      ) : notFound || !feed ? (
        <EmptyState title="글을 찾을 수 없어요" hint="삭제되었거나 공개 범위가 바뀐 글일 수 있어요" />
      ) : (
        <ScrollView contentContainerStyle={styles.list}>
          <FeedCard
            feed={feed}
            requireLogin={requireLogin}
            onPressAuthor={() => {
              if (!requireLogin()) return;
              if (feed.author_id) {
                navigation.navigate('UserChannel', { authorId: feed.author_id, name: feed.author_nickname });
              }
            }}
            onDeleted={() => navigation.goBack()}
            renderBlocks={renderBlocks}
          />
        </ScrollView>
      )}

      {/* ⋮ 액션 시트 — 피드 탭과 동일(재생/좋아요/재생목록/플레이리스트) */}
      <TrackActionSheet
        track={actionTrack}
        onClose={() => setActionTrack(null)}
        onPlay={(t) => handleTrackTap(t as FeedTrack)}
        onLikeChanged={(trackId, delta) => setTrackStats((prev) => ({
          ...prev,
          [trackId]: { ...prev[trackId], like_count: Math.max(0, (prev[trackId]?.like_count ?? 0) + delta) },
        }))}
      />
    </View>
  );
}

const styles = StyleSheet.create({
  container: { flex: 1, backgroundColor: colors.bg.deepest },
  spinner: { marginTop: spacing.huge },
  list: { paddingVertical: spacing.lg, paddingHorizontal: spacing.md, paddingBottom: 120 },
  body: { marginTop: spacing.sm },
  // v3.389 [Diary] 공책 종이 — FeedScreen paper 와 같은 값
  paper: {
    marginTop: spacing.sm, backgroundColor: '#f6f1ff', borderRadius: radius.md,
    paddingVertical: spacing.sm, paddingHorizontal: spacing.md, gap: spacing.xs,
  },
  paperText: { color: colors.bg.surface2, lineHeight: 24 },
  trackBlockWrap: {
    marginTop: spacing.md, backgroundColor: feedTheme.field,
    borderRadius: radius.lg, overflow: 'hidden',
  },
  itemCard: {
    marginTop: spacing.md, backgroundColor: feedTheme.field,
    borderRadius: radius.lg, flexDirection: 'row', alignItems: 'center',
    gap: spacing.md, padding: spacing.md,
  },
  itemImg: { width: 48, height: 48, borderRadius: radius.md, backgroundColor: 'rgba(255,255,255,0.06)' },
  itemImgEmpty: { alignItems: 'center', justifyContent: 'center' },
  itemLink: { flexDirection: 'row', alignItems: 'center', gap: 4 },
  // v3.410 [StorySong]
  storySongBtn: {
    flexDirection: 'row', alignItems: 'center', gap: spacing.sm, marginTop: spacing.md,
    paddingVertical: spacing.md, paddingHorizontal: spacing.md, borderRadius: radius.lg, backgroundColor: colors.accent.primaryDim,
  },
  storySongText: { color: '#fff', fontSize: 14, fontWeight: '800' },
  storySongSub: { color: 'rgba(255,255,255,0.85)', fontSize: 11, marginTop: 1 },
  diarySongBtn: {
    flexDirection: 'row', alignItems: 'center', gap: spacing.sm, marginBottom: spacing.sm,
    paddingVertical: spacing.sm, paddingHorizontal: spacing.md, borderRadius: radius.lg, backgroundColor: colors.accent.primaryDim,
  },
});

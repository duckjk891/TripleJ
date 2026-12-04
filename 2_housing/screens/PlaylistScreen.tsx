import { useState, useCallback } from 'react';
import { useFocusEffect } from '@react-navigation/native';
import {
  StyleSheet,
  View,
  Text,
  FlatList,
  TouchableOpacity,
  ActivityIndicator,
  RefreshControl,
  Image,
  TextInput,
  KeyboardAvoidingView,
  ScrollView,
} from 'react-native';
import AppModal from '../components/AppModal'; // v3.400 iOS 창 겹침·팝업 무반응 방지
import { Feather } from '@expo/vector-icons';
import { showAlert } from '../utils/appAlert';
import api, { BACKEND_BASE_URL } from '../services/api';
import { useAuthStore } from '../stores/authStore';
import { usePlayerStore } from '../stores/playerStore';
import { colors } from '../theme/colors';
import { AppText, EmptyState, Button } from '../components/ui';
import LoginPrompt from '../components/LoginPrompt';
import TrackRow from '../components/TrackRow';
import TrackActionSheet from '../components/TrackActionSheet';
// v3.213: 플레이리스트 튜토리얼 완전 제거(사용자 확정 스펙 — 스텝·오버레이·seen 키 정리)
import { useLikesStore } from '../stores/likesStore';
import SortableTrackList from '../components/SortableTrackList';
import { trackCoverUri } from '../utils/coverUri';

interface Playlist {
  id: string;
  name: string;
  title?: string;
  track_count?: number;
  description?: string;
  created_at?: string;
  cover_images?: string[]; // 내부 상위 4곡 커버 (프론트에서 부가 로드)
  // v3.247(서버 확정): 모든 항목에 내려옴 — 개인 플리는 null(구서버는 필드 없음 → 동일하게 falsy)
  club_id?: string | null;
  club_name?: string | null;
}

function getCoverUrl(img: string): string {
  return `${BACKEND_BASE_URL}/api/upload/cover-preview/${encodeURIComponent(img)}?w=320`;
}

export default function PlaylistScreen({ navigation }: any) {
  const { user } = useAuthStore();
  const { track: playingTrack } = usePlayerStore();
  const [playlists, setPlaylists] = useState<Playlist[]>([]);
  const [loading, setLoading] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [selectedPlaylist, setSelectedPlaylist] = useState<Playlist | null>(null);
  const [playlistTracks, setPlaylistTracks] = useState<any[]>([]);
  const [loadingTracks, setLoadingTracks] = useState(false);
  const [showRenameModal, setShowRenameModal] = useState(false);
  const [renameText, setRenameText] = useState('');
  const [actionTrack, setActionTrack] = useState<any | null>(null); // ⋮ 더보기 대상
  const likedMap = useLikesStore((s) => s.liked);
  // v3.460 [PlOrder] 순서 바꾸기 모드 — 손잡이를 끌어 놓을 때마다 서버에 전체 순서 저장(오리쟁이 12-01 신고 6b0e56b9)
  const [sorting, setSorting] = useState(false);
  const [dragging, setDragging] = useState(false);

  const handleReorder = async (from: number, to: number) => {
    if (!selectedPlaylist) return;
    const prev = playlistTracks;
    const next = [...prev];
    const [moved] = next.splice(from, 1);
    next.splice(to, 0, moved);
    setPlaylistTracks(next); // 먼저 옮겨 보여 주고, 실패하면 되돌림
    try {
      await api.put(`/playlists/${selectedPlaylist.id}/order`, {
        track_ids: next.map((t: any) => String(t.id || t.track_id)),
      });
      if (__DEV__) console.info('[PlOrder] saved', { from, to, n: next.length });
    } catch (e: any) {
      const status = e?.response?.status;
      console.warn('[PlOrder] save failed', { status, from, to });
      if (status === 409) {
        showAlert('알림', '그사이 곡 목록이 바뀌었어요. 새로 불러왔으니 다시 옮겨 주세요.');
        fetchPlaylistTracks(selectedPlaylist.id);
      } else {
        setPlaylistTracks(prev);
        showAlert('오류', '순서를 저장하지 못했어요. 잠시 후 다시 해 주세요.');
      }
    }
  };

  const fetchPlaylists = useCallback(async () => {
    if (!user) return;
    setLoading(true);
    try {
      const res = await api.get('/playlists/');
      const raw: Playlist[] = res.data.playlists || res.data || [];
      setPlaylists(raw); // 기본 목록 먼저 렌더
      // 각 플레이리스트의 상위 4곡 커버 병렬 로드 (실패해도 카드는 유지)
      const enriched = await Promise.all(
        raw.map(async (p) => {
          try {
            const detail = await api.get(`/playlists/${p.id}`);
            const tracks: any[] = detail.data.tracks || [];
            const cover_images = tracks
              .map((t: any) => t.cover_image || t.cover_image_url)
              .filter(Boolean)
              .slice(0, 4);
            return { ...p, cover_images };
          } catch {
            return { ...p, cover_images: [] };
          }
        })
      );
      setPlaylists(enriched);
    } catch {
      // Backend not available
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }, [user]);

  useFocusEffect(
    useCallback(() => {
      if (user) fetchPlaylists();
    }, [user])
  );

  const handleRefresh = () => {
    setRefreshing(true);
    if (selectedPlaylist) {
      fetchPlaylistTracks(selectedPlaylist.id);
    } else {
      fetchPlaylists();
    }
  };

  const fetchPlaylistTracks = async (playlistId: string) => {
    setLoadingTracks(true);
    try {
      const res = await api.get(`/playlists/${playlistId}`);
      setPlaylistTracks(res.data.tracks || []);
    } catch {
      setPlaylistTracks([]);
    } finally {
      setLoadingTracks(false);
      setRefreshing(false);
    }
  };

  const handleDeletePlaylist = (playlist: Playlist) => {
    showAlert('플레이리스트 삭제', `"${playlist.name || playlist.title}"을(를) 삭제하시겠습니까?`, [
      { text: '취소', style: 'cancel' },
      { text: '삭제', style: 'destructive', onPress: async () => {
        try {
          await api.delete(`/playlists/${playlist.id}`);
          setPlaylists((prev) => prev.filter((p) => p.id !== playlist.id));
        } catch { showAlert('오류', '삭제에 실패했습니다.'); }
      }},
    ]);
  };

  const handleRenamePlaylist = async () => {
    if (!selectedPlaylist || !renameText.trim()) return;
    try {
      await api.put(`/playlists/${selectedPlaylist.id}`, { title: renameText.trim() });
      setSelectedPlaylist({ ...selectedPlaylist, name: renameText.trim(), title: renameText.trim() });
      setPlaylists((prev) => prev.map((p) => p.id === selectedPlaylist.id ? { ...p, name: renameText.trim(), title: renameText.trim() } : p));
      setShowRenameModal(false);
    } catch { showAlert('오류', '이름 변경에 실패했습니다.'); }
  };

  const handleRemoveTrackFromPlaylist = (trackId: string) => {
    if (!selectedPlaylist) return;
    showAlert('곡 삭제', '이 곡을 플레이리스트에서 제거하시겠습니까?', [
      { text: '취소', style: 'cancel' },
      { text: '제거', style: 'destructive', onPress: async () => {
        try {
          await api.delete(`/playlists/${selectedPlaylist.id}/tracks/${trackId}`);
          setPlaylistTracks((prev) => prev.filter((t: any) => String(t.id || t.track_id) !== trackId));
        } catch { showAlert('오류', '제거에 실패했습니다.'); }
      }},
    ]);
  };

  const handlePlaylistPress = (playlist: Playlist) => {
    setSorting(false);
    setSelectedPlaylist(playlist);
    fetchPlaylistTracks(playlist.id);
  };

  const renderPlaylist = ({ item }: { item: Playlist }) => {
    const covers = item.cover_images || [];
    const hasCovers = covers.length > 0;
    return (
      <TouchableOpacity
        style={styles.playlistItem}
        activeOpacity={0.7}
        onPress={() => handlePlaylistPress(item)}
        onLongPress={() => handleDeletePlaylist(item)}
      >
        {hasCovers ? (
          <View style={styles.playlistMosaic}>
            {[0, 1, 2, 3].map((i) => {
              const c = covers[i];
              return (
                <View key={i} style={styles.mosaicCell}>
                  {c ? (
                    <Image source={{ uri: getCoverUrl(c) }} style={styles.mosaicImg} />
                  ) : (
                    <View style={[styles.mosaicImg, { backgroundColor: colors.bg.surface2 }]} />
                  )}
                </View>
              );
            })}
          </View>
        ) : (
          <View style={styles.playlistIcon}>
            <Feather name="music" size={22} color={colors.accent.primary} />
          </View>
        )}
        <View style={styles.playlistInfo}>
          {/* v3.247: 클럽 공유 플리 — Feather users 소형 배지 + 클럽명 부제로 개인 플리와 구분 */}
          <View style={styles.playlistNameRow}>
            <AppText style={styles.playlistName} numberOfLines={1}>{item.name || item.title}</AppText>
            {item.club_id ? <Feather name="users" size={12} color={colors.text.muted} /> : null}
          </View>
          {item.club_id ? (
            <AppText style={styles.playlistDesc} numberOfLines={1}>{item.club_name || '클럽 공유 플레이리스트'}</AppText>
          ) : item.description ? (
            <AppText style={styles.playlistDesc} numberOfLines={1}>{item.description}</AppText>
          ) : null}
          <AppText style={styles.playlistCount}>
            {item.track_count != null ? `${item.track_count}곡` : `${covers.length}곡`}
          </AppText>
        </View>
      </TouchableOpacity>
    );
  };

  // 행 디자인은 차트·검색과 동일한 공용 TrackRow (순위 개념 없어 좌측 순번은 비움)
  const playTrack = (item: any) => {
    // 플레이리스트에서 재생 → 그 플레이리스트가 곧 재생목록이 된다(큐 교체).
    const idx = playlistTracks.findIndex((t: any) => (t.id || t.track_id) === (item.id || item.track_id));
    // v3.253 [CrewRecog]: 내 목록의 크루 공유 플리(club_id 있음) 재생 = 귀속 태그만 설정.
    // 내 목록에 있는 크루 플리 = 내가 그 크루의 멤버 — play-start(비멤버 전용)는 호출하지 않는다.
    const src = selectedPlaylist?.club_id
      ? { type: 'club_playlist' as const, playlist_id: String(selectedPlaylist.id), club_id: String(selectedPlaylist.club_id) }
      : null;
    usePlayerStore.getState().setQueue(playlistTracks, src);
    usePlayerStore.getState().setCurrentIndex(idx >= 0 ? idx : 0);
    if (__DEV__) console.info('[PlaylistScreen] 플레이리스트 재생(큐 교체)', { playIndex: idx >= 0 ? idx : 0, len: playlistTracks.length, crewSource: src ? src.playlist_id : null });
    navigation.navigate('Player', { track: item });
  };

  const renderTrack = ({ item }: { item: any }) => (
    <TrackRow
      track={{ ...item, id: String(item.id || item.track_id) }}
      liked={!!likedMap[String(item.id || item.track_id)]}
      onPress={() => playTrack(item)}
      onMore={() => setActionTrack(item)}
    />
  );

  return (
    <View style={styles.container}>
      {loading ? (
        <ActivityIndicator size="large" color={colors.accent.primary} style={{ marginTop: 40 }} />
      ) : !user ? (
        <View style={{ flex: 1, justifyContent: 'center', alignItems: 'center' }}>
          <LoginPrompt
            title="나만의 플레이리스트"
            desc={'좋아하는 곡을 모아서\n나만의 플레이리스트를 만들어보세요!'}
            onPress={() => navigation.navigate('Settings')}
          />
        </View>
      ) : selectedPlaylist ? (
        // 플레이리스트 상세 - 곡 목록
        <View style={{ flex: 1 }}>
          <View style={{ flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center', paddingHorizontal: 20, paddingVertical: 12 }}>
            <TouchableOpacity onPress={() => { setSorting(false); setSelectedPlaylist(null); setPlaylistTracks([]); }} style={{ flexDirection: 'row', alignItems: 'center', gap: 4 }}>
              <Feather name="arrow-left" size={16} color={colors.accent.primary} />
              <AppText style={{ color: colors.accent.primary, fontSize: 14 }}>목록으로</AppText>
            </TouchableOpacity>
            {sorting ? (
              <TouchableOpacity onPress={() => setSorting(false)} accessibilityLabel="순서 바꾸기 끝내기">
                <AppText style={{ color: colors.accent.primary, fontSize: 14, fontWeight: '700' }}>완료</AppText>
              </TouchableOpacity>
            ) : (
              <View style={{ flexDirection: 'row', alignItems: 'center', gap: 16 }}>
                {playlistTracks.length > 1 ? (
                  <TouchableOpacity onPress={() => setSorting(true)} accessibilityLabel="곡 순서 바꾸기">
                    <AppText style={{ color: colors.text.secondary, fontSize: 13 }}>순서 바꾸기</AppText>
                  </TouchableOpacity>
                ) : null}
                <TouchableOpacity onPress={() => { setRenameText(selectedPlaylist.name || selectedPlaylist.title || ''); setShowRenameModal(true); }}>
                  <AppText style={{ color: colors.text.secondary, fontSize: 13 }}>이름 변경</AppText>
                </TouchableOpacity>
              </View>
            )}
          </View>
          <AppText style={{ paddingHorizontal: 20, fontSize: 20, fontWeight: 'bold', color: colors.text.primary, marginBottom: 12 }}>{selectedPlaylist.name || selectedPlaylist.title}</AppText>
          <AppText style={{ paddingHorizontal: 20, fontSize: 12, color: colors.text.muted, marginBottom: 12 }}>
            {sorting
              ? `${playlistTracks.length}곡 · 오른쪽 ≡ 를 잡고 위아래로 끌어 순서를 바꿔요`
              : `${playlistTracks.length}곡 · 곡 오른쪽 ⋮ 에서 삭제`}
          </AppText>
          {loadingTracks ? (
            <ActivityIndicator size="large" color={colors.accent.primary} style={{ marginTop: 20 }} />
          ) : sorting && playlistTracks.length > 0 ? (
            <ScrollView scrollEnabled={!dragging} contentContainerStyle={{ paddingBottom: playingTrack ? 140 : 80 }}>
              <SortableTrackList
                data={playlistTracks}
                coverUri={(t) => trackCoverUri(t, 160)}
                onReorder={handleReorder}
                onDragging={setDragging}
              />
            </ScrollView>
          ) : playlistTracks.length > 0 ? (
            <FlatList
              data={playlistTracks}
              keyExtractor={(item) => String(item.id || item.track_id)}
              renderItem={renderTrack}
              contentContainerStyle={{ paddingBottom: playingTrack ? 140 : 80 }}
              refreshControl={<RefreshControl refreshing={refreshing} onRefresh={handleRefresh} tintColor={colors.accent.primary} />}
            />
          ) : (
            <EmptyState title="이 플레이리스트에 곡이 없어요" />
          )}
        </View>
      ) : playlists.length > 0 ? (
        <FlatList
          data={playlists}
          keyExtractor={(item) => item.id}
          renderItem={renderPlaylist}
          contentContainerStyle={{ paddingBottom: playingTrack ? 140 : 80 }}
          refreshControl={<RefreshControl refreshing={refreshing} onRefresh={handleRefresh} tintColor={colors.accent.primary} colors={[colors.accent.primary]} />}
        />
      ) : (
        <EmptyState icon={<Feather name="music" size={44} color={colors.text.muted} />} title="담은 곡이 없습니다" hint="차트에서 곡을 담아보세요!" />
      )}
      {/* 이름 변경 모달 */}
      <AppModal visible={showRenameModal} transparent animationType="fade" onRequestClose={() => setShowRenameModal(false)}>
        {/* v3.196: Modal 내부는 adjustResize 미보장 → KAV(양 플랫폼 "padding")로 키보드 가림 해소(ReportModal 패턴) */}
        <KeyboardAvoidingView style={{ flex: 1 }} behavior="padding" pointerEvents="box-none">
        {/* v3.274 [49]: 카드 내부(제목·여백·웹 입력칸) 탭이 닫기로 흡수되던 결함 — 백드롭을 형제 absoluteFill 로 분리(AnswerEditModal 패턴) */}
        <View style={{ flex: 1, justifyContent: 'center', alignItems: 'center' }}>
          <TouchableOpacity style={[StyleSheet.absoluteFill, { backgroundColor: 'rgba(0,0,0,0.6)' }]} activeOpacity={1} onPress={() => setShowRenameModal(false)} accessibilityLabel="이름 변경 닫기" />
          <View style={{ backgroundColor: colors.bg.surface1, borderRadius: 16, padding: 20, width: '80%' }}>
            <AppText style={{ fontSize: 16, fontWeight: 'bold', color: colors.text.primary, marginBottom: 12 }}>플레이리스트 이름 변경</AppText>
            <TextInput
              style={{ backgroundColor: colors.bg.deepest, borderRadius: 10, padding: 12, color: colors.text.primary, borderWidth: 1, borderColor: colors.border.subtle, marginBottom: 16 }}
              value={renameText}
              onChangeText={setRenameText}
              placeholder="새 이름"
              placeholderTextColor={colors.text.muted}
              autoFocus
            />
            <View style={{ flexDirection: 'row', gap: 8 }}>
              <View style={{ flex: 1 }}>
                <Button label="취소" variant="tonal" fullWidth onPress={() => setShowRenameModal(false)} />
              </View>
              <View style={{ flex: 1 }}>
                <Button label="변경" fullWidth onPress={handleRenamePlaylist} />
              </View>
            </View>
          </View>
        </View>
        </KeyboardAvoidingView>
      </AppModal>

      {/* 곡 더보기(⋮) — 차트·검색과 동일한 공용 시트 + 이 화면 고유의 '플레이리스트에서 제거' */}
      <TrackActionSheet
        track={actionTrack ? { ...actionTrack, id: String(actionTrack.id || actionTrack.track_id) } : null}
        onClose={() => setActionTrack(null)}
        onPlay={(t) => playTrack(t)}
        onLikeChanged={(trackId, delta) => setPlaylistTracks((prev) => prev.map((t: any) =>
          String(t.id || t.track_id) === trackId ? { ...t, like_count: Math.max(0, (t.like_count ?? 0) + delta) } : t))}
        extraItems={selectedPlaylist ? [{
          icon: 'trash-2',
          label: '이 플레이리스트에서 제거',
          danger: true,
          onPress: (t) => handleRemoveTrackFromPlaylist(String(t.id)),
        }] : undefined}
      />

    </View>
  );
}

const styles = StyleSheet.create({
  container: {
    flex: 1,
    backgroundColor: colors.bg.deepest,
  },
  playlistItem: {
    flexDirection: 'row',
    alignItems: 'center',
    paddingHorizontal: 20,
    paddingVertical: 14,
    borderBottomWidth: 1,
    borderBottomColor: colors.bg.surface1,
  },
  playlistIcon: {
    width: 52,
    height: 52,
    borderRadius: 8,
    backgroundColor: colors.bg.surface1,
    justifyContent: 'center',
    alignItems: 'center',
    marginRight: 14,
  },
  playlistMosaic: {
    width: 52,
    height: 52,
    borderRadius: 8,
    overflow: 'hidden',
    flexDirection: 'row',
    flexWrap: 'wrap',
    marginRight: 14,
    backgroundColor: colors.bg.surface1,
  },
  mosaicCell: {
    width: '50%',
    height: '50%',
  },
  mosaicImg: {
    width: '100%',
    height: '100%',
  },
  playlistInfo: {
    flex: 1,
  },
  // v3.247: 이름 + users 배지 한 줄(이름이 길면 이름만 말줄임)
  playlistNameRow: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 6,
  },
  trackItem: {
    flexDirection: 'row' as const,
    alignItems: 'center' as const,
    paddingHorizontal: 20,
    paddingVertical: 12,
    borderBottomWidth: 1,
    borderBottomColor: colors.bg.surface1,
  },
  trackCover: {
    width: 48,
    height: 48,
    borderRadius: 8,
  },
  playlistName: {
    fontSize: 16,
    fontWeight: '600',
    color: colors.text.primary,
    marginBottom: 2,
    flexShrink: 1, // v3.247: users 배지와 한 줄 배치 — 긴 이름은 말줄임
  },
  playlistDesc: {
    fontSize: 13,
    color: colors.text.secondary,
    marginBottom: 2,
  },
  playlistCount: {
    fontSize: 12,
    color: colors.text.muted,
  },
  emptyContainer: {
    flex: 1,
    justifyContent: 'center',
    alignItems: 'center',
    paddingBottom: 100,
  },
  emptyIcon: {
    fontSize: 64,
    color: colors.border.subtle,
    marginBottom: 16,
  },
  emptyText: {
    fontSize: 16,
    color: colors.text.muted,
    marginBottom: 8,
  },
  emptyHint: {
    fontSize: 13,
    color: colors.border.default,
  },
  promoIcon: {
    fontSize: 48,
    marginBottom: 16,
  },
  promoTitle: {
    fontSize: 20,
    fontWeight: 'bold',
    color: colors.text.primary,
    marginBottom: 12,
  },
  promoDesc: {
    fontSize: 15,
    color: colors.text.secondary,
    textAlign: 'center',
    lineHeight: 24,
    marginBottom: 28,
  },
  loginButton: {
    backgroundColor: colors.accent.primary,
    borderRadius: 24,
    paddingVertical: 14,
    paddingHorizontal: 40,
  },
  loginButtonText: {
    color: colors.text.primary,
    fontSize: 16,
    fontWeight: 'bold',
  },
});

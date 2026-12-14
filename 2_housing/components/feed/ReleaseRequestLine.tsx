// [ReleaseRequest] v3.474 낙서장 카드의 발매 전 곡 안내 + 작은 [발매 요청] 버튼(대표 12-14)
import { View, TouchableOpacity, StyleSheet } from 'react-native';
import { AppText } from '../ui';
import { colors } from '../../theme/colors';
import { sendReleaseRequest, useReleaseRequestStore } from '../../services/releaseRequest';

interface Props {
  trackId: string | number;
  /** 비로그인이면 로그인 안내를 띄우고 false 를 돌려준다 */
  requireLogin: () => boolean;
}

export default function ReleaseRequestLine({ trackId, requireLogin }: Props) {
  const id = String(trackId);
  const done = useReleaseRequestStore((s) => !!s.done[id]);
  const busy = useReleaseRequestStore((s) => !!s.busy[id]);
  return (
    <View style={styles.row}>
      <AppText variant="caption" style={styles.note}>아직 발매 전 곡이라 후렴만 들을 수 있어요</AppText>
      <TouchableOpacity
        style={[styles.chip, done && styles.chipDone]}
        disabled={done || busy}
        onPress={() => { if (requireLogin()) void sendReleaseRequest(id); }}
        accessibilityLabel={done ? '발매 요청함' : '발매 요청'}
      >
        <AppText variant="caption" style={[styles.chipText, done && styles.chipTextDone]}>
          {done ? '요청했어요 ✓' : busy ? '...' : '발매 요청'}
        </AppText>
      </TouchableOpacity>
    </View>
  );
}

const styles = StyleSheet.create({
  row: { flexDirection: 'row', alignItems: 'center', marginTop: 4, marginLeft: 4, gap: 8, flexWrap: 'wrap' },
  note: { color: colors.text.secondary, flexShrink: 1 },
  chip: {
    paddingHorizontal: 10, paddingVertical: 3, borderRadius: 999,
    backgroundColor: 'rgba(124,58,237,0.12)', marginBottom: 4,
  },
  chipDone: { backgroundColor: 'transparent' },
  chipText: { color: colors.accent.primary, fontWeight: '700' },
  chipTextDone: { color: colors.text.muted, fontWeight: '600' },
});

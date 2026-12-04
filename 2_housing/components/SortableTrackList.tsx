// v3.460 [PlOrder] 플레이리스트 곡 순서 바꾸기 — 오른쪽 손잡이(≡)를 잡고 위아래로 끌어 놓으면 onReorder(from,to).
// DraggableQueue(재생목록) 와 같은 방식: 외부 라이브러리 없이 PanResponder, 고정 행 높이, index별 responder 캐시
// (제스처 도중 재생성되면 terminate 되므로 렌더마다 만들지 않는다). 끄는 동안 바깥 스크롤을 멈추도록 onDragging 알림.
import { useRef, useState } from 'react';
import { View, Animated, PanResponder, Image, StyleSheet } from 'react-native';
import { Feather } from '@expo/vector-icons';
import { AppText } from './ui';
import { colors } from '../theme/colors';
import { artistLine } from '../utils/artistLine';

export const SORT_ROW_H = 64;

interface Props {
  data: any[];
  coverUri: (t: any) => string | null;
  onReorder: (from: number, to: number) => void;
  onDragging?: (dragging: boolean) => void;
}

export default function SortableTrackList({ data, coverUri, onReorder, onDragging }: Props) {
  const [dragIndex, setDragIndex] = useState(-1);
  const [target, setTarget] = useState(-1);
  const dragY = useRef(new Animated.Value(0)).current;
  const dragIndexRef = useRef(-1);
  const targetRef = useRef(-1);

  const lenRef = useRef(data.length); lenRef.current = data.length;
  const onReorderRef = useRef(onReorder); onReorderRef.current = onReorder;
  const onDraggingRef = useRef(onDragging); onDraggingRef.current = onDragging;

  const reset = () => {
    dragIndexRef.current = -1; targetRef.current = -1;
    setDragIndex(-1); setTarget(-1); dragY.setValue(0);
    onDraggingRef.current?.(false);
  };
  const resetRef = useRef(reset); resetRef.current = reset;

  const respondersRef = useRef<Record<number, any>>({});
  const getResponder = (index: number) => {
    if (respondersRef.current[index]) return respondersRef.current[index];
    const pr = PanResponder.create({
      onStartShouldSetPanResponder: () => true,
      onStartShouldSetPanResponderCapture: () => true,
      onMoveShouldSetPanResponder: () => true,
      onMoveShouldSetPanResponderCapture: () => true,
      onPanResponderTerminationRequest: () => false, // 끄는 중 스크롤이 제스처를 빼앗지 않게
      onPanResponderGrant: () => {
        dragIndexRef.current = index; targetRef.current = index;
        setDragIndex(index); setTarget(index); dragY.setValue(0);
        onDraggingRef.current?.(true);
      },
      onPanResponderMove: (_e, g) => {
        dragY.setValue(g.dy);
        const raw = index + Math.round(g.dy / SORT_ROW_H);
        const clamped = Math.max(0, Math.min(lenRef.current - 1, raw));
        if (clamped !== targetRef.current) { targetRef.current = clamped; setTarget(clamped); }
      },
      onPanResponderRelease: () => {
        const from = dragIndexRef.current, to = targetRef.current;
        resetRef.current();
        if (from !== to && from >= 0 && to >= 0) {
          if (__DEV__) console.info('[PlOrder] drop', { from, to });
          onReorderRef.current(from, to);
        }
      },
      onPanResponderTerminate: () => resetRef.current(),
    });
    respondersRef.current[index] = pr;
    return pr;
  };

  const shiftFor = (i: number): number => {
    const d = dragIndex, t = target;
    if (d < 0 || i === d) return 0;
    if (d < t && i > d && i <= t) return -SORT_ROW_H;
    if (d > t && i >= t && i < d) return SORT_ROW_H;
    return 0;
  };

  return (
    <View style={{ height: data.length * SORT_ROW_H }}>
      {data.map((t: any, i: number) => {
        const isDragging = i === dragIndex;
        const rowStyle = isDragging
          ? { top: i * SORT_ROW_H, transform: [{ translateY: dragY }], zIndex: 20, elevation: 8 }
          : { top: i * SORT_ROW_H, transform: [{ translateY: shiftFor(i) }], zIndex: 0 };
        const uri = coverUri(t);
        return (
          <Animated.View key={String(t?.id || t?.track_id)} style={[styles.row, isDragging && styles.rowDragging, rowStyle]}>
            <AppText variant="footnote" tone="muted" style={styles.idx}>{i + 1}</AppText>
            {uri
              ? <Image source={{ uri }} style={styles.cover} />
              : <View style={[styles.cover, { backgroundColor: colors.bg.surface2 }]} />}
            <View style={{ flex: 1 }}>
              <AppText variant="body" numberOfLines={1}>{t?.title || '제목 없음'}</AppText>
              <AppText variant="caption" tone="muted" numberOfLines={1}>{artistLine(t, { fallback: '아티스트' })}</AppText>
            </View>
            <View style={styles.handle} {...getResponder(i).panHandlers} accessibilityLabel="순서 바꾸기 손잡이 — 잡고 위아래로 끌기">
              <Feather name="menu" size={22} color={colors.text.secondary} />
            </View>
          </Animated.View>
        );
      })}
    </View>
  );
}

const styles = StyleSheet.create({
  row: {
    position: 'absolute', left: 0, right: 0, height: SORT_ROW_H,
    flexDirection: 'row', alignItems: 'center', gap: 12, paddingLeft: 16,
    borderBottomWidth: StyleSheet.hairlineWidth, borderBottomColor: colors.border.subtle,
    backgroundColor: colors.bg.deepest,
  },
  rowDragging: {
    backgroundColor: colors.bg.surface2,
    borderRadius: 10, borderBottomWidth: 0,
    shadowColor: '#000', shadowOffset: { width: 0, height: 4 }, shadowOpacity: 0.35, shadowRadius: 8,
  },
  idx: { width: 22, textAlign: 'center' },
  cover: { width: 44, height: 44, borderRadius: 8 },
  handle: { paddingHorizontal: 18, paddingVertical: 18 },
});

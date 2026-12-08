// v3.464 [LyricsFullEdit] 전체 화면 가사 편집(대표 12-08 추천안).
// 지유 12-07 DM — 결과 화면 안 '전체 편집' 칸이 화면보다 길어지면(안드로이드는 칸 위를 끌면 칸 안 글만 움직임)
// [완료]·[저장]까지 갈 수 없었고, 화면을 나가면 고친 가사가 사라졌다.
//  · 위 [취소]·[저장] 고정, 그 아래 곡 구성 버튼(곡 순서·같은 이름은 번호: 후렴1·후렴2) → 누르면 그 구성으로 이동,
//    내리면 지금 보는 구성 버튼이 밝아진다.
//  · 구성마다 입력칸(칸 자체는 스크롤 안 함 → 어디를 끌어도 화면이 내려감). 태그가 없으면 입력칸 하나.
//  · 같은 가사 후렴을 고치고 칸을 벗어나면 "같은 후렴도 똑같이 바꿀까요?" [같이 바꾸기][이것만].
//  · 적는 대로 자동 보관(stores/lyricsEditDraftStore) — 다시 열면 이어서. 저장·버리기 때 지움.
// 화면이 이 컴포넌트를 본문 대신 렌더한다(화면의 KeyboardAvoid 안 — 키보드 피하기는 화면 것 그대로, RN Modal 안 씀).
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  BackHandler,
  Platform,
  ScrollView,
  StyleSheet,
  TextInput,
  TouchableOpacity,
  View,
  type NativeScrollEvent,
  type NativeSyntheticEvent,
} from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';
import { AppText } from '../ui';
import { colors } from '../../theme/colors';
import { showAlert } from '../../utils/appAlert';
import { parseLyricsSections, updateSectionBody, linkedIndices, type LyricsSection } from '../../utils/lyricsSections';
import {
  activeSectionIndex,
  buildLyricsText,
  chipLabels,
  inputHeightFor,
  peerChipNames,
  shouldRestoreDraft,
} from '../../utils/lyricsFullEdit';
import { useLyricsEditDraftStore } from '../../stores/lyricsEditDraftStore';

const LINE_H = 26;
const PAD = 12;
const IS_WEB = Platform.OS === 'web';

interface Props {
  /** 편집을 시작할 때의 가사(원본) */
  value: string;
  /** 자동 보관 칸 이름(화면별) */
  draftKey: string;
  onSave: (text: string) => void;
  onCancel: () => void;
  /** 위 여백(화면이 자체 상단 여백을 쓰는 경우 insets.top 포함 여부) */
  topInset?: boolean;
}

interface SyncPrompt { idx: number; peers: number[] }

export default function LyricsFullEditor({ value, draftKey, onSave, onCancel, topInset = true }: Props) {
  const insets = useSafeAreaInsets();

  // ── 처음 상태: 보관본이 있으면 이어서 ──
  const [init] = useState(() => {
    const d = useLyricsEditDraftStore.getState().draft;
    const restore = shouldRestoreDraft(d, draftKey, value);
    const text = restore && d ? d.text : value;
    const parsed = parseLyricsSections(text || '');
    return { restored: restore, preamble: parsed.preamble, sections: parsed.sections };
  });
  const [preamble, setPreamble] = useState(init.preamble);
  const [sections, setSections] = useState<LyricsSection[]>(init.sections);
  const [showRestored, setShowRestored] = useState(init.restored);
  const [syncPrompt, setSyncPrompt] = useState<SyncPrompt | null>(null);
  const [active, setActive] = useState(0);
  // v3.464b '한 칸으로 보기'(대표 12-08 "완전히 하나로"): 구성 이름([Verse 3] 등)까지 통째로 고치는 한 칸 입력.
  const [mode, setMode] = useState<'sections' | 'raw'>('sections');
  const [rawText, setRawText] = useState('');

  const hasSections = mode === 'sections' && sections.length > 0;
  const chips = useMemo(() => chipLabels(sections), [sections]);
  const sectionText = useMemo(() => buildLyricsText(preamble, sections), [preamble, sections]);
  const text = mode === 'raw' ? rawText : sectionText;

  const toRaw = () => {
    setRawText(sectionText);
    setSyncPrompt(null);
    setMode('raw');
    scrollRef.current?.scrollTo({ y: 0, animated: false });
    console.info('[LyricsFullEdit] mode raw');
  };
  const toSections = () => {
    const parsed = parseLyricsSections(rawText || '');
    sectionYRef.current = [];
    chipXRef.current = [];
    setPreamble(parsed.preamble);
    setSections(parsed.sections);
    setActive(0);
    setMode('sections');
    scrollRef.current?.scrollTo({ y: 0, animated: false });
    console.info('[LyricsFullEdit] mode sections', { sections: parsed.sections.length });
  };
  const dirty = text !== value;

  useEffect(() => {
    console.info('[LyricsFullEdit] open', { draftKey, sections: init.sections.length, restored: init.restored, len: value.length });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // ── 자동 보관(0.5초 모아서) ──
  useEffect(() => {
    const t = setTimeout(() => {
      const store = useLyricsEditDraftStore.getState();
      if (dirty) store.setDraft({ key: draftKey, base: value, text, at: Date.now() });
      else store.clearDraft(draftKey);
    }, 500);
    return () => clearTimeout(t);
  }, [text, dirty, draftKey, value]);

  // ── 스크롤·구성 위치 ──
  const scrollRef = useRef<ScrollView>(null);
  const chipScrollRef = useRef<ScrollView>(null);
  const sectionYRef = useRef<(number | undefined)[]>([]);
  const chipXRef = useRef<(number | undefined)[]>([]);
  const scrollYRef = useRef(0);

  const goSection = useCallback((i: number) => {
    const y = sectionYRef.current[i];
    if (typeof y !== 'number') return;
    scrollRef.current?.scrollTo({ y: Math.max(0, y - 4), animated: true });
    setActive(i);
  }, []);

  const onScroll = (e: NativeSyntheticEvent<NativeScrollEvent>) => {
    const y = e.nativeEvent.contentOffset.y;
    scrollYRef.current = y;
    const a = activeSectionIndex(sectionYRef.current, y);
    if (a >= 0 && a !== active) {
      setActive(a);
      const cx = chipXRef.current[a];
      if (typeof cx === 'number') chipScrollRef.current?.scrollTo({ x: Math.max(0, cx - 40), animated: true });
    }
  };

  // ── 편집 ──
  const focusRef = useRef<{ idx: number; before: string; peers: number[] } | null>(null);
  const onSectionFocus = (i: number) => {
    const peers = linkedIndices(sections, i).filter((p) => p !== i);
    focusRef.current = { idx: i, before: sections[i]?.body || '', peers };
    if (syncPrompt && syncPrompt.idx !== i) setSyncPrompt(null);
    // 고르는 칸이 위쪽에 오게(키보드 위) — 키보드가 올라온 뒤
    setTimeout(() => goSection(i), Platform.OS === 'android' ? 250 : 120);
  };
  const onSectionBlur = (i: number) => {
    const f = focusRef.current;
    focusRef.current = null;
    if (!f || f.idx !== i || f.peers.length === 0) return;
    const now = sections[i]?.body || '';
    if (now === f.before) return;
    setSyncPrompt({ idx: i, peers: f.peers });
  };
  const applySync = (all: boolean) => {
    const p = syncPrompt;
    setSyncPrompt(null);
    if (!p || !all) return;
    setSections((prev) => {
      const body = prev[p.idx]?.body || '';
      let next = prev;
      p.peers.forEach((peer) => { next = updateSectionBody(next, peer, body, false); });
      return next;
    });
    console.info('[LyricsFullEdit] sync peers', { idx: p.idx, peers: p.peers.length });
  };

  // ── 저장·취소 ──
  const discard = () => {
    useLyricsEditDraftStore.getState().clearDraft(draftKey);
    console.info('[LyricsFullEdit] cancel', { draftKey, dirty });
    onCancel();
  };
  const handleCancel = () => {
    if (!dirty) { discard(); return; }
    showAlert('고친 내용을 버릴까요?', '버리면 처음 가사로 돌아가요.', [
      { text: '계속 고치기', style: 'cancel' },
      { text: '버리기', style: 'destructive', onPress: discard },
    ]);
  };
  const handleSave = () => {
    if (!text.trim()) { showAlert('가사가 비어 있어요', '한 줄 이상 적어 주세요.'); return; }
    useLyricsEditDraftStore.getState().clearDraft(draftKey);
    console.info('[LyricsFullEdit] save', { draftKey, changed: dirty, len: text.length });
    onSave(text);
  };

  // 안드로이드 뒤로 = 취소
  const cancelRef = useRef(handleCancel);
  cancelRef.current = handleCancel;
  useEffect(() => {
    const sub = BackHandler.addEventListener('hardwareBackPress', () => { cancelRef.current(); return true; });
    return () => sub.remove();
  }, []);

  const inputStyleFor = (t: string) => {
    const h = inputHeightFor(t, LINE_H, PAD);
    return IS_WEB ? { height: h } : { minHeight: h };
  };

  const preambleShown = mode === 'sections' && (sections.length === 0 || preamble.trim().length > 0);
  const canToggle = mode === 'raw' || sections.length > 0;

  return (
    <View style={[styles.root, topInset && { paddingTop: insets.top + 4 }]}>
      {/* 위 고정: [취소] 가사 편집 [저장] */}
      <View style={styles.topBar}>
        <TouchableOpacity onPress={handleCancel} hitSlop={{ top: 10, bottom: 10, left: 10, right: 10 }} accessibilityRole="button" accessibilityLabel="편집 취소">
          <AppText style={styles.cancelText}>취소</AppText>
        </TouchableOpacity>
        <AppText style={styles.title}>가사 편집</AppText>
        <TouchableOpacity style={styles.saveBtn} onPress={handleSave} activeOpacity={0.8} accessibilityRole="button" accessibilityLabel="가사 저장">
          <AppText style={styles.saveText}>저장</AppText>
        </TouchableOpacity>
      </View>

      {/* 곡 구성 버튼(곡 순서) */}
      {hasSections && (
        <ScrollView
          ref={chipScrollRef}
          horizontal
          showsHorizontalScrollIndicator={false}
          keyboardShouldPersistTaps="handled"
          style={styles.chipRow}
          contentContainerStyle={styles.chipRowContent}
        >
          {chips.map((c, i) => {
            const on = i === active;
            const linked = sections[i]?.linkedKey != null;
            return (
              <TouchableOpacity
                key={sections[i].id}
                onLayout={(e) => { chipXRef.current[i] = e.nativeEvent.layout.x; }}
                style={[styles.chip, on && styles.chipOn]}
                onPress={() => goSection(i)}
                activeOpacity={0.7}
                accessibilityLabel={`${c}로 이동`}
              >
                <AppText style={[styles.chipText, on && styles.chipTextOn]}>{c}{linked ? ' ∞' : ''}</AppText>
              </TouchableOpacity>
            );
          })}
        </ScrollView>
      )}

      <View style={styles.subRow}>
        <AppText style={styles.autoSave} numberOfLines={1}>
          {dirty ? '고치는 내용은 자동으로 보관돼요' : '칸을 눌러 바로 고칠 수 있어요'}
        </AppText>
        {canToggle && (
          <TouchableOpacity
            onPress={mode === 'raw' ? toSections : toRaw}
            hitSlop={{ top: 8, bottom: 8, left: 8, right: 8 }}
            accessibilityRole="button"
          >
            <AppText style={styles.modeToggle}>{mode === 'raw' ? '구성별로 보기' : '한 칸으로 보기'}</AppText>
          </TouchableOpacity>
        )}
      </View>

      {showRestored && (
        <View style={styles.notice}>
          <AppText style={styles.noticeText}>지난번 고치던 가사를 불러왔어요.</AppText>
          <TouchableOpacity onPress={() => setShowRestored(false)} hitSlop={{ top: 8, bottom: 8, left: 8, right: 8 }}>
            <AppText style={styles.noticeAction}>확인</AppText>
          </TouchableOpacity>
        </View>
      )}

      {syncPrompt && (
        <View style={styles.notice}>
          <AppText style={[styles.noticeText, { flex: 1 }]}>
            {`${chips[syncPrompt.idx]}을 고쳤어요. 같은 가사(${syncPrompt.peers.map((p) => chips[p]).join(', ')})도 똑같이 바꿀까요?`}
          </AppText>
          <View style={styles.syncBtns}>
            <TouchableOpacity style={styles.syncBtnMain} onPress={() => applySync(true)}>
              <AppText style={styles.syncBtnMainText}>같이 바꾸기</AppText>
            </TouchableOpacity>
            <TouchableOpacity style={styles.syncBtn} onPress={() => applySync(false)}>
              <AppText style={styles.syncBtnText}>이것만</AppText>
            </TouchableOpacity>
          </View>
        </View>
      )}

      <ScrollView
        ref={scrollRef}
        style={styles.body}
        contentContainerStyle={[styles.bodyContent, { paddingBottom: 120 + insets.bottom }]}
        keyboardShouldPersistTaps="handled"
        onScroll={onScroll}
        scrollEventThrottle={64}
      >
        {mode === 'raw' && (
          <TextInput
            style={[styles.input, inputStyleFor(rawText)]}
            value={rawText}
            onChangeText={setRawText}
            multiline
            scrollEnabled={false}
            textAlignVertical="top"
            placeholder="[Verse 1] 처럼 구성 이름도 함께 적을 수 있어요"
            placeholderTextColor={colors.text.muted}
          />
        )}
        {preambleShown && (
          <TextInput
            style={[styles.input, inputStyleFor(preamble)]}
            value={preamble}
            onChangeText={setPreamble}
            multiline
            scrollEnabled={false}
            textAlignVertical="top"
            placeholder="가사를 입력하세요"
            placeholderTextColor={colors.text.muted}
          />
        )}
        {mode === 'sections' && sections.map((s, i) => {
          const peers = peerChipNames(sections, i, chips);
          return (
            <View
              key={s.id}
              style={styles.section}
              onLayout={(e) => { sectionYRef.current[i] = e.nativeEvent.layout.y; }}
            >
              <View style={styles.sectionHead}>
                <AppText style={styles.sectionLabel}>{chips[i]}</AppText>
                {s.hint ? <AppText style={styles.sectionHint} numberOfLines={1}>{s.hint}</AppText> : null}
                {peers.length > 0 && (
                  <View style={styles.sameBadge}>
                    <AppText style={styles.sameBadgeText}>같은 가사 · {peers.join(', ')}</AppText>
                  </View>
                )}
              </View>
              <TextInput
                style={[styles.input, inputStyleFor(s.body)]}
                value={s.body}
                onChangeText={(t) => setSections((prev) => updateSectionBody(prev, i, t, false))}
                onFocus={() => onSectionFocus(i)}
                onBlur={() => onSectionBlur(i)}
                multiline
                scrollEnabled={false}
                textAlignVertical="top"
                placeholder={`${chips[i]} 가사`}
                placeholderTextColor={colors.text.muted}
              />
            </View>
          );
        })}
      </ScrollView>
    </View>
  );
}

const styles = StyleSheet.create({
  root: { flex: 1, backgroundColor: colors.bg.deepest },
  topBar: {
    flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between',
    paddingHorizontal: 16, paddingVertical: 10,
    borderBottomWidth: StyleSheet.hairlineWidth, borderBottomColor: colors.border.subtle,
  },
  cancelText: { fontSize: 15, color: colors.text.secondary },
  title: { fontSize: 16, fontWeight: '700', color: colors.text.primary },
  saveBtn: { backgroundColor: colors.accent.primary, borderRadius: 16, paddingHorizontal: 16, paddingVertical: 7 },
  saveText: { fontSize: 15, fontWeight: '700', color: '#fff' },
  chipRow: { flexGrow: 0 },
  chipRowContent: { paddingHorizontal: 12, paddingTop: 10, paddingBottom: 4, gap: 6 },
  chip: {
    borderRadius: 14, paddingHorizontal: 12, paddingVertical: 6,
    backgroundColor: colors.bg.surface1, borderWidth: 1, borderColor: colors.border.subtle,
  },
  chipOn: { backgroundColor: colors.accent.primary, borderColor: colors.accent.primary },
  chipText: { fontSize: 13, color: colors.text.secondary, fontWeight: '600' },
  chipTextOn: { color: '#fff' },
  subRow: { flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between', paddingHorizontal: 16, paddingTop: 6, paddingBottom: 4, gap: 8 },
  autoSave: { fontSize: 12, color: colors.text.muted, flexShrink: 1 },
  modeToggle: { fontSize: 13, color: colors.accent.primary, fontWeight: '700' },
  notice: {
    marginHorizontal: 12, marginTop: 6, padding: 10, borderRadius: 10,
    backgroundColor: colors.bg.surface1, borderWidth: 1, borderColor: colors.border.subtle,
    flexDirection: 'row', alignItems: 'center', flexWrap: 'wrap', gap: 8,
  },
  noticeText: { fontSize: 13, color: colors.text.primary, lineHeight: 19 },
  noticeAction: { fontSize: 13, color: colors.accent.primary, fontWeight: '700' },
  syncBtns: { flexDirection: 'row', gap: 8 },
  syncBtnMain: { backgroundColor: colors.accent.primary, borderRadius: 12, paddingHorizontal: 12, paddingVertical: 6 },
  syncBtnMainText: { fontSize: 13, color: '#fff', fontWeight: '700' },
  syncBtn: { borderRadius: 12, paddingHorizontal: 12, paddingVertical: 6, borderWidth: 1, borderColor: colors.border.subtle },
  syncBtnText: { fontSize: 13, color: colors.text.secondary, fontWeight: '600' },
  body: { flex: 1 },
  bodyContent: { paddingHorizontal: 12, paddingTop: 8, gap: 14 },
  section: { gap: 6 },
  sectionHead: { flexDirection: 'row', alignItems: 'center', gap: 8, flexWrap: 'wrap' },
  sectionLabel: { fontSize: 14, fontWeight: '700', color: colors.accent.primary },
  sectionHint: { fontSize: 12, color: colors.text.muted, flexShrink: 1 },
  sameBadge: { backgroundColor: colors.bg.surface2, borderRadius: 8, paddingHorizontal: 7, paddingVertical: 2 },
  sameBadgeText: { fontSize: 11, color: colors.text.secondary },
  input: {
    backgroundColor: colors.bg.surface1, borderRadius: 10, borderWidth: 1, borderColor: colors.border.subtle,
    padding: PAD, fontSize: 15, lineHeight: LINE_H, color: colors.text.primary,
  },
});

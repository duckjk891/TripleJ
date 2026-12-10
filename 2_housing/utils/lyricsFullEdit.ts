// v3.464 [LyricsFullEdit] 전체 화면 가사 편집 — 순수 로직(React/RN 의존 없음, Node 로 검증 가능).
// 지유 12-07 DM: 결과 화면 안 '전체 편집' 칸이 화면보다 길어져 저장 버튼까지 못 가고, 화면을 나가면 고친 가사가 사라짐.
// → 전용 화면(위 [취소]·[저장] 고정 + 곡 구성 버튼 + 구성별 입력칸 + 자동 보관). 대표 12-08 추천안 확정.
import {
  joinLyricsSections,
  stripTrailingNewlines,
  type LyricsSection,
} from './lyricsSections';

/** 위쪽 구성 버튼 이름 — 곡 순서 그대로, 같은 이름이 여러 번이면 번호(후렴1·후렴2…). 공백 없이 짧게 */
export function chipLabels(sections: Pick<LyricsSection, 'label'>[]): string[] {
  const base = sections.map((s) => (s.label || '구성').replace(/\s+/g, ''));
  const total: Record<string, number> = {};
  base.forEach((b) => { total[b] = (total[b] || 0) + 1; });
  const seen: Record<string, number> = {};
  return base.map((b) => {
    if (total[b] < 2) return b;
    seen[b] = (seen[b] || 0) + 1;
    return `${b}${seen[b]}`;
  });
}

/** 같은 가사(linkedKey)인 다른 구성의 버튼 이름 — 없으면 빈 배열 */
export function peerChipNames(
  sections: Pick<LyricsSection, 'linkedKey'>[],
  idx: number,
  chips: string[],
): string[] {
  const key = sections[idx]?.linkedKey;
  if (key == null) return [];
  const out: string[] = [];
  sections.forEach((s, i) => { if (i !== idx && s.linkedKey === key) out.push(chips[i]); });
  return out;
}

/** 지금 보고 있는 구성 — 화면 맨 위(scrollY + 여유)를 지난 마지막 구성. 위치를 아직 모르면 -1 */
export function activeSectionIndex(ys: (number | undefined)[], scrollY: number, slack = 24): number {
  let active = -1;
  ys.forEach((y, i) => {
    if (typeof y === 'number' && y <= scrollY + slack) active = i;
  });
  if (active < 0 && ys.some((y) => typeof y === 'number')) return 0;
  return active;
}

/** 편집 상태 → 전체 가사. 구성 끝에 남은 빈 줄은 정리(구성 사이 간격은 원래 trail 이 지킴) */
export function buildLyricsText(preamble: string, sections: LyricsSection[]): string {
  if (sections.length === 0) return preamble;
  return joinLyricsSections(
    preamble,
    sections.map((s) => ({ ...s, body: stripTrailingNewlines(s.body || '') })),
  );
}

export interface LyricsEditDraft {
  key: string;
  /** 편집을 시작할 때의 원래 가사 — 원래 가사가 바뀌었으면(다시 생성 등) 지난 보관본은 버린다 */
  base: string;
  text: string;
  at: number;
}

/** 다시 열 때 보관본을 이어 쓸지 */
export function shouldRestoreDraft(draft: LyricsEditDraft | null | undefined, key: string, base: string): boolean {
  return !!draft && draft.key === key && draft.base === base && draft.text !== base && draft.text.trim().length > 0;
}

/** 입력칸 최소 높이(웹 textarea 는 저절로 늘지 않음 → 줄 수로 계산) */
export function inputHeightFor(text: string, lineHeight: number, pad: number, minLines = 2): number {
  const lines = Math.max(minLines, (text || '').split('\n').length);
  return lines * lineHeight + pad * 2;
}

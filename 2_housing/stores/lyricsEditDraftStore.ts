// v3.464 [LyricsFullEdit] 가사 편집 자동 보관(한 칸) — 편집 중 앱이 꺼지거나 화면을 나가도 고친 가사가 남게.
// 저장·버리기 때 지운다. 원래 가사(base)가 바뀌었으면 이어 쓰지 않는다(utils/lyricsFullEdit.shouldRestoreDraft).
import { create } from 'zustand';
import { persist, createJSONStorage } from 'zustand/middleware';
import AsyncStorage from '@react-native-async-storage/async-storage';
import type { LyricsEditDraft } from '../utils/lyricsFullEdit';

interface LyricsEditDraftState {
  draft: LyricsEditDraft | null;
  setDraft: (d: LyricsEditDraft) => void;
  clearDraft: (key?: string) => void;
}

export const useLyricsEditDraftStore = create<LyricsEditDraftState>()(
  persist(
    (set, get) => ({
      draft: null,
      setDraft: (draft) => set({ draft }),
      clearDraft: (key) => {
        const cur = get().draft;
        if (!cur) return;
        if (key && cur.key !== key) return;
        set({ draft: null });
      },
    }),
    {
      name: 'lyrics-edit-draft',
      storage: createJSONStorage(() => AsyncStorage),
    },
  ),
);

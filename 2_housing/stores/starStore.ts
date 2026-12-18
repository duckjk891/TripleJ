// ★(영상 단위) 잔액 — 기존 ⭐ pointsStore 와 따로 둔다(섞지 않음).
import { create } from 'zustand';
import { getStarBalance } from '../services/starService';
import { EMPTY_BALANCE, type StarBalance } from '../utils/starPurchaseLogic';

type StarState = {
  balance: StarBalance | null;
  setBalance: (b: StarBalance | null | undefined) => void;
  fetchBalance: () => Promise<StarBalance | null>;
};

export const useStarStore = create<StarState>((set) => ({
  balance: null,
  setBalance: (b) => { if (b) set({ balance: { ...EMPTY_BALANCE, ...b } }); },
  fetchBalance: async () => {
    try {
      const b = await getStarBalance();
      set({ balance: { ...EMPTY_BALANCE, ...b } });
      return b;
    } catch (err: any) {
      console.warn('[StarIAP] 잔액 조회 실패', { status: err?.response?.status });
      return null;
    }
  },
}));

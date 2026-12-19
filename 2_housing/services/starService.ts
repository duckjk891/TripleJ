// ★(영상 단위) 서버 API — 상품·잔액·내역·영수증 확인. 서버: app/routes/stars.py (feature/iap-star-backend).
// 기존 ⭐ 포인트(pointsStore, /points/*)와 다른 잔액이다.
import api from './api';
import { interpretVerify, type StarBalance, type StarPurchaseEligibility, type VerifyOutcome } from '../utils/starPurchaseLogic';

export type StarProduct = { product_id: string; stars: number; coupons: number; price_krw: number; total: number };
export type StarHistoryItem = {
  seq: number; kind: string; label: string; stars: number; coupons: number;
  stars_after: number; coupons_after: number; product_id?: string | null; created_at?: string | null;
};

export async function getStarProducts(): Promise<{ products: StarProduct[]; account_token: string | null; purchase?: StarPurchaseEligibility }> {
  const { data } = await api.get('/stars/products');
  return data;
}

export async function getStarBalance(): Promise<StarBalance> {
  const { data } = await api.get('/stars/balance');
  return data;
}

export async function getStarHistory(limit = 30): Promise<StarHistoryItem[]> {
  const { data } = await api.get('/stars/history', { params: { limit } });
  return data?.items ?? [];
}

/** 서버에 영수증 확인 요청 → 앱이 할 일(finish 여부·안내 문구)로 바꿔 돌려준다. 던지지 않는다. */
export async function verifyStarPurchase(req: { path: string; body: Record<string, string> }): Promise<VerifyOutcome> {
  try {
    const res = await api.post(req.path, req.body, { timeout: 30000 });
    return interpretVerify(res, null);
  } catch (err: any) {
    console.warn('[StarIAP] 서버 확인 실패', { status: err?.response?.status, code: err?.response?.data?.code });
    return interpretVerify(null, err);
  }
}

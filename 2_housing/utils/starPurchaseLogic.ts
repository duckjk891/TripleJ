// ★(영상 단위) 인앱결제 — 화면·네이티브 모듈과 떨어진 순수 판단 로직 (대표 확정 2026-12-18).
// Node 시험(scripts/test_star_purchase_logic.js)으로 확인한다. react-native·expo-iap 를 import 하지 않는다.
//
// 기존 ⭐ 포인트(앞으로 ♪)와는 다른 잔액이다. 이 파일의 '★'은 영상 단위 ★만 뜻한다.

// 서버 PRODUCTS(app/services/star_wallet.py)와 같은 값. 화면은 서버 응답을 우선하고, 이 표는 서버가 안 될 때의 표시용.
export const STAR_PRODUCTS = [
  { product_id: 'star_1', stars: 1, coupons: 0, price_krw: 4990 },
  { product_id: 'star_3', stars: 3, coupons: 1, price_krw: 14970 },
  { product_id: 'star_5', stars: 5, coupons: 2, price_krw: 24950 },
  { product_id: 'star_10', stars: 10, coupons: 3, price_krw: 49900 },
] as const;

// --- 구매 자격: 본인확인(CI) 회원만 (대표 12-19 "본인확인을 해야 구매를 할 수 있도록") ---
export type StarPurchaseEligibility = { allowed: boolean; reason: string | null };
export const STAR_IDENTITY_TITLE = '본인확인이 필요해요';
export const STAR_IDENTITY_MESSAGE = '★은 휴대폰 본인확인을 한 회원만 살 수 있어요. 본인확인은 한 번만 하면 돼요.';
// 어린이(만 13세 미만) 구매 불가 (대표 12-19 "어린이 계정은 구매 막는 걸로")
export const STAR_CHILD_MESSAGE = '어린이 계정은 ★을 살 수 없어요.';
// 1년 안에 ★을 쓴 뒤 환불받은 게 2번째부터 구매 제한 (대표 12-19 "1년에 2번째부터")
export const STAR_REFUND_LIMIT_MESSAGE =
  '★을 쓴 뒤 환불받은 기록이 있어 지금은 ★을 살 수 없어요. 고객센터(공식 계정 메시지)로 문의해 주세요.';

/** 구매 버튼을 눌렀을 때 할 일. 예전 서버(purchase 없음)면 계정 표시 유무로 판단. */
export function starPurchaseGate(
  purchase: StarPurchaseEligibility | null | undefined,
  accountToken: string | null | undefined,
): 'buy' | 'need_identity' | 'child' | 'refund_limit' | 'retry' {
  if (purchase && purchase.allowed === false) {
    if (purchase.reason === 'need_identity') return 'need_identity';
    if (purchase.reason === 'child') return 'child';
    if (purchase.reason === 'refund_limit') return 'refund_limit';
    return 'retry';
  }
  return accountToken ? 'buy' : 'retry';
}

/** 화면에 보일 ★ 수 = 산 ★ + 이벤트 ★ (쿠폰은 따로 표시). 빚(음수)은 0. */
export function shownStars(b: Partial<StarBalance> | null | undefined): number {
  return (b?.display_stars ?? 0) + (b?.display_event ?? 0);
}

export type StarProductId = (typeof STAR_PRODUCTS)[number]['product_id'];
export const STAR_PRODUCT_IDS: string[] = STAR_PRODUCTS.map((p) => p.product_id);

export type StarBalance = {
  stars: number;
  coupons: number;
  total: number;
  display_stars: number;
  display_coupons: number;
  in_debt: boolean;
  event?: number;          // 이벤트로 받은 ★ (12-19, 예전 서버엔 없음)
  display_event?: number;
};

export const EMPTY_BALANCE: StarBalance = {
  stars: 0, coupons: 0, total: 0, display_stars: 0, display_coupons: 0, in_debt: false, event: 0, display_event: 0,
};

/** 스토어 구매 하나를 서버 확인 요청으로 바꾼다. 보낼 수 없으면 null. */
export function verifyRequestFor(
  platform: 'ios' | 'android' | string,
  purchase: { productId?: string | null; transactionId?: string | null; id?: string | null; purchaseToken?: string | null; purchaseState?: string | null },
): { path: string; body: Record<string, string> } | null {
  if (!purchase?.productId || !STAR_PRODUCT_IDS.includes(purchase.productId)) return null;
  if (platform === 'ios') {
    const tid = purchase.transactionId || purchase.id;
    if (!tid || !/^\d+$/.test(String(tid))) return null;
    return { path: '/stars/purchase/apple', body: { transaction_id: String(tid) } };
  }
  if (platform === 'android') {
    if (purchase.purchaseState === 'pending') return null; // 결제 대기(편의점 결제 등) — 끝나면 다시 들어온다
    if (!purchase.purchaseToken) return null;
    return { path: '/stars/purchase/google', body: { product_id: purchase.productId, purchase_token: purchase.purchaseToken } };
  }
  return null;
}

export type VerifyOutcome = {
  /** 스토어 거래를 끝내도(finishTransaction) 되는지. false 면 남겨 두고 다음에 다시 보낸다. */
  finish: boolean;
  /** 사용자에게 보여 줄 결과 */
  kind: 'granted' | 'already' | 'refunded' | 'retry' | 'pending' | 'rejected';
  message: string;
  balance?: StarBalance;
};

/** 서버 응답(성공 또는 axios 오류)을 앱 동작으로 바꾼다. */
export function interpretVerify(res: { status?: number; data?: any } | null, err?: { response?: { status?: number; data?: any } } | null): VerifyOutcome {
  if (res && res.data?.ok) {
    const d = res.data;
    if (d.granted) return { finish: true, kind: 'granted', message: '충전됐어요.', balance: d.balance };
    if (d.refunded) return { finish: true, kind: 'refunded', message: '환불된 결제라 충전하지 않았어요.', balance: d.balance };
    return { finish: true, kind: 'already', message: '이미 충전된 결제예요.', balance: d.balance };
  }
  const status = err?.response?.status ?? res?.status;
  const data = err?.response?.data ?? res?.data ?? {};
  if (data?.code === 'pending') {
    return { finish: false, kind: 'pending', message: '결제가 아직 끝나지 않았어요. 완료되면 자동으로 충전돼요.' };
  }
  // 서버가 '끝내도 된다'고 한 것만 끝낸다. 네트워크 오류(응답 없음)·5xx 는 남겨 두고 다시.
  if (data?.finish === true) {
    return { finish: true, kind: 'rejected', message: data.error || '이 결제는 충전할 수 없어요. 고객센터로 문의해 주세요.' };
  }
  if (!status || status >= 500 || status === 401 || status === 403) {
    return { finish: false, kind: 'retry', message: '결제는 됐어요. 충전 확인이 늦어지고 있어요 — 앱을 다시 열면 자동으로 이어서 충전돼요.' };
  }
  return { finish: false, kind: 'retry', message: data?.error || '충전 확인이 늦어지고 있어요. 잠시 후 다시 확인할게요.' };
}

/** 원 단위 가격 표시(서버 값). 스토어 가격(displayPrice)이 있으면 그것을 쓴다. */
export function priceLabel(priceKrw: number, storeDisplayPrice?: string | null): string {
  if (storeDisplayPrice) return storeDisplayPrice;
  return `${priceKrw.toLocaleString('ko-KR')}원`;
}

/** 상품 카드 아래 한 줄 설명 */
export function productSubLabel(p: { stars: number; price_krw: number }, isBest: boolean): string {
  if (isBest) return '가장 많이 담은 묶음';
  if (p.stars <= 1) return '';
  const unit = Math.round(p.price_krw / p.stars);
  return `${unit.toLocaleString('ko-KR')}원 × ${p.stars}`;
}

// ★(영상 단위) 인앱결제 — 휴대폰(iOS·안드로이드) 전용. 웹은 starIap.ts(지원 안 함).
//
// 라이브러리: expo-iap (Expo 모듈 · StoreKit 2 · Play Billing 9.1). 네이티브 모듈이라 OTA 로는 못 나가고 새 빌드가 필요하다.
//
// 순서: 구매 요청 → (스토어 결제창) → purchaseUpdatedListener → 서버 확인(/stars/purchase/*)
//        → 서버가 finish=true 일 때만 finishTransaction(소모성) → 잔액 갱신
// 결제는 됐는데 서버 확인이 안 됐으면(앱 꺼짐·네트워크·서버 준비 중) 거래를 끝내지 않고 남겨 둔다.
// 다음에 앱을 열거나 ★ 충전 화면에 들어오면 resumePendingStarPurchases() 가 남은 거래를 다시 서버에 보낸다.
// 같은 거래를 여러 번 보내도 서버가 한 번만 준다(서버 star_ledger ref 유니크).
import { Platform } from 'react-native';
import {
  initConnection,
  fetchProducts,
  requestPurchase,
  finishTransaction,
  getAvailablePurchases,
  purchaseUpdatedListener,
  purchaseErrorListener,
  ErrorCode,
  type Purchase,
} from 'expo-iap';
import { verifyStarPurchase } from './starService';
import { useStarStore } from '../stores/starStore';
import { STAR_PRODUCT_IDS, verifyRequestFor, type VerifyOutcome } from '../utils/starPurchaseLogic';

export type StarIapEvent =
  | ({ type: 'result'; productId?: string; fromUser: boolean } & VerifyOutcome)
  | { type: 'cancelled' }
  | { type: 'error'; message: string };

type Listener = (e: StarIapEvent) => void;

const listeners = new Set<Listener>();
const inFlight = new Set<string>();
let connected: Promise<boolean> | null = null;
let subs: { remove: () => void }[] = [];
// 사용자가 지금 이 화면에서 누른 구매인지(안내 팝업을 띄울지) 구분
let userInitiated: string | null = null;

export function isStarIapSupported(): boolean {
  return Platform.OS === 'ios' || Platform.OS === 'android';
}

export function onStarIapEvent(fn: Listener): () => void {
  listeners.add(fn);
  return () => { listeners.delete(fn); };
}

function emit(e: StarIapEvent) {
  listeners.forEach((fn) => { try { fn(e); } catch (err) { console.warn('[StarIAP] listener error', err); } });
}

function keyOf(p: Purchase): string {
  return String((p as any).purchaseToken || (p as any).transactionId || p.id || '');
}

async function handlePurchase(p: Purchase): Promise<void> {
  if (!STAR_PRODUCT_IDS.includes(p.productId)) return; // ★ 상품만
  const key = keyOf(p);
  if (!key || inFlight.has(key)) return;
  const fromUser = userInitiated === p.productId;
  const req = verifyRequestFor(Platform.OS, p as any);
  if (!req) {
    if ((p as any).purchaseState === 'pending') {
      emit({ type: 'result', productId: p.productId, fromUser, finish: false, kind: 'pending',
        message: '결제가 아직 끝나지 않았어요. 완료되면 자동으로 충전돼요.' });
    }
    return;
  }
  inFlight.add(key);
  try {
    console.info('[StarIAP] 서버 확인 시작', { product: p.productId, platform: Platform.OS });
    const out = await verifyStarPurchase(req);
    console.info('[StarIAP] 서버 확인 결과', { kind: out.kind, finish: out.finish });
    if (out.finish) {
      try {
        await finishTransaction({ purchase: p, isConsumable: true });
      } catch (err: any) {
        // 안드로이드는 서버가 먼저 소비했을 수 있다 — 이미 지급은 끝났으니 무시
        console.warn('[StarIAP] finishTransaction 실패(무시)', { message: err?.message });
      }
    }
    if (out.balance) useStarStore.getState().setBalance(out.balance);
    else useStarStore.getState().fetchBalance();
    emit({ type: 'result', productId: p.productId, fromUser, ...out });
  } finally {
    inFlight.delete(key);
    if (fromUser) userInitiated = null;
  }
}

/** 스토어 연결 + 결제 이벤트 받기. 여러 번 불러도 한 번만 연결한다. */
export function ensureStarIap(): Promise<boolean> {
  if (!isStarIapSupported()) return Promise.resolve(false);
  if (connected) return connected;
  connected = (async () => {
    try {
      await initConnection();
      subs.forEach((s) => s.remove());
      subs = [
        purchaseUpdatedListener((p) => { handlePurchase(p); }),
        purchaseErrorListener((e) => {
          userInitiated = null;
          if (e?.code === ErrorCode.UserCancelled) { emit({ type: 'cancelled' }); return; }
          console.warn('[StarIAP] 결제 오류', { code: e?.code });
          emit({ type: 'error', message: e?.code === ErrorCode.Pending
            ? '결제가 아직 끝나지 않았어요. 완료되면 자동으로 충전돼요.'
            : '결제를 완료하지 못했어요. 잠시 후 다시 시도해 주세요.' });
        }),
      ];
      console.info('[StarIAP] 스토어 연결 완료');
      return true;
    } catch (err: any) {
      console.warn('[StarIAP] 스토어 연결 실패', { message: err?.message });
      connected = null;
      return false;
    }
  })();
  return connected;
}

/** 스토어 가격 표시(지역 통화). 실패하면 빈 객체 — 화면은 서버 원화 가격을 쓴다. */
export async function fetchStarStorePrices(): Promise<Record<string, string>> {
  if (!(await ensureStarIap())) return {};
  try {
    const list = (await fetchProducts({ skus: STAR_PRODUCT_IDS, type: 'in-app' })) as any[] | null;
    const out: Record<string, string> = {};
    (list || []).forEach((p) => { if (p?.id && p?.displayPrice) out[p.id] = p.displayPrice; });
    return out;
  } catch (err: any) {
    console.warn('[StarIAP] 상품 조회 실패', { message: err?.message });
    return {};
  }
}

/** 구매 요청. 결과는 onStarIapEvent 로 온다. accountToken = 서버 /stars/products 의 account_token. */
export async function buyStar(productId: string, accountToken: string): Promise<void> {
  if (!(await ensureStarIap())) {
    emit({ type: 'error', message: '스토어에 연결하지 못했어요. 잠시 후 다시 시도해 주세요.' });
    return;
  }
  userInitiated = productId;
  try {
    await requestPurchase({
      type: 'in-app',
      request: {
        apple: { sku: productId, appAccountToken: accountToken || null },
        google: { skus: [productId], obfuscatedAccountId: accountToken || null },
      },
    });
  } catch (err: any) {
    userInitiated = null;
    if (err?.code === ErrorCode.UserCancelled) { emit({ type: 'cancelled' }); return; }
    console.warn('[StarIAP] 구매 요청 실패', { code: err?.code, message: err?.message });
    emit({ type: 'error', message: '결제를 시작하지 못했어요. 잠시 후 다시 시도해 주세요.' });
  }
}

/** 끝나지 않은 ★ 결제를 다시 서버에 보낸다(앱 시작·화면 진입 때). 보낸 건수를 돌려준다. */
export async function resumePendingStarPurchases(): Promise<number> {
  if (!(await ensureStarIap())) return 0;
  try {
    const list = ((await getAvailablePurchases()) || []) as Purchase[];
    const mine = list.filter((p) => STAR_PRODUCT_IDS.includes(p.productId));
    if (mine.length) console.info('[StarIAP] 남은 결제 다시 확인', { n: mine.length });
    for (const p of mine) await handlePurchase(p);
    return mine.length;
  } catch (err: any) {
    console.warn('[StarIAP] 남은 결제 조회 실패', { message: err?.message });
    return 0;
  }
}

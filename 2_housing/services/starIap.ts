// ★ 인앱결제 — 웹(지원 안 함). 휴대폰은 starIap.native.ts 를 쓴다(같은 함수 이름).
// 웹에서 ★을 사는 방법은 아직 정하지 않았다(스토어 결제는 앱 안에서만).
import type { VerifyOutcome } from '../utils/starPurchaseLogic';

export type StarIapEvent =
  | ({ type: 'result'; productId?: string; fromUser: boolean } & VerifyOutcome)
  | { type: 'cancelled' }
  | { type: 'error'; message: string };

export function isStarIapSupported(): boolean { return false; }
export function onStarIapEvent(_fn: (e: StarIapEvent) => void): () => void { return () => {}; }
export async function ensureStarIap(): Promise<boolean> { return false; }
export async function fetchStarStorePrices(): Promise<Record<string, string>> { return {}; }
export async function buyStar(_productId: string, _accountToken: string): Promise<void> {}
export async function resumePendingStarPurchases(): Promise<number> { return 0; }

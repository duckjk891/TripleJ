// ★ 인앱결제 앱 쪽 시험 — 실제 기기 없이 Node 로.
//   cd 2_housing && node scripts/test_star_iap.js
// utils/starPurchaseLogic.ts·services/starIap.native.ts 를 TypeScript 로 옮겨(transpile) 실행하고,
// expo-iap·react-native·서버(api)는 가짜로 바꿔 끼운다.
const path = require('path');
const fs = require('fs');
const Module = require('module');
const ts = require('typescript');
const assert = require('assert');

const root = path.join(__dirname, '..');
const cache = {};
function load(rel) {
  const file = path.join(root, rel);
  if (cache[file]) return cache[file].exports;
  const src = fs.readFileSync(file, 'utf8');
  const out = ts.transpileModule(src, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020, jsx: ts.JsxEmit.React } }).outputText;
  const m = new Module(file, module);
  m.filename = file;
  m.paths = Module._nodeModulePaths(path.dirname(file));
  cache[file] = m;
  m._compile(out, file);
  return m.exports;
}

// ---- 가짜 모듈 ----
let platformOS = 'ios';
const store = {
  available: [],         // getAvailablePurchases 결과
  finished: [],          // finishTransaction 로 끝낸 거래
  listeners: { update: null, error: null },
  requested: [],
  finishThrows: false,
};
const server = { calls: [], reply: null };
const balances = [];

const fakeIap = {
  ErrorCode: { UserCancelled: 'user-cancelled', Pending: 'pending' },
  initConnection: async () => true,
  fetchProducts: async () => [{ id: 'star_1', displayPrice: '₩4,990' }],
  requestPurchase: async (args) => { store.requested.push(args); return null; },
  finishTransaction: async ({ purchase }) => { if (store.finishThrows) throw new Error('already consumed'); store.finished.push(purchase); },
  getAvailablePurchases: async () => store.available.slice(),
  purchaseUpdatedListener: (fn) => { store.listeners.update = fn; return { remove() {} }; },
  purchaseErrorListener: (fn) => { store.listeners.error = fn; return { remove() {} }; },
};
const fakeApi = {
  __esModule: true,
  default: {
    post: async (p, body) => {
      server.calls.push({ p, body });
      const r = server.reply(p, body);
      if (r.throw) { const e = new Error('http'); e.response = r.throw; throw e; }
      return r;
    },
    get: async () => ({ data: { stars: 0, coupons: 0, total: 0 } }),
  },
};
const fakeStarStore = {
  useStarStore: { getState: () => ({ setBalance: (b) => balances.push(b), fetchBalance: async () => null }) },
};

const realLoad = Module._load;
Module._load = function (req, parent, isMain) {
  if (req === 'react-native') return { Platform: { get OS() { return platformOS; } } };
  if (req === 'expo-iap') return fakeIap;
  if (req === './api') return fakeApi;
  if (req === '../stores/starStore') return fakeStarStore;
  if (req === './starService') return load('services/starService.ts');
  if (req === '../utils/starPurchaseLogic') return load('utils/starPurchaseLogic.ts');
  return realLoad.apply(this, arguments);
};

const logic = load('utils/starPurchaseLogic.ts');
const iap = load('services/starIap.native.ts');
console.info = () => {}; console.warn = () => {};

let passed = 0;
async function t(name, fn) {
  store.available = []; store.finished = []; store.requested = []; store.finishThrows = false;
  server.calls = []; balances.length = 0; platformOS = 'ios';
  await fn();
  passed++;
  process.stdout.write(`  ok  ${name}\n`);
}
const flush = () => new Promise((r) => setTimeout(r, 0));
const BAL = { stars: 3, coupons: 1, total: 4, display_stars: 3, display_coupons: 1, in_debt: false };

(async () => {
  // ---- 순수 로직 ----
  await t('상품 4종·가격·덤 쿠폰이 대표 확정값과 같다', () => {
    assert.deepStrictEqual(logic.STAR_PRODUCTS.map((p) => [p.product_id, p.stars, p.coupons, p.price_krw]), [
      ['star_1', 1, 0, 4990], ['star_3', 3, 1, 14970], ['star_5', 5, 2, 24950], ['star_10', 10, 3, 49900]]);
    assert.strictEqual(logic.productSubLabel({ stars: 3, price_krw: 14970 }, false), '4,990원 × 3');
    assert.strictEqual(logic.productSubLabel({ stars: 10, price_krw: 49900 }, true), '가장 많이 담은 묶음');
    assert.strictEqual(logic.priceLabel(4990), '4,990원');
  });
  await t('영수증 확인 요청 만들기(애플=거래ID, 구글=토큰, 대기·다른 상품은 안 보냄)', () => {
    assert.deepStrictEqual(logic.verifyRequestFor('ios', { productId: 'star_3', transactionId: '2000000123' }),
      { path: '/stars/purchase/apple', body: { transaction_id: '2000000123' } });
    assert.deepStrictEqual(logic.verifyRequestFor('android', { productId: 'star_1', purchaseToken: 'tok', purchaseState: 'purchased' }),
      { path: '/stars/purchase/google', body: { product_id: 'star_1', purchase_token: 'tok' } });
    assert.strictEqual(logic.verifyRequestFor('android', { productId: 'star_1', purchaseToken: 'tok', purchaseState: 'pending' }), null);
    assert.strictEqual(logic.verifyRequestFor('ios', { productId: 'box_1', transactionId: '1' }), null);
    assert.strictEqual(logic.verifyRequestFor('web', { productId: 'star_1', transactionId: '1' }), null);
  });
  await t('서버 응답 해석 — 끝내도 되는 것만 finish', () => {
    const I = logic.interpretVerify;
    assert.strictEqual(I({ data: { ok: true, granted: true, balance: BAL } }).kind, 'granted');
    assert.strictEqual(I({ data: { ok: true, granted: false, refunded: false } }).finish, true);
    assert.strictEqual(I(null, { response: { status: 503, data: { code: 'apple_not_configured', finish: false } } }).finish, false);
    assert.strictEqual(I(null, {}).finish, false); // 네트워크 끊김
    assert.strictEqual(I(null, { response: { status: 409, data: { code: 'revoked', finish: true, error: '환불된 결제예요.' } } }).finish, true);
    assert.strictEqual(I(null, { response: { status: 202, data: { code: 'pending', finish: false } } }).kind, 'pending');
    assert.strictEqual(I(null, { response: { status: 401, data: {} } }).finish, false); // 로그인 풀림 → 나중에 다시
  });

  // ---- 구매 흐름 ----
  const events = [];
  iap.onStarIapEvent((e) => events.push(e));

  await t('구매 → 서버 확인 → finish → 잔액 갱신 (아이폰, 계정 표시 전달)', async () => {
    server.reply = () => ({ data: { ok: true, granted: true, balance: BAL } });
    await iap.buyStar('star_3', 'acct-uuid');
    assert.strictEqual(store.requested[0].request.apple.appAccountToken, 'acct-uuid');
    assert.strictEqual(store.requested[0].request.google.obfuscatedAccountId, 'acct-uuid');
    store.listeners.update({ productId: 'star_3', transactionId: '2000000001', id: '2000000001' });
    await flush(); await flush();
    assert.strictEqual(server.calls.length, 1);
    assert.strictEqual(store.finished.length, 1);
    assert.deepStrictEqual(balances[0], BAL);
    const ev = events.pop();
    assert.strictEqual(ev.kind, 'granted'); assert.strictEqual(ev.fromUser, true);
  });

  await t('서버 준비 중(503)이면 거래를 끝내지 않고 남김 → 다음 실행 때 다시 보내 충전', async () => {
    server.reply = () => ({ throw: { status: 503, data: { code: 'apple_not_configured', finish: false } } });
    const p = { productId: 'star_1', transactionId: '2000000002' };
    store.listeners.update(p);
    await flush(); await flush();
    assert.strictEqual(store.finished.length, 0);
    assert.strictEqual(events.pop().kind, 'retry');
    // 앱 다시 열기
    store.available = [p];
    server.reply = () => ({ data: { ok: true, granted: true, balance: BAL } });
    const n = await iap.resumePendingStarPurchases();
    assert.strictEqual(n, 1);
    assert.strictEqual(store.finished.length, 1);
    assert.strictEqual(events.pop().fromUser, false);
  });

  await t('같은 거래가 동시에 두 번 와도 서버에는 한 번만 보냄', async () => {
    let release;
    server.reply = () => ({ data: { ok: true, granted: true, balance: BAL } });
    const origPost = fakeApi.default.post;
    fakeApi.default.post = async (...a) => { await new Promise((r) => { release = r; }); return origPost(...a); };
    const p = { productId: 'star_5', transactionId: '2000000003' };
    store.listeners.update(p); store.listeners.update(p);
    await flush(); release(); await flush(); await flush();
    fakeApi.default.post = origPost;
    assert.strictEqual(server.calls.length, 1);
  });

  await t('안드로이드: 토큰으로 확인, 서버가 먼저 소비해 finish 가 실패해도 충전은 유지', async () => {
    platformOS = 'android';
    store.finishThrows = true;
    server.reply = () => ({ data: { ok: true, granted: true, balance: BAL } });
    store.listeners.update({ productId: 'star_10', purchaseToken: 'gtok', purchaseState: 'purchased', id: 'GPA.1' });
    await flush(); await flush();
    assert.strictEqual(server.calls[0].p, '/stars/purchase/google');
    assert.strictEqual(events.pop().kind, 'granted');
  });

  await t('안드로이드 결제 대기(pending)는 서버에 안 보내고 안내만', async () => {
    platformOS = 'android';
    store.listeners.update({ productId: 'star_1', purchaseToken: 'ptok', purchaseState: 'pending' });
    await flush();
    assert.strictEqual(server.calls.length, 0);
    assert.strictEqual(events.pop().kind, 'pending');
  });

  await t('환불된 결제(서버 finish=true)는 끝내고 안내', async () => {
    server.reply = () => ({ throw: { status: 409, data: { code: 'revoked', finish: true, error: '환불된 결제예요.' } } });
    store.listeners.update({ productId: 'star_1', transactionId: '2000000009' });
    await flush(); await flush();
    assert.strictEqual(store.finished.length, 1);
    const ev = events.pop();
    assert.strictEqual(ev.kind, 'rejected'); assert.strictEqual(ev.message, '환불된 결제예요.');
  });

  await t('결제창에서 취소하면 조용히(cancelled)', async () => {
    store.listeners.error({ code: 'user-cancelled' });
    assert.strictEqual(events.pop().type, 'cancelled');
  });

  await t('구매 자격: 본인확인 안 한 회원은 결제창 대신 본인확인(대표 12-19)', async () => {
    const g = logic.starPurchaseGate;
    assert.strictEqual(g({ allowed: false, reason: 'need_identity' }, null), 'need_identity');
    assert.strictEqual(g({ allowed: false, reason: 'need_identity' }, 'tok'), 'need_identity');
    assert.strictEqual(g({ allowed: false, reason: 'check_failed' }, null), 'retry');
    assert.strictEqual(g({ allowed: true, reason: null }, 'tok'), 'buy');
    assert.strictEqual(g({ allowed: true, reason: null }, ''), 'retry');
    assert.strictEqual(g(undefined, 'tok'), 'buy'); // 예전 서버
    assert.strictEqual(g(null, null), 'retry');
    assert.strictEqual(g({ allowed: false, reason: 'child' }, null), 'child'); // 어린이 구매 불가(12-19)
    assert.strictEqual(g({ allowed: false, reason: 'refund_limit' }, null), 'refund_limit'); // 환불 제한(12-19)
  });

  await t('보이는 ★ = 산 ★ + 이벤트 ★, 빚은 0', async () => {
    assert.strictEqual(logic.shownStars({ display_stars: 3, display_event: 2 }), 5);
    assert.strictEqual(logic.shownStars({ display_stars: 3 }), 3); // 예전 서버
    assert.strictEqual(logic.shownStars(null), 0);
  });

  console.log(`\n${passed} passed`);
})().catch((e) => { console.error(e); process.exit(1); });

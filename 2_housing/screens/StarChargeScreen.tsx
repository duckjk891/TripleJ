// ★(영상 단위) 충전 화면 — 시안 '마이룸 ⑧ ★ 충전'(12-18). 마이룸이 생기기 전까지 설정의 시험용 행으로 들어온다.
// 기존 ⭐ 스타(앞으로 ♪) 잔액과는 다른 잔액이다. ★만 팔고 ♪·상자는 팔지 않는다.
// 팝업은 모두 showAlert(앱 내 다이얼로그) — 시스템 Alert 금지.
import { useCallback, useEffect, useState } from 'react';
import { useFocusEffect } from '@react-navigation/native';
import { View, ScrollView, Pressable, ActivityIndicator, RefreshControl, StyleSheet } from 'react-native';
import { AppText } from '../components/ui';
import { colors } from '../theme/colors';
import { spacing, radius } from '../theme/spacing';
import { useAuthStore } from '../stores/authStore';
import { useStarStore } from '../stores/starStore';
import { getStarProducts, getStarHistory, type StarProduct, type StarHistoryItem } from '../services/starService';
import {
  isStarIapSupported, onStarIapEvent, ensureStarIap, fetchStarStorePrices, buyStar, resumePendingStarPurchases,
} from '../services/starIap';
import {
  STAR_PRODUCTS, STAR_IDENTITY_TITLE, STAR_IDENTITY_MESSAGE, STAR_CHILD_MESSAGE, STAR_REFUND_LIMIT_MESSAGE, priceLabel, productSubLabel,
  starPurchaseGate, shownStars,
  type StarPurchaseEligibility,
} from '../utils/starPurchaseLogic';
import { showAlert } from '../utils/appAlert';
import { startIdentityVerify } from '../utils/identityVerify';

const GOLD = colors.accent.secondary;

function grantText(p?: { stars: number; coupons: number }): string {
  if (!p) return '★을 받았어요.';
  return p.coupons ? `★${p.stars}과 쿠폰 ${p.coupons}장을 받았어요.` : `★${p.stars}을 받았어요.`;
}

export default function StarChargeScreen() {
  const isLoggedIn = useAuthStore((s) => !!s.user);
  const balance = useStarStore((s) => s.balance);
  const fetchBalance = useStarStore((s) => s.fetchBalance);
  const [products, setProducts] = useState<StarProduct[]>(STAR_PRODUCTS.map((p) => ({ ...p, total: p.stars + p.coupons })));
  const [accountToken, setAccountToken] = useState('');
  const [purchase, setPurchase] = useState<StarPurchaseEligibility | null>(null);
  const [storePrices, setStorePrices] = useState<Record<string, string>>({});
  const [history, setHistory] = useState<StarHistoryItem[]>([]);
  const [buying, setBuying] = useState<string | null>(null);
  const [refreshing, setRefreshing] = useState(false);
  const supported = isStarIapSupported();

  const load = useCallback(async () => {
    try {
      const r = await getStarProducts();
      if (r?.products?.length) setProducts(r.products);
      setAccountToken(r?.account_token || '');
      setPurchase(r?.purchase ?? null);
    } catch (err: any) {
      console.warn('[StarCharge] 상품 조회 실패', { status: err?.response?.status });
    }
    fetchBalance();
    getStarHistory(10).then(setHistory).catch(() => {});
    setRefreshing(false);
  }, [fetchBalance]);

  useFocusEffect(useCallback(() => {
    if (!isLoggedIn) return;
    load();
    if (supported) {
      ensureStarIap().then((ok) => {
        if (!ok) return;
        fetchStarStorePrices().then(setStorePrices);
        resumePendingStarPurchases(); // 결제는 됐는데 충전 확인이 안 된 건을 다시 처리
      });
    }
  }, [isLoggedIn, load, supported]));

  useEffect(() => onStarIapEvent((e) => {
    if (e.type === 'cancelled') { setBuying(null); return; }
    if (e.type === 'error') { setBuying(null); showAlert('결제', e.message); return; }
    setBuying(null);
    getStarHistory(10).then(setHistory).catch(() => {});
    const prod = products.find((p) => p.product_id === e.productId);
    if (e.kind === 'granted') {
      showAlert('충전 완료', grantText(prod));
    } else if (e.fromUser || e.kind === 'retry' || e.kind === 'pending') {
      // 남은 결제를 조용히 다시 처리한 경우(already)는 팝업 없이 잔액만 갱신
      if (e.kind !== 'already') showAlert('결제', e.message);
    }
  }), [products]);

  const onBuy = (p: StarProduct) => {
    if (buying) return;
    if (!supported) {
      showAlert('★ 충전', '★ 충전은 MAIDOL 앱에서 할 수 있어요.');
      return;
    }
    const gate = starPurchaseGate(purchase, accountToken);
    if (gate === 'need_identity') {
      console.info('[StarCharge] 본인확인 필요', { product: p.product_id });
      showAlert(STAR_IDENTITY_TITLE, STAR_IDENTITY_MESSAGE, [
        { text: '나중에', style: 'cancel' },
        { text: '본인확인하기', onPress: () => { startIdentityVerify('star_charge').finally(load); } },
      ]);
      return;
    }
    if (gate === 'child') {
      console.info('[StarCharge] 어린이 계정 구매 불가', { product: p.product_id });
      showAlert('★ 충전', STAR_CHILD_MESSAGE);
      return;
    }
    if (gate === 'refund_limit') {
      console.info('[StarCharge] 환불 제한', { product: p.product_id });
      showAlert('★ 충전', STAR_REFUND_LIMIT_MESSAGE);
      return;
    }
    if (gate === 'retry') {
      showAlert('★ 충전', '잠시 후 다시 시도해 주세요.');
      load();
      return;
    }
    console.info('[StarCharge] 구매 누름', { product: p.product_id });
    setBuying(p.product_id);
    buyStar(p.product_id, accountToken).catch(() => setBuying(null));
  };

  if (!isLoggedIn) {
    return (
      <View style={[styles.container, styles.center]}>
        <AppText variant="body" tone="secondary">로그인하면 ★을 충전할 수 있어요</AppText>
      </View>
    );
  }

  const shown = shownStars(balance);
  const coupons = balance?.display_coupons ?? 0;
  const bestId = products.length ? products[products.length - 1].product_id : '';

  return (
    <ScrollView
      style={styles.container}
      contentContainerStyle={styles.content}
      refreshControl={<RefreshControl refreshing={refreshing} onRefresh={() => { setRefreshing(true); load(); }} tintColor={colors.accent.primary} />}
    >
      <View style={[styles.card, styles.balanceCard]}>
        <AppText variant="footnote" tone="secondary">내 ★</AppText>
        <AppText style={styles.balanceNum}>{`★ ${shown}`}</AppText>
        {coupons > 0 && <AppText variant="footnote" style={{ color: GOLD }}>{`쿠폰 ${coupons}장`}</AppText>}
        <AppText variant="footnote" style={styles.light}>★1 = 15초 반복 영상 1편</AppText>
        {balance?.in_debt && (
          <AppText variant="caption" tone="muted" center style={{ marginTop: 4 }}>
            환불된 결제가 있어 그만큼 먼저 채워져야 쓸 수 있어요
          </AppText>
        )}
      </View>

      {products.map((p) => {
        const best = p.product_id === bestId;
        const sub = productSubLabel(p, best);
        const busy = buying === p.product_id;
        return (
          <View key={p.product_id} style={[styles.card, styles.row, best && { borderColor: GOLD }]}>
            <View style={{ flex: 1 }}>
              <AppText variant="bodyStrong" style={styles.prodTitle}>
                {`★ ${p.stars}개`}
                {p.coupons > 0 ? <AppText variant="footnote" style={{ color: GOLD }}>{`  +쿠폰 ${p.coupons}`}</AppText> : null}
              </AppText>
              {!!sub && <AppText variant="caption" tone="secondary">{sub}</AppText>}
            </View>
            <Pressable
              accessibilityRole="button"
              accessibilityLabel={`★ ${p.stars}개 ${priceLabel(p.price_krw)}에 사기`}
              disabled={!!buying}
              onPress={() => onBuy(p)}
              style={({ pressed }) => [
                styles.priceBtn,
                best && { backgroundColor: GOLD },
                (pressed || (!!buying && !busy)) && { opacity: 0.6 },
              ]}
            >
              {busy
                ? <ActivityIndicator size="small" color={best ? colors.text.inverse : colors.text.primary} />
                : <AppText variant="bodyStrong" style={{ color: best ? colors.text.inverse : colors.text.primary }}>
                    {priceLabel(p.price_krw, storePrices[p.product_id])}
                  </AppText>}
            </Pressable>
          </View>
        );
      })}

      <View style={{ gap: 4, marginTop: spacing.xs }}>
        {['쿠폰 1장 = ★1', '★은 ♪나 현금으로 바꿀 수 없어요', '산 ★은 기한 없이 쓸 수 있어요',
          '영상이 실패하면 ★을 자동으로 돌려드려요', '결제를 환불받으면 그 결제로 받은 ★과 쿠폰은 회수돼요']
          .map((t) => <AppText key={t} variant="caption" tone="secondary">{`· ${t}`}</AppText>)}
        {!supported && <AppText variant="caption" tone="muted">{'· ★ 충전은 MAIDOL 앱에서 할 수 있어요'}</AppText>}
      </View>

      {history.length > 0 && (
        <View style={{ marginTop: spacing.lg }}>
          <AppText variant="callout" style={{ marginBottom: spacing.sm }}>최근 내역</AppText>
          {history.map((h) => {
            const n = h.stars + h.coupons;
            return (
              <View key={h.seq} style={styles.histRow}>
                <AppText variant="body" style={{ flex: 1 }}>{h.label}</AppText>
                <AppText variant="bodyStrong" style={{ color: n >= 0 ? GOLD : colors.text.secondary }}>
                  {[h.stars ? `${h.stars > 0 ? '+' : ''}${h.stars}★` : '', h.coupons ? `쿠폰 ${h.coupons > 0 ? '+' : ''}${h.coupons}` : '']
                    .filter(Boolean).join(' · ')}
                </AppText>
              </View>
            );
          })}
        </View>
      )}
    </ScrollView>
  );
}

const styles = StyleSheet.create({
  container: { flex: 1, backgroundColor: colors.bg.deepest },
  center: { justifyContent: 'center', alignItems: 'center' },
  content: { padding: spacing.lg, gap: spacing.md, paddingBottom: 48 },
  card: {
    backgroundColor: colors.bg.surface1, borderWidth: 1, borderColor: colors.border.default,
    borderRadius: radius.lg, padding: 14,
  },
  balanceCard: { alignItems: 'center', gap: 2 },
  balanceNum: { fontSize: 36, lineHeight: 44, fontWeight: '700', color: GOLD },
  light: { color: '#d8ccf5' },
  row: { flexDirection: 'row', alignItems: 'center', gap: 12 },
  prodTitle: { fontSize: 16 },
  priceBtn: {
    minWidth: 96, minHeight: 44, paddingHorizontal: 14, borderRadius: 14,
    backgroundColor: colors.accent.primary, alignItems: 'center', justifyContent: 'center',
  },
  histRow: {
    flexDirection: 'row', alignItems: 'center', paddingVertical: 10,
    borderBottomWidth: StyleSheet.hairlineWidth, borderBottomColor: colors.border.subtle,
  },
});

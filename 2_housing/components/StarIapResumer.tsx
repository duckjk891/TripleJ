// ★ 인앱결제 — 앱을 열고 로그인이 끝나면, 결제는 됐는데 충전 확인이 안 된 ★ 거래를 한 번 다시 서버에 보낸다.
// (앱이 결제 직후 꺼졌거나 네트워크·서버 문제였던 경우). 화면은 그리지 않는다.
import { useEffect, useRef } from "react";
import { useAuthStore } from "../stores/authStore";
import { isStarIapSupported, resumePendingStarPurchases } from "../services/starIap";
import { starIapTestEnabled } from "../constants/starIap";

export default function StarIapResumer() {
  const user = useAuthStore((s) => s.user);
  const doneFor = useRef<string | null>(null);
  useEffect(() => {
    if (!user || !isStarIapSupported() || !starIapTestEnabled(user as any)) return;
    const uid = String((user as any).id ?? "");
    if (doneFor.current === uid) return;
    doneFor.current = uid;
    // 시작 직후 다른 일(OTA·로그인 팝업)과 겹치지 않게 잠깐 뒤에
    const t = setTimeout(() => { resumePendingStarPurchases().catch(() => {}); }, 5000);
    return () => clearTimeout(t);
  }, [user]);
  return null;
}

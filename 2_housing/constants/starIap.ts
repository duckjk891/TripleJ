// ★(영상 단위) 인앱결제 시험 스위치 — 마이룸이 생기기 전까지는 시험하는 사람에게만 진입 행을 보인다.
// 개발 빌드(__DEV__) · 관리자 계정(role=admin) · EXPO_PUBLIC_STAR_IAP=1 로 만든 빌드에서만 켜진다.
// 정식 출시 때는 마이룸 ⑧ 에서 들어오게 바꾸고 이 스위치를 지운다.
export function starIapTestEnabled(user: { role?: string } | null | undefined): boolean {
  if (typeof __DEV__ !== "undefined" && __DEV__) return true;
  if (process.env.EXPO_PUBLIC_STAR_IAP === "1") return true;
  return user?.role === "admin";
}

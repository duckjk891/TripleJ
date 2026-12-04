// v3.456 [ReleaseNudge] 만들어 두고 발매하지 않은 곡이 있으면 접속 때 '발매하면 ⭐' 안내(대표 11-29).
//  · 서버 GET /tracks/my/unreleased = 저장만 하고 한 번도 차트에 발매하지 않은 내 곡(숨겼다 다시 올리는 곡은 제외).
//  · 하루(KST) 한 번만 — '다음에'를 눌러도 그날은 다시 묻지 않는다. 계정별로 따로 센다.
//  · 처음 발매하면 서버가 곡마다 ⭐ 를 준다(PUT /tracks/{id} 응답 release_reward). 금액은 서버 값(reward_per_track)을 그대로 쓴다.
import AsyncStorage from '@react-native-async-storage/async-storage';
import api from '../services/api';
import { kstToday } from './diary';

const DAY_KEY = 'release_nudge_day_v1:';

export interface UnreleasedInfo {
  count: number;
  reward: number;
  titles: string[];
}

/** 마지막으로 알려 준 발매 보상 금액(서버 값) — 발매 확인 창 문구용, 모르면 null */
let lastReward: number | null = null;
export const releaseRewardHint = (): number | null => lastReward;

export async function fetchUnreleased(): Promise<UnreleasedInfo | null> {
  try {
    const { data } = await api.get('/tracks/my/unreleased', { timeout: 8000 });
    const reward = Number(data?.reward_per_track) || 0;
    if (reward > 0) lastReward = reward;
    const titles = (Array.isArray(data?.items) ? data.items : []).map((t: any) => String(t?.title || '').trim()).filter(Boolean);
    return { count: Number(data?.count) || 0, reward, titles };
  } catch (err: any) {
    // 서버가 아직 이 주소를 모르면(404) 조용히 넘어간다
    if (__DEV__) console.info('[ReleaseNudge] 조회 실패', { status: err?.response?.status ?? null });
    return null;
  }
}

/** 오늘 이미 안내했나(계정별) */
export async function nudgedToday(uid: string): Promise<boolean> {
  try {
    return (await AsyncStorage.getItem(DAY_KEY + uid)) === kstToday();
  } catch {
    return false;
  }
}

export async function markNudged(uid: string): Promise<void> {
  try {
    await AsyncStorage.setItem(DAY_KEY + uid, kstToday());
  } catch {}
}

/** 안내 문구(순수) */
export function releaseNudgeText(info: UnreleasedInfo): { title: string; body: string } {
  const name = (info.titles[0] || '내 곡').slice(0, 30);
  const head = info.count > 1
    ? `「${name}」 외 ${info.count - 1}곡을 아직 차트에 발매하지 않았어요.`
    : `「${name}」을(를) 아직 차트에 발매하지 않았어요.`;
  const tail = info.reward > 0
    ? (info.count > 1 ? `발매하면 곡마다 ⭐${info.reward}를 드려요.` : `발매하면 ⭐${info.reward}를 드려요.`)
    : '발매하면 다른 사람들도 들을 수 있어요.';
  return { title: '발매하지 않은 곡이 있어요', body: `${head}\n${tail}` };
}

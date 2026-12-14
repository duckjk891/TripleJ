// [ReleaseRequest] v3.474 발매 요청(대표 12-14 "이대로 만들어")
// 낙서장에서 남의 발매 전 곡을 누르면 후렴은 지금처럼 바로 나오고, 같은 곡에 한 번만 팝업으로 [발매 요청하기]를 권한다.
// 요청하면 서버가 곡 주인에게 앱 알림·푸시를 한 번 보낸다. 카드에는 작은 [발매 요청] / [요청했어요 ✓] 버튼이 남는다.
import AsyncStorage from '@react-native-async-storage/async-storage';
import { create } from 'zustand';
import api from './api';
import { showAlert } from '../utils/appAlert';

const PROMPTED_KEY = 'release_req_prompted_v1'; // 팝업을 이미 띄운 곡(기기 기준)
const DONE_KEY = 'release_req_done_v1';         // 내가 요청한 곡(서버 /status 로도 맞춤)
const MAX_KEEP = 300;

interface ReleaseRequestState {
  done: Record<string, true>;
  busy: Record<string, true>;
}

export const useReleaseRequestStore = create<ReleaseRequestState>(() => ({ done: {}, busy: {} }));

let prompted: string[] = [];
let loaded: Promise<void> | null = null;

const short = (id: string) => String(id).slice(-6);

function load(): Promise<void> {
  if (!loaded) {
    loaded = Promise.all([AsyncStorage.getItem(PROMPTED_KEY), AsyncStorage.getItem(DONE_KEY)])
      .then(([p, d]) => {
        try { prompted = JSON.parse(p || '[]'); } catch { prompted = []; }
        let doneIds: string[] = [];
        try { doneIds = JSON.parse(d || '[]'); } catch { doneIds = []; }
        if (doneIds.length) {
          useReleaseRequestStore.setState((s) => ({ done: { ...s.done, ...Object.fromEntries(doneIds.map((id) => [id, true as const])) } }));
        }
      })
      .catch(() => {});
  }
  return loaded;
}

function saveDone() {
  const ids = Object.keys(useReleaseRequestStore.getState().done).slice(-MAX_KEEP);
  AsyncStorage.setItem(DONE_KEY, JSON.stringify(ids)).catch(() => {});
}

function markDone(ids: string[]) {
  if (!ids.length) return;
  useReleaseRequestStore.setState((s) => ({ done: { ...s.done, ...Object.fromEntries(ids.map((id) => [id, true as const])) } }));
  saveDone();
}

/** 낙서장에 보이는 남의 발매 전 곡들 — 내가 이미 요청했는지 서버에서 맞춰 둔다(다른 기기에서 요청한 것 포함). */
export async function syncReleaseRequests(trackIds: string[]): Promise<void> {
  const ids = [...new Set(trackIds.map(String))].slice(0, 50);
  if (!ids.length) return;
  await load();
  try {
    const res = await api.get('/release-requests/status', { params: { ids: ids.join(',') } });
    const got: string[] = Array.isArray(res.data?.requested) ? res.data.requested.map(String) : [];
    markDone(got);
  } catch (err: any) {
    console.warn('[ReleaseRequest] 요청 여부 조회 실패', { status: err?.response?.status });
  }
}

/** [발매 요청하기] — 성공하면 true. 결과는 앱 팝업으로 알려 준다. */
export async function sendReleaseRequest(trackId: string): Promise<boolean> {
  const id = String(trackId);
  await load();
  if (useReleaseRequestStore.getState().done[id]) return true;
  if (useReleaseRequestStore.getState().busy[id]) return false;
  useReleaseRequestStore.setState((s) => ({ busy: { ...s.busy, [id]: true } }));
  try {
    const res = await api.post(`/release-requests/${id}`);
    if (res.data?.released) {
      console.info('[ReleaseRequest] 이미 발매된 곡', { track: short(id) });
      showAlert('이미 발매된 곡이에요', '이제 처음부터 끝까지 들을 수 있어요.');
      return false;
    }
    console.info('[ReleaseRequest] 요청 보냄', { track: short(id), already: !!res.data?.already, count: res.data?.count });
    markDone([id]);
    showAlert('발매 요청을 보냈어요', '곡 주인에게 알림이 갔어요.\n발매되면 처음부터 끝까지 들을 수 있어요.');
    return true;
  } catch (err: any) {
    console.error('[ReleaseRequest] 요청 실패', { track: short(id), status: err?.response?.status });
    showAlert('발매 요청을 보내지 못했어요', '잠시 후 다시 시도해 주세요.');
    return false;
  } finally {
    useReleaseRequestStore.setState((s) => {
      const next = { ...s.busy };
      delete next[id];
      return { busy: next };
    });
  }
}

/** 남의 발매 전 곡을 눌러 후렴이 나올 때 — 같은 곡엔 한 번만 팝업. 이미 요청한 곡이면 띄우지 않는다. */
export async function maybePromptReleaseRequest(trackId: string): Promise<void> {
  const id = String(trackId);
  await load();
  if (useReleaseRequestStore.getState().done[id] || prompted.includes(id)) return;
  prompted = [...prompted, id].slice(-MAX_KEEP);
  AsyncStorage.setItem(PROMPTED_KEY, JSON.stringify(prompted)).catch(() => {});
  console.info('[ReleaseRequest] 팝업', { track: short(id) });
  showAlert(
    '아직 발매 전 곡이에요 🎵',
    '지금은 후렴만 들을 수 있어요.\n일기장 위 🔈 스피커를 켜 두면 일기를 넘길 때마다 후렴이 나와요.',
    [
      { text: '후렴만 들을게요', style: 'cancel' },
      { text: '발매 요청하기', onPress: () => { void sendReleaseRequest(id); } },
    ],
  );
}

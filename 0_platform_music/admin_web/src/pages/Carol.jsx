import { useState, useEffect, useCallback, useRef } from 'react';
import {
  getCarol, setupCarol, setCarolEnabled, getCarolSubmissions, approveCarol, rejectCarol, fetchCarolAudio, errMsg,
} from '../api';
import { formatDate } from './Dashboard';
import { appAlert, appConfirm, appPrompt } from '../components/dialog';
import AuthImage from '../components/AuthImage';

// 캐롤 크루 이벤트(11-24) — 공식이 듣고 캐롤인지 확인 → 승인하면 회원이 스타룰렛을 1번 돌릴 수 있다.
const TABS = [['pending', '확인 대기'], ['approved', '승인'], ['rejected', '반려']];
const REJECT_HINT = '예: 캐롤 느낌이 약해요 / 기존 캐롤의 멜로디·가사를 썼어요';

const mmss = (s) => (s ? `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, '0')}` : '-');

function spinLabel(s) {
  if (s.spin === 'spun') return `스타룰렛 ⭐${s.amount}`;
  if (s.spin === 'fixed') return `어린이 고정 ⭐${s.amount}`;
  if (s.spin === 'ready') return '아직 안 돌림';
  return '';
}

export default function CarolPage() {
  const [info, setInfo] = useState(null);
  const [tab, setTab] = useState('pending');
  const [items, setItems] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState('');
  const [audio, setAudio] = useState(null); // { id, url }
  const audioUrl = useRef(null);

  const loadInfo = useCallback(async () => {
    try { setInfo((await getCarol()).data); } catch { setInfo(null); }
  }, []);

  const loadItems = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      setItems((await getCarolSubmissions(tab)).data.submissions || []);
    } catch (err) {
      setError(errMsg(err, '목록을 불러오지 못했습니다.'));
    } finally {
      setLoading(false);
    }
  }, [tab]);

  useEffect(() => { loadInfo(); }, [loadInfo]);
  useEffect(() => { loadItems(); }, [loadItems]);
  useEffect(() => () => { if (audioUrl.current) URL.revokeObjectURL(audioUrl.current); }, []);

  const run = async (key, fn) => {
    setBusy(key);
    try {
      await fn();
      await Promise.all([loadInfo(), loadItems()]);
    } catch (err) {
      await appAlert(errMsg(err));
    } finally {
      setBusy('');
    }
  };

  const handleSetup = async () => {
    if (!(await appConfirm('공식 계정으로 「MAIDOL 캐롤 크루」와 캐롤 플레이리스트를 만들까요?\n아직 회원에게 이벤트가 보이지는 않아요.'))) return;
    setBusy('setup');
    try {
      await setupCarol(false);
      await loadInfo();
    } catch (err) {
      if (err.response?.data?.code === 'owned' && await appConfirm(errMsg(err))) {
        await run('setup', () => setupCarol(true));
      } else if (err.response?.data?.code !== 'owned') {
        await appAlert(errMsg(err));
      }
    } finally {
      setBusy('');
    }
  };

  const handleEnabled = async (on) => {
    const msg = on
      ? '이벤트를 시작할까요?\n지금부터 앱에 크리스마스 이벤트가 보이고 회원이 캐롤을 업로드할 수 있어요.'
      : '이벤트를 멈출까요?\n앱에서 사라지고 업로드와 스타룰렛이 모두 멈춰요. 다시 시작하면 이어집니다.';
    if (await appConfirm(msg)) await run('enabled', () => setCarolEnabled(on));
  };

  const handlePlay = async (it) => {
    setBusy(`play-${it.id}`);
    try {
      const res = await fetchCarolAudio(it.id);
      if (audioUrl.current) URL.revokeObjectURL(audioUrl.current);
      audioUrl.current = URL.createObjectURL(res.data);
      setAudio({ id: it.id, url: audioUrl.current });
    } catch {
      await appAlert('곡을 불러오지 못했습니다.');
    } finally {
      setBusy('');
    }
  };

  const handleApprove = async (it) => {
    if (!(await appConfirm(`"${it.title}"을(를) 캐롤로 승인할까요?\n크루 플레이리스트에 담기고 회원이 스타룰렛을 1번 돌릴 수 있어요. 되돌릴 수 없어요.`))) return;
    await run(it.id, async () => {
      const r = await approveCarol(it.id);
      if (!r.data.playlist_added) await appAlert('승인됐지만 크루 플레이리스트에는 담지 못했어요. 앱에서 직접 담아 주세요.');
    });
  };

  const handleReject = async (it) => {
    const reason = await appPrompt(`"${it.title}"을(를) 반려할까요?\n이유는 회원에게 그대로 보여요(60자).`, REJECT_HINT);
    if (reason === null) return;
    await run(it.id, () => rejectCarol(it.id, reason));
  };

  const b = info?.budget;

  return (
    <div>
      <h2 className="page-title">크리스마스 스타룰렛</h2>

      {info && (
        <>
          <div className="card">
            <div className="kv">
              <span>상태</span>
              <span>
                {info.enabled ? <span className="badge badge--green">진행 중</span> : <span className="badge badge--gray">시작 전 · 멈춤</span>}
                {' '}업로드 {formatDate(info.from)} ~ {formatDate(info.submit_until)}
              </span>
              <span>크루</span>
              <span>{info.club ? `${info.club.name} · 멤버 ${info.club.member_count}명` : '아직 없어요'}</span>
              <span>스타룰렛</span>
              <span>{info.wheel.map((w) => `⭐${w.amount} ${w.percent}%`).join(' · ')}</span>
            </div>
            <div className="actions" style={{ marginTop: 12 }}>
              {!(info.club && info.playlist_id)
                ? <button className="btn btn--primary" disabled={!!busy} onClick={handleSetup}>캐롤 크루 만들기</button>
                : info.enabled
                  ? <button className="btn btn--danger" disabled={!!busy} onClick={() => handleEnabled(false)}>이벤트 멈추기</button>
                  : <button className="btn btn--primary" disabled={!!busy} onClick={() => handleEnabled(true)}>이벤트 시작</button>}
            </div>
          </div>

          <div className="stats-grid">
            <div className="stat-card stat-card--link" onClick={() => setTab('pending')}>
              <div className="stat-label">확인 대기</div>
              <div className={`stat-value ${info.counts.pending ? 'warn' : ''}`}>{info.counts.pending}</div>
            </div>
            <div className="stat-card stat-card--link" onClick={() => setTab('approved')}>
              <div className="stat-label">승인</div><div className="stat-value">{info.counts.approved}</div>
            </div>
            <div className="stat-card"><div className="stat-label">아직 안 돌림</div><div className="stat-value">{info.ready}</div></div>
            <div className="stat-card"><div className="stat-label">지급한 별</div><div className="stat-value">{b.granted}</div></div>
            <div className="stat-card"><div className="stat-label">예상 / 상한</div><div className="stat-value">{b.expected} / {b.cap}</div></div>
          </div>
        </>
      )}

      <div className="filters">
        <div className="filter-group">
          {TABS.map(([v, l]) => (
            <button key={v} className={`filter-btn ${tab === v ? 'active' : ''}`} onClick={() => setTab(v)}>{l}</button>
          ))}
        </div>
      </div>

      {error && <p className="error-msg">{error}</p>}
      {loading ? <p className="loading">로딩 중…</p> : (
        <div className="table-wrap">
          <table>
            <thead>
              <tr><th>커버</th><th>곡</th><th>올린 사람</th><th>듣기 · 가사</th><th>업로드</th><th>확인</th></tr>
            </thead>
            <tbody>
              {items.map((it) => (
                <tr key={it.id}>
                  <td><AuthImage objectName={it.track?.cover_object} /></td>
                  <td className="cell-main" style={{ minWidth: 150 }}>
                    {it.track?.title || it.title}
                    <div className="cell-sub">
                      {it.track ? `${it.track.artist_name || '-'} · ${mmss(it.track.duration_sec)} · ${[].concat(it.track.genre || []).join(', ') || '장르 없음'}` : '지워진 곡'}
                    </div>
                    {it.track && !it.track.is_public && <span className="badge badge--red">비공개</span>}
                  </td>
                  <td>{it.nickname || '-'}</td>
                  <td style={{ minWidth: 220 }}>
                    {it.track && (
                      <div className="actions">
                        <button className="btn btn--sm" disabled={busy === `play-${it.id}`} onClick={() => handlePlay(it)}>
                          {busy === `play-${it.id}` ? '불러오는 중…' : '▶ 듣기'}
                        </button>
                        <button className="btn btn--sm" onClick={() => appAlert(`${it.title}\n\n${it.track.lyrics || '(가사 없음)'}`)}>가사</button>
                      </div>
                    )}
                    {audio?.id === it.id && <audio src={audio.url} controls autoPlay style={{ width: 220, marginTop: 6 }} />}
                  </td>
                  <td className="nowrap" style={{ fontSize: '0.8rem' }}>{formatDate(it.created_at)}</td>
                  <td>
                    {it.status === 'pending' ? (
                      <div className="actions" style={{ flexWrap: 'nowrap' }}>
                        <button className="btn btn--sm btn--primary" disabled={!!busy || !it.track} onClick={() => handleApprove(it)}>승인</button>
                        <button className="btn btn--sm btn--danger" disabled={!!busy} onClick={() => handleReject(it)}>반려</button>
                      </div>
                    ) : (
                      <span style={{ fontSize: '0.82rem' }}>{it.status === 'approved' ? spinLabel(it) : it.reason}</span>
                    )}
                  </td>
                </tr>
              ))}
              {items.length === 0 && <tr><td colSpan={6} className="td-empty">곡이 없습니다</td></tr>}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

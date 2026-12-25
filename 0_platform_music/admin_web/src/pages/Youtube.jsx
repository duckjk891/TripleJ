import { useState, useEffect } from 'react';
import { getYoutubeVisits } from '../api';

// v3.466 유튜브 유입 — 유튜브 영상 설명 링크(maidol.ai.kr/y/곡ID)로 웹앱에 들어온 방문(대표 12-10)
//  방문 → (휴대폰) 5초 들은 뒤 앱 설치 팝업 → 스토어 클릭. 곡별 합계 + 날짜·곡별.
const DAYS_OPTS = [7, 30, 90];
// 곡 제목 → 채널 가로 영상(전체 곡 재생) — 새 영상을 올리면 여기에 추가
const YT_VIDEO_BY_TITLE = {
  '이제 내 차례야': 'y8pxzeUA1pQ',
  '다가오지마': 'B-o3j2u0qoY',
  '더 나오려는 것을 막는 것일뿐': 'hNRLuzVT1w8',
  '다 줄게': '4iK3-OmdORo',
  '캪틴큐': 'cji9UguX55E',
  '착각 착각 마': '_hHeTQcHYd8',
  '똑같이': 'an4xC3SWtEk',
  '알았는데': 'Uek8Sk6fdq0',
  '유행은 너무 빨라': 'k-bsz7BbsIs',
  '집안일 송': 'tggQJuJonxs',
  '아직, 아이': 'KGrn6rYrLKs',
  '그냥 친구야': 'QEM2-4FC9i0',
  '혼내줄 테야': 'y2C2Lja4gn0',
  '네네 갑니다': 'pvRpcW8e6o0',
  '남자가 고기도 못 굽냐': 'P1fZZkpTE9w',
  '어른이 되고 싶었지': 'DCGiW3MTlS4',
  '두툼 두툼': '6S1A-sAYXhw',
  '본전': '2iaAr6dljuI',
  '맛있는 게 너무 많아': 'wqyG1ZfkWdM',
};

const pct = (a, b) => (b ? `${Math.round((a / b) * 100)}%` : '-');

function TrackCell({ r }) {
  const vid = r.title ? YT_VIDEO_BY_TITLE[r.title] : null;
  return (
    <td>
      <div className="cell-main">{r.title || (r.track_id ? '(삭제·비공개 곡)' : '채널 프로필 링크')}</div>
      <div className="cell-sub">
        {r.artist || ''}
        {vid && <> · <a href={`https://youtu.be/${vid}`} target="_blank" rel="noreferrer">유튜브 영상</a></>}
      </div>
    </td>
  );
}

function Nums({ r }) {
  return (
    <>
      <td className="cell-main">{r.visits}</td>
      <td>{r.visitors}</td>
      <td>{r.popups_auto}<span className="cell-sub"> / {r.popups}</span></td>
      <td className="cell-main">{r.store_clicks}<span className="cell-sub"> (안드 {r.store_android} · 아이폰 {r.store_ios})</span></td>
      <td>{pct(r.clickers, r.visitors)}</td>
    </>
  );
}

const HEAD = (
  <>
    <th>방문</th><th>방문 기기</th><th>자동 팝업 / 전체 팝업</th><th>스토어 클릭</th><th>클릭 비율</th>
  </>
);

// v3.468 들어온 뒤 어떻게 됐나 — 기기 1대 = 1명, 넷 중 하나(앱으로 이어짐 > 웹에서 계속 > 스토어만 > 한 번 듣고 끝)
const KINDS = [
  ['app', '앱으로 이어짐', '같은 계정이 휴대폰 앱에서도 쓰임'],
  ['web_continue', '웹에서 계속', '다른 날 다시 왔거나 웹에서 로그인'],
  ['store_only', '스토어로만 이동', '설치 버튼은 눌렀지만 그 뒤 확인 안 됨'],
  ['once', '한 번 듣고 끝', ''],
];

function Journey({ j }) {
  if (!j) return <div className="card"><p className="cell-sub">들어온 뒤 행동을 불러오지 못했습니다.</p></div>;
  const t = j.totals;
  return (
    <div className="card">
      <h3 className="section-title">들어온 뒤 어떻게 됐나 (기기 {t.visitors}대)</h3>
      <div className="stats-grid">
        {KINDS.map(([k, label, sub]) => (
          <div key={k} className="stat-card">
            <span className="stat-label">{label}</span>
            <span className="stat-value">{t[k]}<span className="cell-sub"> ({pct(t[k], t.visitors)})</span></span>
            {sub && <span className="cell-sub">{sub}</span>}
          </div>
        ))}
      </div>
      <p className="cell-sub">
        로그인 {t.signed_in}대 (새로 가입 {t.new_signup} · 원래 회원 {t.existing_user}) · 다른 날 다시 옴 {t.returned} · 곡 만듦 {t.made_song}
        {' '}· 기기: 안드로이드 {t.dev_android} · 아이폰 {t.dev_ios} · PC {t.dev_desktop} · 모름 {t.dev_unknown}
      </p>
      <div className="table-wrap">
        <table>
          <thead><tr><th>처음 들어온 곡</th><th>기기</th>{KINDS.map(([k, label]) => <th key={k}>{label}</th>)}<th>새로 가입</th><th>곡 만듦</th></tr></thead>
          <tbody>
            {j.tracks.map((r) => (
              <tr key={r.track_id || '-'}>
                <TrackCell r={r} />
                <td className="cell-main">{r.visitors}</td>
                {KINDS.map(([k]) => <td key={k}>{r[k]}</td>)}
                <td>{r.new_signup}</td>
                <td>{r.made_song}</td>
              </tr>
            ))}
            {j.tracks.length === 0 && <tr><td colSpan={8} className="td-empty">기간 내 유튜브 링크 방문이 없습니다</td></tr>}
          </tbody>
        </table>
      </div>
      <p className="cell-sub">
        앱 사용은 웹과 앱에서 같은 계정으로 로그인했을 때만 이어서 확인됩니다. 앱을 깔고 아직 로그인하지 않았다면 '스토어로만 이동'에 남습니다.
        안드로이드 설치 수 자체는 Play Console › 획득 보고서에서 유입 경로(utm_source=youtube, 캠페인=곡 ID)로 따로 볼 수 있습니다. 기기 종류는 12-10 이후 방문부터 잡힙니다.
      </p>
    </div>
  );
}

// v3.470 방문자 목록 — 기기(사람) 한 줄씩, 대표 12-14 "사용자에 대한 정보"
const KIND_LABEL = Object.fromEntries(KINDS.map(([k, label]) => [k, label]));
const DEVICE_LABEL = { android: '안드로이드', ios: '아이폰', desktop: 'PC', unknown: '모름' };
const kst = (iso) => {
  const d = new Date(iso);
  const k = new Date(d.getTime() + 9 * 3600 * 1000);
  const p = (n) => String(n).padStart(2, '0');
  return `${p(k.getUTCMonth() + 1)}-${p(k.getUTCDate())} ${p(k.getUTCHours())}:${p(k.getUTCMinutes())}`;
};

function Visitors({ j }) {
  if (!j || !j.visitors) return null;
  const rows = j.visitors.filter((v) => !v.bot);
  return (
    <div className="card">
      <h3 className="section-title">방문자 목록 ({rows.length}명)</h3>
      <p className="cell-sub">
        한 줄 = 기기 1대(사람 1명으로 봄). 로그인하지 않은 사람은 '비회원 · 기기 끝 4자리'로 보이고, 나중에 그 기기에서 가입·로그인하면 계정이 붙습니다.
      </p>
      <div className="table-wrap">
        <table>
          <thead><tr><th>처음 들어온 때 (KST)</th><th>곡(영상)</th><th>기기</th><th>누구</th><th>그 뒤</th><th>스토어 클릭</th><th>들어온 날 수</th><th>곡 만듦</th></tr></thead>
          <tbody>
            {rows.map((v) => (
              <tr key={`${v.first_at}-${v.device_tail}-${v.track_id || '-'}`} style={v.bot ? { opacity: 0.5 } : undefined}>
                <td className="nowrap">{kst(v.first_at)}</td>
                <td>{v.title || (v.track_id ? '(삭제·비공개 곡)' : '채널 프로필 링크')}</td>
                <td className="nowrap">{DEVICE_LABEL[v.device] || v.device}</td>
                <td>
                  {v.users.length === 0
                    ? <span className="cell-sub">{v.bot ? '자동 방문(봇 추정)' : '비회원'} · {v.device_tail}</span>
                    : v.users.map((u) => (
                      <div key={u.id}>
                        <span className="cell-main">{u.nickname || '(닉네임 없음)'}</span>
                        <span className="cell-sub"> {u.new_signup ? '새로 가입' : '원래 회원'}{u.app ? ' · 앱 사용' : ''}</span>
                      </div>
                    ))}
                </td>
                <td className="nowrap">{KIND_LABEL[v.kind] || v.kind}</td>
                <td>{v.store ? '눌렀음' : '-'}</td>
                <td>{v.days}</td>
                <td>{v.made_song ? '만듦' : '-'}</td>
              </tr>
            ))}
            {rows.length === 0 && <tr><td colSpan={8} className="td-empty">기간 내 방문자가 없습니다</td></tr>}
          </tbody>
        </table>
      </div>
    </div>
  );
}

export default function YoutubePage() {
  const [days, setDays] = useState(30);
  const [data, setData] = useState(null);
  const [error, setError] = useState('');

  useEffect(() => {
    setData(null);
    setError('');
    getYoutubeVisits(days).then((r) => setData(r.data)).catch(() => setError('유튜브 유입 데이터를 불러오지 못했습니다.'));
  }, [days]);

  const t = data?.totals;

  return (
    <div>
      <h2 className="page-title">유튜브 유입</h2>
      <div className="filters">
        <div className="filter-group">
          {DAYS_OPTS.map((d) => (
            <button key={d} className={`filter-btn ${days === d ? 'active' : ''}`} onClick={() => setDays(d)}>최근 {d}일</button>
          ))}
        </div>
      </div>
      {error && <p className="error-msg">{error}</p>}
      {!data ? (!error && <p className="loading">로딩 중…</p>) : (
        <>
          <div className="stats-grid">
            <div className="stat-card"><span className="stat-label">방문 (최근 {days}일)</span><span className="stat-value">{t.visits}</span><span className="cell-sub">기기 {t.visitors}대</span></div>
            <div className="stat-card"><span className="stat-label">자동 설치 팝업</span><span className="stat-value">{t.popups_auto}</span><span className="cell-sub">버튼 포함 전체 {t.popups}</span></div>
            <div className="stat-card"><span className="stat-label">스토어 클릭</span><span className="stat-value">{t.store_clicks}</span><span className="cell-sub">안드 {t.store_android} · 아이폰 {t.store_ios}</span></div>
            <div className="stat-card"><span className="stat-label">방문 기기 중 클릭</span><span className="stat-value">{pct(t.clickers, t.visitors)}</span><span className="cell-sub">{t.clickers}대</span></div>
          </div>
          {data.excluded && (
            <p className="cell-sub" style={{ marginBottom: 12 }}>
              유튜브 링크 검사 기계 {data.excluded.bot}대 · 내부 시험 {data.excluded.internal}대는 이 화면의 모든 숫자와 목록에서 뺐습니다
              (영상을 올리는 순간 유튜브·구글이 링크를 열어 보는 방문).
            </p>
          )}

          <Journey j={data.journey} />
          <Visitors j={data.journey} />

          <div className="card">
            <h3 className="section-title">곡(영상)별</h3>
            <div className="table-wrap">
              <table>
                <thead><tr><th>곡</th>{HEAD}</tr></thead>
                <tbody>
                  {data.tracks.map((r) => (
                    <tr key={r.track_id || '-'}><TrackCell r={r} /><Nums r={r} /></tr>
                  ))}
                  {data.tracks.length === 0 && <tr><td colSpan={6} className="td-empty">기간 내 유튜브 링크 방문이 없습니다</td></tr>}
                </tbody>
              </table>
            </div>
          </div>

          <div className="card">
            <h3 className="section-title">날짜별</h3>
            <div className="table-wrap">
              <table>
                <thead><tr><th>날짜</th><th>곡</th>{HEAD}</tr></thead>
                <tbody>
                  {data.daily.map((r) => (
                    <tr key={`${r.date}-${r.track_id || '-'}`}><td className="nowrap">{r.date}</td><TrackCell r={r} /><Nums r={r} /></tr>
                  ))}
                  {data.daily.length === 0 && <tr><td colSpan={7} className="td-empty">기간 내 유튜브 링크 방문이 없습니다</td></tr>}
                </tbody>
              </table>
            </div>
          </div>
          <p className="cell-sub" style={{ marginBottom: 20 }}>
            유튜브 설명 링크(maidol.ai.kr/y/곡ID)와 채널 프로필 링크(maidol.ai.kr/yc, 12-12부터)로 들어온 웹 방문만 셉니다. 설치 팝업·스토어 클릭은 휴대폰 웹에서만 생깁니다(PC 방문은 방문만).
            날짜는 한국 시간, 기기 수는 같은 휴대폰·브라우저를 1대로 셉니다. 12-10 이전 방문과 옛 링크(maidol.ai.kr/c/…)는 명함 QR 과 구분되지 않아 빠집니다.
          </p>
        </>
      )}
    </div>
  );
}

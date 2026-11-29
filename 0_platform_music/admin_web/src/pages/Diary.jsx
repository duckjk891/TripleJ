// v3.456 [AdminDiary] 낙서장 관리 (대표 11-29) — 사용자 낙서 목록·검색·상세(쓴 순서 그대로)·숨기기/되돌리기·공지 올리기.
// 지우지 않는다: 숨기기 = 신고 블라인드와 같은 방식(앱에서 안 보임), 되돌리기로 원래 공개 상태 복원.
// 댓글은 기존 피드 화면과 같은 주소(/admin/feeds/{id}/comments)로 읽기만.
import { useState, useEffect, useCallback } from 'react';
import { getAdminDiary, getAdminDiaryDetail, setAdminDiaryHidden, setAdminDiaryPinned, getFeedComments } from '../api';
import AuthImage from '../components/AuthImage';
import { appAlert, appConfirm, appPrompt } from '../components/dialog';
import { formatDate } from './Dashboard';

const errMsg = (err, fallback) => err.response?.data?.error || err.response?.data?.detail || fallback;

const FILTERS = [
  { key: 'all', label: '전체' },
  { key: 'public', label: '전체 공개' },
  { key: 'followers', label: '팔로워 공개' },
  { key: 'private', label: '나만 보기' },
  { key: 'with_song', label: '곡 붙은 낙서' },
  { key: 'unreleased_song', label: '발매 전 곡' },
  { key: 'pinned', label: '공지에 올림' },
  { key: 'hidden', label: '숨김' },
];

const VIS = {
  public: { label: '전체 공개', cls: 'badge--green' },
  followers: { label: '팔로워 공개', cls: 'badge--amber' },
  private: { label: '나만 보기', cls: 'badge--gray' },
};

function TrackChips({ tracks }) {
  if (!tracks?.length) return <span className="cell-sub">-</span>;
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
      {tracks.map((t) => (
        <div key={t.id} style={{ display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap' }}>
          <span className="cell-main" style={{ fontSize: '0.85rem' }}>🎵 {t.title || '(제목 없음)'}</span>
          {t.deleted ? <span className="badge badge--gray">삭제된 곡</span>
            : t.is_public ? <span className="badge badge--green">발매</span>
              : <span className="badge badge--amber">발매 전</span>}
          {t.report_blinded && <span className="badge badge--red">곡 블라인드</span>}
        </div>
      ))}
    </div>
  );
}

function Detail({ id, onChanged, onClose }) {
  const [d, setD] = useState(null);
  const [comments, setComments] = useState(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      const res = await getAdminDiaryDetail(id);
      setD(res.data.diary);
    } catch (err) {
      setD({ error: errMsg(err, '불러오지 못했습니다.') });
    }
    getFeedComments(id).then((r) => setComments(r.data.comments || [])).catch(() => setComments([]));
  }, [id]);
  useEffect(() => { load(); }, [load]);

  const toggleHidden = async () => {
    if (!d) return;
    let reason = null;
    if (!d.hidden) {
      reason = await appPrompt('이 낙서를 숨길까요? 앱에서 작성자 외에는 보이지 않게 됩니다(지우지 않음, 되돌리기 가능).\n숨기는 이유(관리 기록용, 선택)', '예: 개인정보 노출');
      if (reason === null) return;
    } else if (!(await appConfirm('숨김을 풀고 원래 공개 상태로 되돌릴까요?'))) return;
    setBusy(true);
    try {
      await setAdminDiaryHidden(id, !d.hidden, reason || null);
      await load();
      onChanged?.();
    } catch (err) {
      await appAlert(errMsg(err, '처리하지 못했습니다.'));
    } finally {
      setBusy(false);
    }
  };

  const togglePin = async () => {
    if (!d) return;
    const msg = d.notice_pinned
      ? '공지에서 내릴까요? 낙서장 [전체]에 다시 보입니다.'
      : '이 낙서를 작성자 그대로 낙서장 [공지]에 올릴까요?\n([전체]에서는 빠지고 [공지]에서만 보입니다.)';
    if (!(await appConfirm(msg))) return;
    setBusy(true);
    try {
      await setAdminDiaryPinned(id, !d.notice_pinned);
      await load();
      onChanged?.();
    } catch (err) {
      await appAlert(errMsg(err, '처리하지 못했습니다.'));
    } finally {
      setBusy(false);
    }
  };

  if (!d) return <p className="loading">로딩 중…</p>;
  if (d.error) return <p className="error-msg">{d.error}</p>;
  const vis = VIS[d.visibility] || VIS.public;
  return (
    <div>
      <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', marginBottom: 10 }}>
        <span className={`badge ${vis.cls}`}>{vis.label}</span>
        {d.hidden && <span className="badge badge--red">숨김{d.hidden_by_admin ? '(관리자)' : '(신고)'}</span>}
        {d.notice_pinned && <span className="badge badge--purple">공지에 올림</span>}
        {d.mood && <span className="badge badge--gray">기분 {d.mood}</span>}
        <span className="cell-sub">좋아요 {d.like_count} · 댓글 {d.comment_count} · 글자 {d.text_len}</span>
      </div>
      {d.hidden && d.admin_hidden_reason && <p className="cell-sub" style={{ marginBottom: 8 }}>숨긴 이유: {d.admin_hidden_reason} ({formatDate(d.admin_hidden_at)})</p>}
      <div className="feed-body">
        {d.title && <h4 style={{ marginBottom: 6 }}>{d.title}</h4>}
        {(d.blocks || []).map((b, i) => {
          if (b.type === 'text') return <div key={i} style={{ whiteSpace: 'pre-wrap', lineHeight: 1.6, marginBottom: 8 }}>{b.text}</div>;
          if (b.type === 'image') return <div key={i} style={{ marginBottom: 8 }}><AuthImage objectName={b.object_name} className="thumb feed-img" /></div>;
          if (b.type === 'track') return <div key={i} style={{ marginBottom: 8 }}><TrackChips tracks={[b.track]} /></div>;
          return null;
        })}
        {d.bgm_track && (
          <div style={{ marginTop: 6 }}><span className="cell-sub">오늘의 BGM</span><TrackChips tracks={[d.bgm_track]} /></div>
        )}
      </div>
      <h4 className="section-title" style={{ marginTop: 14 }}>댓글 {comments ? comments.length : ''}</h4>
      {comments === null && <p className="loading">로딩 중…</p>}
      {comments && comments.length === 0 && <p className="cell-sub">댓글이 없습니다.</p>}
      {(comments || []).map((c) => (
        <div key={c.id} className={`comment ${c.parent_id ? 'comment--reply' : ''}`}>
          <span className="cell-main">{c.author_nickname}</span> <span className="cell-sub">{formatDate(c.created_at)}</span>
          <div style={{ whiteSpace: 'pre-wrap', margin: '4px 0' }}>{c.text}</div>
        </div>
      ))}
      <div className="modal__footer" style={{ gap: 8, flexWrap: 'wrap' }}>
        <button className="btn" disabled={busy || d.hidden || d.visibility !== 'public'} onClick={togglePin}
          title={d.visibility !== 'public' ? '전체 공개 낙서만 공지에 올릴 수 있어요' : ''}>
          {d.notice_pinned ? '공지에서 내리기' : '공지에 올리기'}
        </button>
        <button className={`btn ${d.hidden ? '' : 'btn--danger'}`} disabled={busy} onClick={toggleHidden}>
          {d.hidden ? '숨김 풀기' : '숨기기'}
        </button>
        <button className="btn" onClick={onClose}>닫기</button>
      </div>
    </div>
  );
}

export default function DiaryPage() {
  const [filter, setFilter] = useState('all');
  const [q, setQ] = useState('');
  const [query, setQuery] = useState('');
  const [page, setPage] = useState(1);
  const [data, setData] = useState(null);
  const [open, setOpen] = useState(null);

  const load = useCallback(async () => {
    try {
      const res = await getAdminDiary({ filter, q: query || undefined, page, limit: 20 });
      setData(res.data);
    } catch (err) {
      setData({ error: errMsg(err, '낙서를 불러오지 못했습니다.') });
    }
  }, [filter, query, page]);
  useEffect(() => { load(); }, [load]);

  const s = data?.summary;
  const cards = s ? [
    { label: '전체 낙서', value: s.total },
    { label: '오늘 낙서', value: s.today },
    { label: '최근 7일 낙서', value: s.last7d },
    { label: '최근 7일 쓴 사람', value: s.writers7d },
    { label: '곡 붙은 낙서', value: s.with_song, f: 'with_song' },
    { label: '공지에 올림', value: s.pinned, f: 'pinned' },
    { label: '숨김', value: s.hidden, f: 'hidden', warn: s.hidden > 0 },
  ] : [];

  return (
    <div>
      <h2 className="page-title">낙서장</h2>
      {s && (
        <div className="stats-grid">
          {cards.map((c) => (
            <div key={c.label} className={`stat-card ${c.f ? 'stat-card--link' : ''}`}
              onClick={c.f ? () => { setFilter(c.f); setPage(1); } : undefined}>
              <span className="stat-label">{c.label}</span>
              <span className={`stat-value ${c.warn ? 'warn' : ''}`}>{c.value}</span>
            </div>
          ))}
        </div>
      )}
      <div className="filters">
        <div className="filter-group" style={{ flexWrap: 'wrap' }}>
          {FILTERS.map((f) => (
            <button key={f.key} className={`filter-btn ${filter === f.key ? 'active' : ''}`}
              onClick={() => { setFilter(f.key); setPage(1); }}>{f.label}</button>
          ))}
        </div>
        <form className="filter-group" onSubmit={(e) => { e.preventDefault(); setQuery(q.trim()); setPage(1); }}>
          <input className="input" placeholder="닉네임·글 내용 검색" value={q} maxLength={50} onChange={(e) => setQ(e.target.value)} />
          <button className="btn btn--sm" type="submit">검색</button>
          {query && <button className="btn btn--sm" type="button" onClick={() => { setQ(''); setQuery(''); setPage(1); }}>지우기</button>}
        </form>
      </div>
      {!data && <p className="loading">로딩 중…</p>}
      {data?.error && <p className="error-msg">{data.error}</p>}
      {data && !data.error && (
        <>
          <div className="table-wrap">
            <table>
              <thead><tr><th>사진</th><th>낙서</th><th>작성자</th><th>날짜</th><th>곡</th><th>공개</th><th>반응</th><th>올린 시각</th></tr></thead>
              <tbody>
                {data.items.map((f) => {
                  const vis = VIS[f.visibility] || VIS.public;
                  return (
                    <tr key={f.id} style={{ cursor: 'pointer' }} onClick={() => setOpen(f)}>
                      <td>{f.first_image ? <AuthImage objectName={f.first_image} /> : <div className="thumb thumb--placeholder">글</div>}</td>
                      <td style={{ maxWidth: 360 }}>
                        <div className="inbox-preview">{f.excerpt || (f.image_count ? `사진 ${f.image_count}장` : '-')}</div>
                        <div style={{ display: 'flex', gap: 4, flexWrap: 'wrap', marginTop: 4 }}>
                          {f.hidden && <span className="badge badge--red">숨김</span>}
                          {f.notice_pinned && <span className="badge badge--purple">공지</span>}
                          {f.image_count > 0 && <span className="badge badge--gray">사진 {f.image_count}</span>}
                        </div>
                      </td>
                      <td>{f.author_nickname || '-'}</td>
                      <td className="nowrap">{f.diary_date}{f.mood ? ` · ${f.mood}` : ''}</td>
                      <td style={{ maxWidth: 220 }}><TrackChips tracks={f.tracks} /></td>
                      <td><span className={`badge ${vis.cls}`}>{vis.label}</span></td>
                      <td className="nowrap">♥ {f.like_count} · 💬 {f.comment_count}</td>
                      <td className="nowrap">{formatDate(f.created_at)}</td>
                    </tr>
                  );
                })}
                {data.items.length === 0 && <tr><td colSpan={8} className="td-empty">낙서가 없습니다</td></tr>}
              </tbody>
            </table>
          </div>
          {data.pagination.totalPages > 1 && (
            <div className="pagination">
              <button className="btn btn--sm" disabled={page <= 1} onClick={() => setPage((p) => p - 1)}>이전</button>
              <span className="pagination__info">{page} / {data.pagination.totalPages} (총 {data.pagination.total})</span>
              <button className="btn btn--sm" disabled={page >= data.pagination.totalPages} onClick={() => setPage((p) => p + 1)}>다음</button>
            </div>
          )}
        </>
      )}
      {open && (
        <div className="modal-overlay" onClick={() => setOpen(null)}>
          <div className="modal modal--wide" onClick={(e) => e.stopPropagation()}>
            <h3 className="modal__title">{open.author_nickname} · {open.diary_date} 낙서</h3>
            <Detail id={open.id} onChanged={load} onClose={() => setOpen(null)} />
          </div>
        </div>
      )}
    </div>
  );
}

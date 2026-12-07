import React, { useEffect, useState } from 'react';
import {
  IconActivity,
  IconAlert,
  IconBell,
  IconBuilding,
  IconCheck,
  IconClock,
  IconDownload,
  IconEye,
  IconEyeOff,
  IconFileText,
  IconLayers,
  IconLock,
  IconPlus,
  IconRefresh,
  IconSend,
  IconServer,
  IconShield,
  IconSparkles,
  IconTrash,
  IconXCircle,
  IconZap,
} from './icons';

export const STATUS_META = {
  submitted: { label: 'Đã nộp', tone: 'info' },
  reviewing: { label: 'Đang xem xét', tone: 'warn' },
  in_review: { label: 'Đang đánh giá', tone: 'warn' },
  shortlisted: { label: 'Vào vòng sau', tone: 'info' },
  interview: { label: 'Mời phỏng vấn', tone: 'warn' },
  accepted: { label: 'Đã nhận', tone: 'ok' },
  hired: { label: 'Đã tuyển', tone: 'ok' },
  rejected: { label: 'Từ chối', tone: 'err' },
  withdrawn: { label: 'Đã rút hồ sơ', tone: 'err' },
  pending: { label: 'Chờ trích xuất', tone: 'warn' },
  ready: { label: 'Đã trích xuất', tone: 'ok' },
  deleted: { label: 'Đã xóa', tone: 'err' },
  queued: { label: 'Đang chờ xử lý', tone: 'warn' },
  running: { label: 'Đang xử lý', tone: 'info' },
  processing: { label: 'Đang xử lý', tone: 'info' },
  succeeded: { label: 'Hoàn tất', tone: 'ok' },
  done: { label: 'Sẵn sàng AI', tone: 'ok' },
  failed: { label: 'Lỗi xử lý', tone: 'err' },
  cancelled: { label: 'Đã hủy', tone: 'err' },
  draft: { label: 'Bản nháp', tone: 'warn' },
  open: { label: 'Đang tuyển', tone: 'ok' },
  closed: { label: 'Đã đóng', tone: 'err' },
};

const G3_REVIEW_STATUSES = ['submitted', 'in_review', 'shortlisted', 'hired', 'rejected'];

export const CRITERIA_KINDS = [
  { value: 'skill', label: 'Kỹ năng' },
  { value: 'experience', label: 'Kinh nghiệm' },
  { value: 'education', label: 'Học vấn' },
  { value: 'general', label: 'Chung' },
];

export const JOB_STATUS_OPTIONS = [
  { value: 'open', label: 'Đang tuyển (open)' },
  { value: 'draft', label: 'Bản nháp (draft)' },
  { value: 'closed', label: 'Đã đóng (closed)' },
];

export function sanitizeCriteria(items) {
  return (items || [])
    .map((c) => ({
      kind: ['skill', 'experience', 'education', 'general'].includes(c.kind) ? c.kind : 'general',
      requirement: String(c.requirement || '').trim(),
      required: Boolean(c.required),
    }))
    .filter((c) => c.requirement.length > 0);
}

function shortId(value, maxLen = 18) {
  const s = String(value || '');
  if (s.length <= maxLen) return s;
  return `${s.slice(0, 8)}…${s.slice(-6)}`;
}

function normalizeBreakers(raw) {
  if (!raw) return [];
  if (Array.isArray(raw)) {
    return raw.map((b, idx) => ({
      name: b.name || b.dependency || `breaker-${idx + 1}`,
      state: String(b.state || b.status || 'unknown').toLowerCase(),
      failures: b.failures ?? b.failure_count ?? null,
      cooldown: b.cooldown_remaining ?? b.cooldown_seconds ?? null,
      lastError: b.last_error || null,
    }));
  }
  if (typeof raw === 'object') {
    const entries = [];
    for (const [group, val] of Object.entries(raw)) {
      if (typeof val === 'string') {
        entries.push({ name: group, state: val.toLowerCase(), failures: null, cooldown: null, lastError: null });
      } else if (val && typeof val === 'object' && !Array.isArray(val)) {
        if ('state' in val || 'status' in val) {
          entries.push({
            name: val.name || group,
            state: String(val.state || val.status || 'unknown').toLowerCase(),
            failures: val.failures ?? val.failure_count ?? null,
            cooldown: val.cooldown_remaining ?? val.cooldown_seconds ?? null,
            lastError: val.last_error || null,
          });
        } else {
          const hostEntries = Object.entries(val);
          if (hostEntries.length === 0) {
            entries.push({ name: group, state: 'closed', failures: null, cooldown: null, lastError: null });
          } else {
            for (const [host, hostVal] of hostEntries) {
              if (typeof hostVal === 'string') {
                entries.push({
                  name: `${group} (${host})`,
                  state: hostVal.toLowerCase(),
                  failures: null,
                  cooldown: null,
                  lastError: null,
                });
              } else if (hostVal && typeof hostVal === 'object') {
                entries.push({
                  name: `${group} (${host})`,
                  state: String(hostVal.state || hostVal.status || 'unknown').toLowerCase(),
                  failures: hostVal.failures ?? hostVal.failure_count ?? null,
                  cooldown: hostVal.cooldown_remaining ?? hostVal.cooldown_seconds ?? null,
                  lastError: hostVal.last_error || null,
                });
              }
            }
          }
        }
      }
    }
    return entries;
  }
  return [];
}

const NOTIFICATION_KIND_META = {
  interview_invite: { label: 'Mời phỏng vấn', tone: 'ok' },
  hr_message: { label: 'Thông báo từ HR', tone: 'warn' },
  status_update: { label: 'Cập nhật trạng thái', tone: 'info' },
};

export function NotificationKindBadge({ kind }) {
  const meta = NOTIFICATION_KIND_META[String(kind || '').toLowerCase()] || NOTIFICATION_KIND_META.hr_message;
  return <span className={`badge badge-${meta.tone}`}>{meta.label}</span>;
}

export function StatusBadge({ value }) {
  const key = (value || '').toLowerCase();
  const meta = STATUS_META[key] || { label: value || 'Không rõ', tone: 'info' };
  const Icon =
    meta.tone === 'ok' ? IconCheck : meta.tone === 'err' ? IconXCircle : meta.tone === 'warn' ? IconAlert : IconClock;
  return (
    <span className={`badge badge-${meta.tone}`}>
      <Icon size={13} />
      {meta.label}
    </span>
  );
}

export function CriteriaEditor({ criteria, onChange, onNormalize, normalizing = false }) {
  function updateItem(idx, patch) {
    const next = criteria.map((item, i) => (i === idx ? { ...item, ...patch } : item));
    onChange(next);
  }

  function removeItem(idx) {
    onChange(criteria.filter((_, i) => i !== idx));
  }

  function addItem() {
    onChange([
      ...criteria,
      {
        ordinal: criteria.length + 1,
        kind: 'skill',
        requirement: '',
        required: true,
      },
    ]);
  }

  return (
    <div className="criteria-editor">
      <div className="row-actions" style={{ justifyContent: 'space-between', marginBottom: 8 }}>
        <span className="field-hint" style={{ fontWeight: 600, color: 'var(--ink-secondary)' }}>
          Tiêu chí đánh giá chuẩn hóa ({criteria.length})
        </span>
        <div className="row-actions">
          {onNormalize && (
            <button type="button" className="btn btn-outline btn-sm" onClick={onNormalize} disabled={normalizing}>
              <IconSparkles size={14} />
              {normalizing ? 'Đang chuẩn hóa…' : 'Chuẩn hóa tiêu chí'}
            </button>
          )}
          <button type="button" className="btn btn-secondary btn-sm" onClick={addItem}>
            <IconPlus size={14} /> Thêm tiêu chí
          </button>
        </div>
      </div>

      {criteria.length > 0 ? (
        <div className="criteria-list">
          {criteria.map((c, idx) => (
            <div className="criteria-row" key={c.id || `crit-${idx}`}>
              <input
                className="input criteria-input"
                aria-label={`Nội dung tiêu chí ${idx + 1}`}
                value={c.requirement}
                onChange={(e) => updateItem(idx, { requirement: e.target.value })}
                placeholder="Nhập yêu cầu cụ thể (VD: 2+ năm Python/FastAPI)..."
              />
              <select
                className="select criteria-kind"
                aria-label={`Phân loại tiêu chí ${idx + 1}`}
                value={c.kind || 'general'}
                onChange={(e) => updateItem(idx, { kind: e.target.value })}
              >
                {CRITERIA_KINDS.map((k) => (
                  <option key={k.value} value={k.value}>
                    {k.label}
                  </option>
                ))}
              </select>
              <button
                type="button"
                className={`btn btn-sm criteria-toggle ${c.required ? 'btn-outline' : 'btn-secondary'}`}
                onClick={() => updateItem(idx, { required: !c.required })}
                aria-pressed={Boolean(c.required)}
                title="Nhấn để chuyển giữa Bắt buộc và Ưu tiên"
              >
                {c.required ? 'Bắt buộc' : 'Ưu tiên'}
              </button>
              <button
                type="button"
                className="btn btn-ghost btn-sm criteria-remove"
                onClick={() => removeItem(idx)}
                aria-label={`Xóa tiêu chí ${idx + 1}`}
                title="Xóa tiêu chí"
              >
                <IconTrash size={14} />
              </button>
            </div>
          ))}
        </div>
      ) : (
        <p className="field-hint" style={{ margin: '2px 0 0' }}>
          Nhấn <strong>Chuẩn hóa tiêu chí</strong> từ mô tả công việc hoặc <strong>Thêm tiêu chí</strong> để chỉnh từng yêu cầu trước khi lưu.
        </p>
      )}
    </div>
  );
}

function FindingBadge({ status }) {
  if (status === 'match') {
    return (
      <span className="badge badge-ok">
        <IconCheck size={13} /> Phù hợp có bằng chứng
      </span>
    );
  }
  if (status === 'unclear') {
    return (
      <span className="badge badge-warn">
        <IconAlert size={13} /> Cần trao đổi thêm
      </span>
    );
  }
  return (
    <span className="badge badge-err">
      <IconXCircle size={13} /> Chưa thấy trong CV
    </span>
  );
}

export function CandidateHistory({ api, id }) {
  const [history, setHistory] = useState([]);
  const [open, setOpen] = useState(false);

  async function toggle() {
    if (!open) {
      setHistory(await api(`/applications/${id}/history`));
    }
    setOpen(!open);
  }

  return (
    <div style={{ marginTop: 10 }}>
      <button type="button" className="btn btn-secondary btn-sm" onClick={toggle}>
        <IconClock size={14} />
        {open ? 'Ẩn tiến trình xét duyệt' : 'Xem tiến trình xét duyệt'}
      </button>
      {open && (
        <div className="timeline">
          {history.length ? (
            history.map((h, i) => (
              <div className="timeline-item" key={i}>
                <div className="row-actions">
                  <StatusBadge value={h.status} />
                  <span className="muted">{new Date(h.time).toLocaleString('vi-VN')}</span>
                </div>
                {h.note && <p style={{ margin: '4px 0 0' }}>{h.note}</p>}
              </div>
            ))
          ) : (
            <p className="muted">Chưa có cập nhật mới.</p>
          )}
        </div>
      )}
    </div>
  );
}

export function ReviewPanel({ api, application, refresh, notify }) {
  const id = application.id;
  const initialStatus = G3_REVIEW_STATUSES.includes(application.status) ? application.status : 'in_review';
  const [reports, setReports] = useState([]);
  const [question, setQuestion] = useState('');
  const [busy, setBusy] = useState(false);
  const [person, setPerson] = useState(null);
  const [history, setHistory] = useState([]);
  const [sentNotifications, setSentNotifications] = useState([]);
  const [status, setStatus] = useState(initialStatus);
  const [note, setNote] = useState('');
  const [notifKind, setNotifKind] = useState('hr_message');
  const [notifTitle, setNotifTitle] = useState('');
  const [notifMessage, setNotifMessage] = useState('');
  const [sendingNotif, setSendingNotif] = useState(false);
  const [degradedInfo, setDegradedInfo] = useState(null);

  async function loadAll() {
    const [repList, histList, notifList] = await Promise.all([
      api(`/applications/${id}/reports`),
      api(`/applications/${id}/history`),
      api(`/applications/${id}/notifications`),
    ]);
    setReports(repList);
    setHistory(histList);
    setSentNotifications(Array.isArray(notifList) ? notifList : []);
  }

  useEffect(() => {
    setPerson(null);
    setDegradedInfo(null);
    setNotifKind('hr_message');
    setNotifTitle('');
    setNotifMessage('');
    setStatus(G3_REVIEW_STATUSES.includes(application.status) ? application.status : 'in_review');
    loadAll().catch((e) => notify(e.message));
  }, [id, application.status]);

  async function runAnalysis(e) {
    e.preventDefault();
    setBusy(true);
    try {
      await api(`/applications/${id}/reports`, {
        method: 'POST',
        body: JSON.stringify(question.trim() ? { question: question.trim() } : {}),
      });
      setQuestion('');
      setDegradedInfo(null);
      await loadAll();
      notify('Đã hoàn tất phân tích độ phù hợp bằng AI.');
    } catch (e) {
      if (e.status === 503 || e.status === 504) {
        setDegradedInfo({
          status: e.status,
          message: e.message || 'Dịch vụ AI hoặc Vector DB tạm thời không phản hồi.',
        });
      }
      notify(e.message);
    } finally {
      setBusy(false);
    }
  }

  async function saveDecision(e) {
    e.preventDefault();
    try {
      await api(`/applications/${id}`, {
        method: 'PATCH',
        body: JSON.stringify({ status, note }),
      });
      setNote('');
      await loadAll();
      if (refresh) await refresh();
      notify('Đã cập nhật trạng thái và gửi thông báo tới ứng viên.');
    } catch (e) {
      notify(e.message);
    }
  }

  function applyNotifTemplate(kind, title, message) {
    setNotifKind(kind);
    setNotifTitle(title);
    setNotifMessage(message);
  }

  async function sendNotification(e) {
    e.preventDefault();
    if (!notifTitle.trim() || !notifMessage.trim() || sendingNotif) return;
    setSendingNotif(true);
    try {
      await api(`/applications/${id}/notify`, {
        method: 'POST',
        body: JSON.stringify({
          kind: notifKind,
          title: notifTitle.trim(),
          message: notifMessage.trim(),
        }),
      });
      setNotifTitle('');
      setNotifMessage('');
      await loadAll();
      notify('Đã gửi thông báo tới ứng viên.');
    } catch (e) {
      notify(e.message);
    } finally {
      setSendingNotif(false);
    }
  }

  async function loadCandidate(reveal = false) {
    try {
      setPerson(await api(`/applications/${id}/candidate${reveal ? '?reveal=true' : ''}`));
      if (reveal) notify('Đã mở thông tin liên hệ và ghi nhật ký bảo mật.');
    } catch (e) {
      notify(e.message);
    }
  }

  async function downloadCV() {
    try {
      const blob = await api(`/applications/${id}/file`, { binary: true });
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = application.cv || (blob.type.includes('pdf') ? 'CV.pdf' : 'CV.docx');
      a.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (e) {
      notify(e.message);
    }
  }

  return (
    <div className="li-card li-card-pad">
      <div className="row-actions" style={{ justifyContent: 'space-between', alignItems: 'flex-start', marginBottom: 12 }}>
        <div>
          <h3 style={{ margin: 0, fontSize: 18, color: 'var(--ink-primary)' }}>{application.job}</h3>
          <p className="muted" style={{ margin: '4px 0 0' }}>
            Hồ sơ <span className="mono">#{application.id}</span> · Tệp CV: <strong>{application.cv}</strong>
            {application.jd_revision_id != null && (
              <>
                {' '}· <span className="mono">JD v{application.jd_revision_id}</span>
              </>
            )}
            {application.access_epoch != null && (
              <>
                {' '}· <span className="mono">Epoch #{application.access_epoch}</span>
              </>
            )}
          </p>
        </div>
        <StatusBadge value={application.status} />
      </div>

      <div className="row-actions" style={{ marginBottom: 14 }}>
        <button type="button" className="btn btn-outline btn-sm" onClick={() => loadCandidate(false)}>
          <IconEyeOff size={15} /> Xem ứng viên (ẩn liên hệ)
        </button>
        {person?.masked && (
          <button type="button" className="btn btn-secondary btn-sm" onClick={() => loadCandidate(true)}>
            <IconEye size={15} /> Hiện email & SĐT đầy đủ
          </button>
        )}
        <button type="button" className="btn btn-secondary btn-sm" onClick={downloadCV}>
          <IconDownload size={15} /> Tải CV gốc
        </button>
      </div>

      {person && (
        <div
          style={{
            padding: '12px 14px',
            borderRadius: 8,
            background: 'var(--bg-subtle)',
            border: '1px solid var(--border-card)',
            marginBottom: 14,
          }}
        >
          <div className="row-actions" style={{ justifyContent: 'space-between' }}>
            <strong>{person.name}</strong>
            {person.masked ? (
              <span className="badge badge-info">
                <IconLock size={12} /> Thông tin liên hệ đang che
              </span>
            ) : (
              <span className="badge badge-warn">
                <IconShield size={12} /> Đã ghi nhật ký xem PII
              </span>
            )}
          </div>
          <p className="muted" style={{ margin: '6px 0 0' }}>
            Email: <span className="mono">{person.email}</span>
            {person.phone && (
              <>
                {' '}· SĐT: <span className="mono">{person.phone}</span>
              </>
            )}
          </p>
          {person.profile_summary && <p style={{ margin: '6px 0 0', fontSize: 13.5 }}>{person.profile_summary}</p>}
        </div>
      )}

      <div className="divider" />

      <div style={{ marginBottom: 10 }}>
        <h3 style={{ margin: 0, fontSize: 16, display: 'inline-flex', alignItems: 'center', gap: 7 }}>
          <IconSparkles size={17} /> Phân tích CV bằng AI & Hỏi đáp có trích dẫn
        </h3>
        <p className="muted" style={{ margin: '4px 0 0' }}>
          Hệ thống đối chiếu CV với từng yêu cầu công việc và trích dẫn nguyên văn câu chữ trong CV.
        </p>
      </div>

      {degradedInfo && (
        <div className="alert-banner alert-banner-warn" role="alert" style={{ marginBottom: 12 }}>
          <div className="alert-banner-icon">
            <IconAlert size={18} />
          </div>
          <div className="alert-banner-body">
            <strong>
              Chế độ suy giảm AI tạm thời (HTTP {degradedInfo.status})
            </strong>
            <p style={{ margin: '4px 0 0' }}>
              Dịch vụ AI / Vector DB hiện tạm gián đoạn ({degradedInfo.message}). Các nghiệp vụ tuyển dụng cốt lõi — quản lý JD, xem/tải CV gốc, xem hồ sơ ứng viên và lưu quyết định xét duyệt thủ công — vẫn hoạt động đầy đủ.
            </p>
          </div>
          <button
            type="button"
            className="btn btn-secondary btn-sm"
            onClick={() => setDegradedInfo(null)}
            aria-label="Đóng cảnh báo chế độ suy giảm"
          >
            Đóng
          </button>
        </div>
      )}

      <form onSubmit={runAnalysis} className="row-actions" style={{ marginBottom: 12 }}>
        <input
          className="input"
          style={{ flex: 1 }}
          aria-label="Hỏi AI về CV ứng viên"
          value={question}
          onChange={(e) => setQuestion(e.target.value)}
          placeholder="Đặt câu hỏi riêng về CV hoặc để trống để chấm toàn bộ tiêu chí JD..."
        />
        <button type="submit" className="btn btn-primary" disabled={busy}>
          <IconSparkles size={15} />
          {busy ? 'AI đang phân tích…' : 'Phân tích độ phù hợp'}
        </button>
      </form>

      {reports.length === 0 ? (
        <div className="empty-state" style={{ padding: 20 }}>
          Chưa có báo cáo AI cho hồ sơ này. Nhấn <strong>Phân tích độ phù hợp</strong> để kiểm tra nhanh mức độ đáp ứng yêu cầu.
        </div>
      ) : (
        reports.map((r) => {
          const res = r.result || {};
          const findings = res.findings || [];
          const matchedCount = findings.filter((f) => f.status === 'match').length;
          const jdRev = res.jd_revision ?? application.jd_revision_id;
          const cvVer = res.cv_version_id ?? application.cv_version_id ?? res.cv_id;
          const epoch = res.access_epoch ?? application.access_epoch;
          return (
            <article className="report-card" key={r.id}>
              <div className="report-header">
                <div style={{ flex: 1, minWidth: 0 }}>
                  <strong>{r.question}</strong>
                  <div className="provenance-bar" aria-label="Thông tin truy xuất nguồn báo cáo">
                    {jdRev != null && (
                      <span className="badge mono" title={`Phiên bản JD nguồn: ${jdRev}`}>
                        JD v{jdRev}
                      </span>
                    )}
                    {cvVer != null && (
                      <span className="badge mono" title={`Phiên bản CV nguồn: ${cvVer}`}>
                        CV v{shortId(cvVer, 14)}
                      </span>
                    )}
                    {epoch != null && (
                      <span className="badge badge-info mono" title={`Kỷ nguyên quyền truy cập: ${epoch}`}>
                        Epoch #{epoch}
                      </span>
                    )}
                    {res.model_version && (
                      <span className="badge mono" title={`Mô hình LLM: ${res.model_version}`}>
                        Model: {res.model_version}
                      </span>
                    )}
                    {res.prompt_version && (
                      <span className="badge mono" title={`Phiên bản prompt: ${res.prompt_version}`}>
                        Prompt: {res.prompt_version}
                      </span>
                    )}
                    {res.embedding_version && (
                      <span className="badge mono" title={`Mô hình nhúng: ${res.embedding_version}`}>
                        Embed: {res.embedding_version}
                      </span>
                    )}
                    {res.cached && <span className="badge badge-ok">Tải nhanh từ Cache</span>}
                    {res.injection_flagged && (
                      <span className="badge badge-err">
                        <IconShield size={12} /> Đã chặn câu lệnh tiêm prompt
                      </span>
                    )}
                  </div>
                </div>
                <button
                  type="button"
                  className="btn btn-ghost btn-sm"
                  onClick={async () => {
                    try {
                      await api(`/reports/${r.id}`, { method: 'DELETE' });
                      await loadAll();
                      notify('Đã xóa báo cáo.');
                    } catch (e) {
                      notify(e.message);
                    }
                  }}
                >
                  <IconTrash size={14} /> Xóa
                </button>
              </div>

              {findings.length > 0 && (
                <div className="score-banner">
                  <strong style={{ color: 'var(--accent)' }}>
                    Tổng quan: {matchedCount} / {findings.length} tiêu chí có bằng chứng phù hợp trực tiếp
                  </strong>
                  <span className="muted">Chỉ dùng để tham khảo · HR là người quyết định</span>
                </div>
              )}

              {res.message && <p className="muted">{res.message}</p>}

              {findings.map((f, idx) => (
                <div className="finding-item" key={idx}>
                  <div className="finding-top">
                    <strong>{f.criterion}</strong>
                    <FindingBadge status={f.status} />
                  </div>
                  {f.quote && (
                    <blockquote className="quote-box">
                      “{f.quote}”
                      <div className="quote-meta">
                        <span className="mono">Vị trí trong CV: {f.location || 'CV'}</span>
                        {f.source && (
                          <span className="chunk-pill mono" title={`Chunk ID: ${f.source}`}>
                            chunk_id: {shortId(f.source)}
                          </span>
                        )}
                      </div>
                    </blockquote>
                  )}
                  {f.explanation && <p className="muted" style={{ margin: '6px 0 0' }}>{f.explanation}</p>}
                </div>
              ))}
            </article>
          );
        })
      )}

      <div className="divider" />

      <h3 style={{ margin: '0 0 12px', fontSize: 16 }}>Cập nhật kết quả xét duyệt</h3>
      <form onSubmit={saveDecision} className="form-grid">
        <div className="field">
          <label htmlFor={`status-${id}`}>Trạng thái</label>
          <select id={`status-${id}`} className="select" value={status} onChange={(e) => setStatus(e.target.value)}>
            <option value="submitted">Đã nộp</option>
            <option value="in_review">Đang đánh giá</option>
            <option value="shortlisted">Vào vòng sau</option>
            <option value="hired">Đã tuyển</option>
            <option value="rejected">Từ chối</option>
          </select>
        </div>
        <div className="field">
          <label htmlFor={`note-${id}`}>Ghi chú của nhà tuyển dụng</label>
          <input
            id={`note-${id}`}
            className="input"
            value={note}
            onChange={(e) => setNote(e.target.value)}
            placeholder="Ví dụ: Phù hợp kỹ năng Python, hẹn phỏng vấn thứ 5"
          />
        </div>
        <div style={{ gridColumn: '1 / -1' }} className="row-actions">
          <button type="submit" className="btn btn-primary btn-sm">
            Lưu quyết định
          </button>
          <span className="field-hint">Hệ thống tự động gửi thông báo trạng thái & ghi chú này đến ứng viên.</span>
        </div>
      </form>

      {!application.revoked && application.status !== 'withdrawn' && (
        <>
          <div className="divider" />
          <div className="row-actions" style={{ justifyContent: 'space-between', marginBottom: 8 }}>
            <h3 style={{ margin: 0, fontSize: 16, display: 'inline-flex', alignItems: 'center', gap: 7 }}>
              <IconBell size={17} /> Gửi thông báo trực tiếp cho ứng viên
            </h3>
          </div>
          <div className="quick-templates">
            <button
              type="button"
              className="btn btn-outline btn-sm"
              onClick={() =>
                applyNotifTemplate(
                  'interview_invite',
                  `Mời phỏng vấn vị trí ${application.job}`,
                  'Chào bạn, bộ phận Tuyển dụng trân trọng mời bạn tham gia buổi phỏng vấn trao đổi chuyên môn. Vui lòng phản hồi khung giờ thuận tiện trong tuần này.'
                )
              }
            >
              Mẫu: Mời phỏng vấn
            </button>
            <button
              type="button"
              className="btn btn-secondary btn-sm"
              onClick={() =>
                applyNotifTemplate(
                  'hr_message',
                  `Trao đổi bổ sung hồ sơ ${application.job}`,
                  'Chào bạn, nhà tuyển dụng đã xem CV và muốn trao đổi thêm về kinh nghiệm dự án thực tế của bạn.'
                )
              }
            >
              Mẫu: Yêu cầu bổ sung thông tin
            </button>
            <button
              type="button"
              className="btn btn-secondary btn-sm"
              onClick={() =>
                applyNotifTemplate(
                  'status_update',
                  `Thông báo kết quả vòng xét duyệt ${application.job}`,
                  'Cảm ơn bạn đã quan tâm vị trí tuyển dụng. Bộ phận Nhân sự xin cập nhật kết quả đánh giá hồ sơ của bạn.'
                )
              }
            >
              Mẫu: Thông báo kết quả
            </button>
          </div>
          <form onSubmit={sendNotification} className="form-stack">
            <div className="form-grid">
              <div className="field">
                <label htmlFor={`notif-kind-${id}`}>Loại thông báo</label>
                <select
                  id={`notif-kind-${id}`}
                  className="select"
                  value={notifKind}
                  onChange={(e) => setNotifKind(e.target.value)}
                >
                  <option value="hr_message">Tin nhắn từ HR</option>
                  <option value="interview_invite">Thư mời phỏng vấn</option>
                  <option value="status_update">Cập nhật kết quả xét duyệt</option>
                </select>
              </div>
              <div className="field">
                <label htmlFor={`notif-title-${id}`}>Tiêu đề thông báo</label>
                <input
                  id={`notif-title-${id}`}
                  className="input"
                  value={notifTitle}
                  onChange={(e) => setNotifTitle(e.target.value)}
                  placeholder="Ví dụ: Mời phỏng vấn vòng 1 - Thứ 5 lúc 14:00"
                  required
                />
              </div>
            </div>
            <div className="field">
              <label htmlFor={`notif-msg-${id}`}>Nội dung gửi ứng viên</label>
              <textarea
                id={`notif-msg-${id}`}
                className="textarea"
                style={{ minHeight: 80 }}
                value={notifMessage}
                onChange={(e) => setNotifMessage(e.target.value)}
                placeholder="Nhập lịch hẹn phỏng vấn, yêu cầu bổ sung hoặc phản hồi cụ thể cho ứng viên..."
                required
              />
            </div>
            <div>
              <button type="submit" className="btn btn-primary btn-sm" disabled={sendingNotif}>
                <IconSend size={14} />
                {sendingNotif ? 'Đang gửi…' : 'Gửi thông báo'}
              </button>
            </div>
          </form>
        </>
      )}

      {sentNotifications.length > 0 && (
        <div style={{ marginTop: 16 }}>
          <strong style={{ fontSize: 13.5 }}>Thông báo đã gửi cho ứng viên ({sentNotifications.length})</strong>
          <div className="sent-notif-list">
            {sentNotifications.map((n) => (
              <div className="sent-notif-item" key={n.id}>
                <div className="row-actions" style={{ justifyContent: 'space-between' }}>
                  <div className="row-actions" style={{ gap: 6 }}>
                    <NotificationKindBadge kind={n.kind} />
                    <strong>{n.title}</strong>
                  </div>
                  <div className="row-actions" style={{ gap: 8 }}>
                    <span className={`badge ${n.is_read ? 'badge-ok' : ''}`}>
                      {n.is_read ? 'Ứng viên đã xem' : 'Chưa xem'}
                    </span>
                    <span className="muted">{new Date(n.created_at).toLocaleString('vi-VN')}</span>
                  </div>
                </div>
                {n.message && <p style={{ margin: '6px 0 0', fontSize: 13.5 }}>{n.message}</p>}
              </div>
            ))}
          </div>
        </div>
      )}

      {history.length > 0 && (
        <div style={{ marginTop: 16 }}>
          <strong style={{ fontSize: 13.5 }}>Lịch sử cập nhật</strong>
          <div className="timeline">
            {history.map((h, i) => (
              <div className="timeline-item" key={i}>
                <div className="row-actions">
                  <StatusBadge value={h.status} />
                  <span className="muted">{new Date(h.time).toLocaleString('vi-VN')}</span>
                </div>
                {h.note && <p style={{ margin: '4px 0 0' }}>{h.note}</p>}
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}

export function ManageJob({ job, api, refresh, notify }) {
  const [editing, setEditing] = useState(false);
  const [versions, setVersions] = useState([]);
  const [showVersions, setShowVersions] = useState(false);
  const [editTitle, setEditTitle] = useState(job.title || '');
  const [editDesc, setEditDesc] = useState(job.description || '');
  const [editStatus, setEditStatus] = useState(job.status || 'open');
  const [editCriteria, setEditCriteria] = useState([]);
  const [normalizing, setNormalizing] = useState(false);

  const isClosed = (job.status || '').toLowerCase() === 'closed' || job.active === false;

  function openEditor() {
    if (!editing) {
      setEditTitle(job.title || '');
      setEditDesc(job.description || '');
      setEditStatus(job.status || 'open');
      setEditCriteria(
        (job.criteria || []).map((c, idx) => ({
          id: c.id,
          ordinal: c.ordinal ?? idx + 1,
          kind: c.kind || 'general',
          requirement: c.requirement || '',
          required: Boolean(c.required),
        }))
      );
    }
    setEditing(!editing);
  }

  async function normalizeEditCriteria() {
    if (!editDesc.trim()) return;
    setNormalizing(true);
    try {
      const res = await api('/jobs/normalize-criteria', {
        method: 'POST',
        body: JSON.stringify({ description: editDesc }),
      });
      setEditCriteria(res.criteria || []);
      notify(`Đã chuẩn hóa ${res.criteria?.length || 0} tiêu chí.`);
    } catch (e) {
      notify(e.message);
    } finally {
      setNormalizing(false);
    }
  }

  return (
    <div style={{ width: '100%' }}>
      <div className="row-actions">
        <button
          type="button"
          className="btn btn-outline btn-sm"
          onClick={openEditor}
        >
          {editing ? 'Đóng chỉnh sửa' : 'Chỉnh sửa JD'}
        </button>
        <button
          type="button"
          className="btn btn-secondary btn-sm"
          onClick={async () => {
            try {
              if (!showVersions) setVersions(await api(`/jobs/${job.id}/versions`));
              setShowVersions(!showVersions);
            } catch (e) {
              notify(e.message);
            }
          }}
        >
          <IconLayers size={14} /> {showVersions ? 'Ẩn lịch sử' : 'Phiên bản cũ'}
        </button>
        {isClosed ? (
          <button
            type="button"
            className="btn btn-primary btn-sm"
            onClick={async () => {
              try {
                await api(`/jobs/${job.id}/reopen`, { method: 'POST' });
                await refresh();
                notify('Đã mở lại tin tuyển dụng.');
              } catch (e) {
                notify(e.message);
              }
            }}
          >
            <IconRefresh size={14} /> Mở lại tin
          </button>
        ) : (
          <button
            type="button"
            className="btn btn-danger btn-sm"
            onClick={async () => {
              try {
                await api(`/jobs/${job.id}`, { method: 'DELETE' });
                setEditing(false);
                await refresh();
                notify('Đã đóng tin tuyển dụng.');
              } catch (e) {
                notify(e.message);
              }
            }}
          >
            Đóng tin
          </button>
        )}
      </div>

      {editing && (
        <form
          className="form-stack"
          style={{ marginTop: 12 }}
          onSubmit={async (e) => {
            e.preventDefault();
            const cleaned = sanitizeCriteria(editCriteria);
            try {
              await api(`/jobs/${job.id}`, {
                method: 'PUT',
                body: JSON.stringify({
                  title: editTitle,
                  description: editDesc,
                  status: editStatus,
                  criteria: cleaned.length ? cleaned : undefined,
                }),
              });
              setEditing(false);
              await refresh();
              notify('Đã lưu phiên bản JD mới.');
            } catch (err) {
              notify(err.message);
            }
          }}
        >
          <div className="form-grid">
            <div className="field">
              <label htmlFor={`edit-title-${job.id}`}>Tiêu đề vị trí</label>
              <input
                id={`edit-title-${job.id}`}
                className="input"
                value={editTitle}
                onChange={(e) => setEditTitle(e.target.value)}
                required
              />
            </div>
            <div className="field">
              <label htmlFor={`edit-status-${job.id}`}>Trạng thái tin tuyển dụng</label>
              <select
                id={`edit-status-${job.id}`}
                className="select"
                value={editStatus}
                onChange={(e) => setEditStatus(e.target.value)}
              >
                {JOB_STATUS_OPTIONS.map((opt) => (
                  <option key={opt.value} value={opt.value}>
                    {opt.label}
                  </option>
                ))}
              </select>
            </div>
          </div>

          <div className="field">
            <label htmlFor={`edit-desc-${job.id}`}>Yêu cầu công việc (mỗi yêu cầu 1 dòng)</label>
            <textarea
              id={`edit-desc-${job.id}`}
              className="textarea"
              value={editDesc}
              onChange={(e) => setEditDesc(e.target.value)}
              required
            />
          </div>

          <CriteriaEditor
            criteria={editCriteria}
            onChange={setEditCriteria}
            onNormalize={normalizeEditCriteria}
            normalizing={normalizing}
          />

          <div>
            <button type="submit" className="btn btn-primary btn-sm">
              Lưu phiên bản mới
            </button>
          </div>
        </form>
      )}

      {showVersions && versions.length > 0 && (
        <div className="timeline" style={{ marginTop: 12 }}>
          {versions.map((v) => {
            const verNo = v.version_no ?? v.version;
            return (
              <div className="timeline-item" key={v.id || verNo}>
                <strong>
                  <span className="mono">v{verNo}</span> {v.title}
                </strong>
                <p className="muted" style={{ margin: '4px 0 0', whiteSpace: 'pre-wrap' }}>
                  {v.description}
                </p>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}

function BreakerBadge({ state }) {
  const s = (state || 'unknown').toLowerCase();
  if (s === 'closed') {
    return (
      <span className="badge badge-ok mono">
        <IconCheck size={12} /> closed
      </span>
    );
  }
  if (s === 'half_open' || s === 'half-open') {
    return (
      <span className="badge badge-warn mono">
        <IconAlert size={12} /> half_open
      </span>
    );
  }
  if (s === 'open') {
    return (
      <span className="badge badge-err mono">
        <IconXCircle size={12} /> open
      </span>
    );
  }
  return <span className="badge mono">{s}</span>;
}

export function AdminConsole({ api, tab, notify }) {
  const [data, setData] = useState(null);
  const [services, setServices] = useState(null);
  const [auditFilter, setAuditFilter] = useState('all');
  const [selectedModel, setSelectedModel] = useState('');
  const [applyingModel, setApplyingModel] = useState(false);
  const [newOrgName, setNewOrgName] = useState('');
  const [creatingOrg, setCreatingOrg] = useState(false);

  async function load() {
    try {
      const [adminData, svcData] = await Promise.all([api('/admin'), api('/admin/services')]);
      setData(adminData);
      setServices(svcData);
      const active = svcData?.rag?.llm_model || '';
      const choices = Array.isArray(svcData?.rag?.available_models) ? svcData.rag.available_models : [];
      setSelectedModel(active || choices[0] || '');
    } catch (e) {
      notify(e.message);
    }
  }

  useEffect(() => {
    load();
  }, []);

  async function act(path, method, msg) {
    try {
      await api(path, { method });
      await load();
      if (msg) notify(msg);
    } catch (e) {
      notify(e.message);
    }
  }

  async function handleApplyModel() {
    const model = selectedModel.trim();
    if (!model || applyingModel) return;
    setApplyingModel(true);
    try {
      const res = await api('/admin/ai-model', {
        method: 'PUT',
        body: JSON.stringify({ model }),
      });
      await load();
      notify(`Đã áp dụng model AI: ${res.model || model}.`);
    } catch (e) {
      notify(e.message || 'Không thể cập nhật model AI.');
    } finally {
      setApplyingModel(false);
    }
  }

  async function handleCreateOrg(e) {
    e.preventDefault();
    const name = newOrgName.trim();
    if (!name || creatingOrg) return;
    setCreatingOrg(true);
    try {
      const res = await api('/admin/organizations', {
        method: 'POST',
        body: JSON.stringify({ name }),
      });
      setNewOrgName('');
      await load();
      notify(`Đã tạo tổ chức "${res.name || name}".`);
    } catch (e) {
      notify(e.message || 'Không thể tạo tổ chức mới.');
    } finally {
      setCreatingOrg(false);
    }
  }

  const refreshBtn = (
    <button type="button" className="btn btn-secondary btn-sm" onClick={load}>
      <IconRefresh size={14} /> Làm mới
    </button>
  );

  if (tab === 'health') {
    const breakers = normalizeBreakers(services?.rag?.circuit_breakers);
    const openBreakers = breakers.filter((b) => b.state === 'open' || b.state === 'half_open' || b.state === 'half-open');
    const ragDown = services && services.rag?.status !== 'available';
    const vectorsDown = services && services.rag?.vectors !== 'available';
    const queueStatus = services?.queue?.status;
    const queueDegraded = Boolean(
      queueStatus && !['available', 'ok', 'healthy', 'online'].includes(String(queueStatus).toLowerCase())
    );
    const hasDegradation = Boolean(services && (ragDown || vectorsDown || openBreakers.length > 0 || queueDegraded));

    const degradedReasons = [];
    if (ragDown) degradedReasons.push(`AI/RAG (${services.rag?.status || 'unavailable'})`);
    if (vectorsDown) degradedReasons.push(`Vector DB (${services.rag?.vectors || 'unavailable'})`);
    if (openBreakers.length > 0) {
      degradedReasons.push(`Circuit Breaker: ${openBreakers.map((b) => `${b.name}=${b.state}`).join(', ')}`);
    }
    if (queueDegraded) degradedReasons.push(`Hàng đợi (${queueStatus})`);

    const activeModel = services?.rag?.llm_model || '';
    const rawModels = Array.isArray(services?.rag?.available_models) ? services.rag.available_models : [];
    const modelOptions = Array.from(new Set([...(activeModel ? [activeModel] : []), ...rawModels])).filter(Boolean);

    return (
      <>
        <div className="page-header">
          <div>
            <h2>Giám sát hệ thống</h2>
            <p>Trạng thái API, PostgreSQL, AI RAG, Qdrant, Redis, Circuit Breaker, Outbox và Worker xử lý CV.</p>
          </div>
          {refreshBtn}
        </div>

        {hasDegradation && (
          <div className="alert-banner alert-banner-err" role="alert" style={{ marginBottom: 18 }}>
            <div className="alert-banner-icon">
              <IconAlert size={19} />
            </div>
            <div className="alert-banner-body">
              <strong>Cảnh báo suy giảm dịch vụ (Degraded Mode — A-01/A-03)</strong>
              <p style={{ margin: '4px 0 0' }}>
                Thành phần gặp sự cố: <strong>{degradedReasons.join(' · ')}</strong>. Các API nghiệp vụ cốt lõi trên PostgreSQL (quản lý JD, tải CV, xét duyệt thủ công) vẫn duy trì độc lập.
              </p>
            </div>
          </div>
        )}

        {services && (
          <>
            <div className="kpi-grid">
              <div className="kpi-card">
                <div className="kpi-label">CV đã lập chỉ mục</div>
                <div className="kpi-value">{services.done ?? 0}</div>
              </div>
              <div className="kpi-card">
                <div className="kpi-label">Đang xử lý</div>
                <div className="kpi-value" style={{ color: (services.running ?? 0) > 0 ? 'var(--accent)' : 'inherit' }}>
                  {services.running ?? 0}
                </div>
              </div>
              <div className="kpi-card">
                <div className="kpi-label">Đang chờ xử lý</div>
                <div className="kpi-value">{services.queued ?? 0}</div>
              </div>
              <div className="kpi-card">
                <div className="kpi-label">Tác vụ lỗi</div>
                <div className="kpi-value" style={{ color: (services.failed ?? 0) > 0 ? 'var(--err-ink)' : 'inherit' }}>
                  {services.failed ?? 0}
                </div>
              </div>
              <div className="kpi-card">
                <div className="kpi-label">Worker hoạt động</div>
                <div className="kpi-value">{(services.workers || []).filter((w) => w.status === 'online').length}</div>
              </div>
            </div>

            <div className="form-grid">
              <div className="li-card li-card-pad">
                <h3 style={{ margin: '0 0 12px', display: 'flex', alignItems: 'center', gap: 8 }}>
                  <IconActivity size={17} /> Dịch vụ cốt lõi
                </h3>
                <div className="form-stack">
                  <div className="row-actions" style={{ justifyContent: 'space-between' }}>
                    <span>Backend REST API</span>
                    <span className="badge badge-ok">{services.api}</span>
                  </div>
                  <div className="row-actions" style={{ justifyContent: 'space-between' }}>
                    <span>PostgreSQL (Primary + Replicas)</span>
                    <span className="badge badge-ok">{services.database}</span>
                  </div>
                  <div className="row-actions" style={{ justifyContent: 'space-between' }}>
                    <span>Dịch vụ AI / RAG cô lập</span>
                    <span className={`badge ${services.rag?.status === 'available' ? 'badge-ok' : 'badge-err'}`}>
                      {services.rag?.status || 'unavailable'}
                    </span>
                  </div>
                  <div className="row-actions" style={{ justifyContent: 'space-between' }}>
                    <span>Vector DB ({services.rag?.vector_provider || 'qdrant'})</span>
                    <span className={`badge ${services.rag?.vectors === 'available' ? 'badge-ok' : 'badge-err'}`}>
                      {services.rag?.vectors || 'unknown'}
                    </span>
                  </div>
                  <div className="row-actions" style={{ justifyContent: 'space-between' }}>
                    <span>Redis Cache</span>
                    <span className={`badge ${services.rag?.cache === 'available' ? 'badge-ok' : 'badge-warn'}`}>
                      {services.rag?.cache || 'unknown'}
                    </span>
                  </div>
                  <div className="row-actions" style={{ justifyContent: 'space-between' }}>
                    <span>Mô hình AI ({services.rag?.llm_provider || 'openai'})</span>
                    <span className={`badge ${services.rag?.llm_configured ? 'badge-ok' : 'badge-warn'}`}>
                      {services.rag?.llm_configured ? 'Đã kết nối API' : 'Chưa cấu hình key'}
                    </span>
                  </div>
                  <div className="row-actions" style={{ justifyContent: 'space-between' }}>
                    <span>Model đang hoạt động</span>
                    <span className="badge badge-info mono">{services.rag?.llm_model || '—'}</span>
                  </div>
                  <div className="row-actions" style={{ justifyContent: 'space-between' }}>
                    <span>Phiên bản model</span>
                    <span className="badge mono">{services.rag?.model_version || '—'}</span>
                  </div>
                  <div className="row-actions" style={{ justifyContent: 'space-between' }}>
                    <span>Vision Model (OCR)</span>
                    <span className="badge mono">{services.rag?.vision_model || '—'}</span>
                  </div>
                  {modelOptions.length > 0 && (
                    <>
                      <div className="divider" style={{ margin: '4px 0' }} />
                      <div className="field">
                        <label htmlFor="admin-ai-model-select">Chuyển đổi Model AI</label>
                        <div className="model-control-row">
                          <select
                            id="admin-ai-model-select"
                            className="select"
                            value={selectedModel}
                            onChange={(e) => setSelectedModel(e.target.value)}
                            disabled={applyingModel}
                          >
                            {modelOptions.map((m) => (
                              <option key={m} value={m}>
                                {m}
                              </option>
                            ))}
                          </select>
                          <button
                            type="button"
                            className="btn btn-primary btn-sm"
                            disabled={applyingModel || !selectedModel}
                            onClick={handleApplyModel}
                          >
                            <IconSparkles size={14} />
                            {applyingModel ? 'Đang áp dụng…' : 'Áp dụng model'}
                          </button>
                        </div>
                      </div>
                    </>
                  )}
                </div>
              </div>

              <div className="li-card li-card-pad">
                <h3 style={{ margin: '0 0 12px', display: 'flex', alignItems: 'center', gap: 8 }}>
                  <IconFileText size={17} /> Nhịp tim Worker
                </h3>
                {(services.workers || []).length ? (
                  <div className="form-stack">
                    {services.workers.map((w) => (
                      <div className="row-actions" key={w.worker_id} style={{ justifyContent: 'space-between' }}>
                        <div>
                          <div className="mono">{w.worker_id}</div>
                          {w.last_seen && (
                            <div className="muted" style={{ fontSize: 12 }}>
                              Nhịp gần nhất: {new Date(w.last_seen).toLocaleString('vi-VN')}
                            </div>
                          )}
                        </div>
                        <span className={`badge ${w.status === 'online' ? 'badge-ok' : 'badge-err'}`}>{w.status}</span>
                      </div>
                    ))}
                  </div>
                ) : (
                  <p className="muted">Đang chờ tín hiệu từ worker.</p>
                )}
              </div>

              <div className="li-card li-card-pad">
                <h3 style={{ margin: '0 0 12px', display: 'flex', alignItems: 'center', gap: 8 }}>
                  <IconZap size={17} /> Circuit Breakers (AI & Vector DB)
                </h3>
                {breakers.length > 0 ? (
                  <div className="form-stack">
                    {breakers.map((b) => (
                      <div className="row-actions" key={b.name} style={{ justifyContent: 'space-between' }}>
                        <div>
                          <strong style={{ fontSize: 13.5 }}>{b.name}</strong>
                          {(b.failures != null || b.cooldown != null) && (
                            <div className="muted mono" style={{ fontSize: 11.5 }}>
                              {b.failures != null ? `failures=${b.failures}` : ''}
                              {b.failures != null && b.cooldown != null ? ' · ' : ''}
                              {b.cooldown != null ? `cooldown=${b.cooldown}s` : ''}
                            </div>
                          )}
                        </div>
                        <BreakerBadge state={b.state} />
                      </div>
                    ))}
                  </div>
                ) : (
                  <div className="form-stack">
                    <div className="row-actions" style={{ justifyContent: 'space-between' }}>
                      <span>LLM Provider</span>
                      <BreakerBadge state={services.rag?.status === 'available' ? 'closed' : 'open'} />
                    </div>
                    <div className="row-actions" style={{ justifyContent: 'space-between' }}>
                      <span>Vector DB</span>
                      <BreakerBadge state={services.rag?.vectors === 'available' ? 'closed' : 'open'} />
                    </div>
                    <p className="field-hint" style={{ margin: 0 }}>
                      Hiển thị trạng thái suy diễn khi dịch vụ RAG chưa trả chi tiết circuit_breakers.
                    </p>
                  </div>
                )}
              </div>

              <div className="li-card li-card-pad">
                <h3 style={{ margin: '0 0 12px', display: 'flex', alignItems: 'center', gap: 8 }}>
                  <IconServer size={17} /> Hàng đợi bền vững & Outbox
                </h3>
                <div className="form-stack">
                  <div className="row-actions" style={{ justifyContent: 'space-between' }}>
                    <span>Queue Provider</span>
                    <span className="badge mono">{services.queue?.provider || 'rabbitmq / outbox'}</span>
                  </div>
                  <div className="row-actions" style={{ justifyContent: 'space-between' }}>
                    <span>Trạng thái hàng đợi</span>
                    <span className={`badge ${queueDegraded ? 'badge-err' : 'badge-ok'}`}>
                      {services.queue?.status || 'available'}
                    </span>
                  </div>
                  <div className="row-actions" style={{ justifyContent: 'space-between' }}>
                    <span>Outbox chờ đẩy (pending)</span>
                    <span className={`badge mono ${(services.queue?.outbox_pending ?? 0) > 0 ? 'badge-warn' : 'badge-ok'}`}>
                      {services.queue?.outbox_pending ?? 0}
                    </span>
                  </div>
                  <div className="row-actions" style={{ justifyContent: 'space-between' }}>
                    <span>Dead-Letter Queue (DLQ)</span>
                    <span className={`badge mono ${(services.queue?.dlq_depth ?? 0) > 0 ? 'badge-err' : 'badge-ok'}`}>
                      {services.queue?.dlq_depth ?? 0}
                    </span>
                  </div>
                  <div className="divider" style={{ margin: '4px 0' }} />
                  <div className="row-actions" style={{ justifyContent: 'space-between' }}>
                    <span className="muted">Tóm tắt tác vụ</span>
                    <div className="row-actions" style={{ gap: 6 }}>
                      <span className="badge badge-warn mono">queued: {services.queued ?? 0}</span>
                      <span className="badge badge-info mono">running: {services.running ?? 0}</span>
                      <span className="badge badge-ok mono">done: {services.done ?? 0}</span>
                      <span className={`badge mono ${(services.failed ?? 0) > 0 ? 'badge-err' : ''}`}>
                        failed: {services.failed ?? 0}
                      </span>
                    </div>
                  </div>
                </div>
              </div>
            </div>
          </>
        )}
      </>
    );
  }

  if (tab === 'tasks') {
    return (
      <>
        <div className="page-header">
          <div>
            <h2>Hàng đợi xử lý tài liệu</h2>
            <p>Quản lý các tác vụ lập chỉ mục CV và dọn dữ liệu sau khi thu hồi.</p>
          </div>
          {refreshBtn}
        </div>
        <div className="li-card table-wrap">
          <table className="data-table">
            <thead>
              <tr>
                <th>Mã</th>
                <th>CV ID</th>
                <th>Loại</th>
                <th>Trạng thái</th>
                <th>Lần thử</th>
                <th>Mã lỗi</th>
                <th>Thao tác</th>
              </tr>
            </thead>
            <tbody>
              {(data?.tasks || []).map((t) => {
                const taskStatus = t.status || t.state;
                const taskError = t.last_error_code || t.error || '—';
                return (
                  <tr key={t.id}>
                    <td className="mono">#{t.id}</td>
                    <td className="mono">CV-{t.cv_id ?? t.cv_version_id ?? '—'}</td>
                    <td>{t.kind}</td>
                    <td>
                      <StatusBadge value={taskStatus} />
                    </td>
                    <td>{t.attempts}</td>
                    <td className="mono">{taskError}</td>
                    <td>
                      {taskStatus === 'failed' ? (
                        <button
                          type="button"
                          className="btn btn-primary btn-sm"
                          onClick={() => act(`/admin/tasks/${t.id}/retry`, 'POST', `Đã thử lại tác vụ #${t.id}.`)}
                        >
                          Thử lại
                        </button>
                      ) : (
                        <span className="muted">—</span>
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </>
    );
  }

  if (tab === 'users') {
    return (
      <>
        <div className="page-header">
          <div>
            <h2>Quản lý tài khoản & Tổ chức</h2>
            <p>Email người dùng được che mặc định để bảo vệ quyền riêng tư.</p>
          </div>
          {refreshBtn}
        </div>
        <div className="li-card inline-org-bar">
          <div className="row-actions" style={{ gap: 10 }}>
            <IconBuilding size={18} />
            <div>
              <strong style={{ fontSize: 14 }}>Tạo tổ chức mới</strong>
              <div className="muted" style={{ fontSize: 12 }}>
                Hiện có {(data?.organizations || []).length} tổ chức. Tổ chức mới sẽ xuất hiện ngay trong danh sách chọn của HR.
              </div>
            </div>
          </div>
          <form className="inline-org-form" onSubmit={handleCreateOrg}>
            <input
              aria-label="Tên tổ chức mới"
              className="input"
              value={newOrgName}
              onChange={(e) => setNewOrgName(e.target.value)}
              placeholder="Nhập tên tổ chức mới..."
              maxLength={255}
              required
              disabled={creatingOrg}
            />
            <button type="submit" className="btn btn-primary btn-sm" disabled={creatingOrg || !newOrgName.trim()}>
              <IconPlus size={14} />
              {creatingOrg ? 'Đang tạo…' : 'Tạo tổ chức mới'}
            </button>
          </form>
        </div>
        <div className="li-card table-wrap">
          <table className="data-table">
            <thead>
              <tr>
                <th>ID</th>
                <th>Họ tên</th>
                <th>Email (đã ẩn)</th>
                <th>Vai trò</th>
                <th>Tổ chức</th>
                <th>Trạng thái</th>
                <th>Thao tác</th>
              </tr>
            </thead>
            <tbody>
              {(data?.users || []).map((u) => (
                <tr key={u.id}>
                  <td className="mono">#{u.id}</td>
                  <td>
                    <strong>{u.name}</strong>
                  </td>
                  <td className="mono">{u.email_masked}</td>
                  <td>
                    <span className="badge badge-info">{u.role}</span>
                  </td>
                  <td>
                    {u.role === 'recruiter' && data.organizations?.length ? (
                      <select
                        className="select"
                        style={{ minHeight: 34, padding: '4px 8px' }}
                        aria-label={`Tổ chức của ${u.name}`}
                        value={u.org_id || ''}
                        onChange={(e) => {
                          if (e.target.value) {
                            act(`/admin/users/${u.id}/organization/${e.target.value}`, 'PUT', 'Đã cập nhật tổ chức.');
                          }
                        }}
                      >
                        <option value="">Chọn tổ chức</option>
                        {data.organizations.map((org) => (
                          <option value={org.id} key={org.id}>
                            {org.name}
                          </option>
                        ))}
                      </select>
                    ) : (
                      <span className="muted">—</span>
                    )}
                  </td>
                  <td>
                    <span className={`badge ${u.active ? 'badge-ok' : 'badge-err'}`}>{u.active ? 'Hoạt động' : 'Đã khóa'}</span>
                  </td>
                  <td>
                    {u.role !== 'admin' ? (
                      <button
                        type="button"
                        className={`btn btn-sm ${u.active ? 'btn-danger' : 'btn-secondary'}`}
                        onClick={() =>
                          act(`/admin/users/${u.id}?active=${!u.active}`, 'PUT', u.active ? 'Đã khóa tài khoản.' : 'Đã mở khóa.')
                        }
                      >
                        {u.active ? 'Khóa' : 'Mở khóa'}
                      </button>
                    ) : (
                      <span className="muted">Quản trị</span>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </>
    );
  }

  const logs = (data?.audit || []).filter((a) => auditFilter === 'all' || a.outcome === auditFilter);

  return (
    <>
      <div className="page-header">
        <div>
          <h2>Nhật ký kiểm toán (Audit Log)</h2>
          <p>Ghi nhận truy cập nhạy cảm và yêu cầu trái phép — không chứa nội dung CV.</p>
        </div>
        <div className="row-actions">
          <select
            className="select"
            style={{ width: 'auto', minHeight: 34 }}
            aria-label="Lọc kết quả"
            value={auditFilter}
            onChange={(e) => setAuditFilter(e.target.value)}
          >
            <option value="all">Tất cả sự kiện</option>
            <option value="denied">Bị chặn (denied)</option>
            <option value="allowed">Cho phép (allowed)</option>
            <option value="failure">Sự cố (failure)</option>
          </select>
          {refreshBtn}
        </div>
      </div>
      <div className="li-card table-wrap">
        <table className="data-table">
          <thead>
            <tr>
              <th>Thời gian</th>
              <th>Kết quả</th>
              <th>Tài khoản</th>
              <th>Hành động</th>
              <th>Tài nguyên</th>
              <th>Trace ID</th>
            </tr>
          </thead>
          <tbody>
            {logs.map((a) => (
              <tr key={a.id}>
                <td className="muted">{new Date(a.time).toLocaleString('vi-VN')}</td>
                <td>
                  <span
                    className={`badge ${
                      a.outcome === 'denied' || a.outcome === 'failure'
                        ? 'badge-err'
                        : a.outcome === 'success' || a.outcome === 'allowed'
                          ? 'badge-ok'
                          : 'badge-info'
                    }`}
                  >
                    {a.outcome}
                  </span>
                </td>
                <td className="mono">{a.actor ? `User #${a.actor}` : 'system'}</td>
                <td>{a.action}</td>
                <td className="mono">{a.resource || '—'}</td>
                <td className="mono">{a.request_id || '—'}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  );
}

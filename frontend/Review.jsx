import React, { useEffect, useState } from 'react';
import {
  IconActivity,
  IconAlert,
  IconCheck,
  IconClock,
  IconDownload,
  IconEye,
  IconEyeOff,
  IconFileText,
  IconLayers,
  IconLock,
  IconRefresh,
  IconShield,
  IconSparkles,
  IconTrash,
  IconXCircle,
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
  queued: { label: 'Đang xử lý CV', tone: 'warn' },
  done: { label: 'Sẵn sàng AI', tone: 'ok' },
  failed: { label: 'Lỗi xử lý', tone: 'err' },
};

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
  const [reports, setReports] = useState([]);
  const [question, setQuestion] = useState('');
  const [busy, setBusy] = useState(false);
  const [person, setPerson] = useState(null);
  const [history, setHistory] = useState([]);
  const [status, setStatus] = useState(application.status || 'submitted');
  const [note, setNote] = useState('');

  async function loadAll() {
    const [repList, histList] = await Promise.all([
      api(`/applications/${id}/reports`),
      api(`/applications/${id}/history`),
    ]);
    setReports(repList);
    setHistory(histList);
  }

  useEffect(() => {
    setPerson(null);
    setStatus(application.status || 'submitted');
    loadAll().catch((e) => notify(e.message));
  }, [id]);

  async function runAnalysis(e) {
    e.preventDefault();
    setBusy(true);
    try {
      await api(`/applications/${id}/reports`, {
        method: 'POST',
        body: JSON.stringify(question.trim() ? { question: question.trim() } : {}),
      });
      setQuestion('');
      await loadAll();
      notify('Đã hoàn tất phân tích độ phù hợp bằng AI.');
    } catch (e) {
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
      notify('Đã cập nhật trạng thái hồ sơ.');
    } catch (e) {
      notify(e.message);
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
          const findings = r.result.findings || [];
          const matchedCount = findings.filter((f) => f.status === 'match').length;
          return (
            <article className="report-card" key={r.id}>
              <div className="report-header">
                <div>
                  <strong>{r.question}</strong>
                  <div className="row-actions" style={{ marginTop: 6 }}>
                    {r.result.model_version && <span className="badge mono">{r.result.model_version}</span>}
                    {r.result.cached && <span className="badge badge-ok">Tải nhanh từ Cache</span>}
                    {r.result.injection_flagged && (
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

              {r.result.message && <p className="muted">{r.result.message}</p>}

              {findings.map((f, idx) => (
                <div className="finding-item" key={idx}>
                  <div className="finding-top">
                    <strong>{f.criterion}</strong>
                    <FindingBadge status={f.status} />
                  </div>
                  {f.quote && (
                    <blockquote className="quote-box">
                      “{f.quote}”
                      <div className="mono" style={{ marginTop: 4, color: 'var(--ink-muted)' }}>
                        Vị trí trong CV: {f.location || 'CV'}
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
            <option value="interview">Mời phỏng vấn</option>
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
        <div style={{ gridColumn: '1 / -1' }}>
          <button type="submit" className="btn btn-primary btn-sm">
            Lưu quyết định
          </button>
        </div>
      </form>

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

  return (
    <div style={{ width: '100%' }}>
      <div className="row-actions">
        <button type="button" className="btn btn-outline btn-sm" onClick={() => setEditing(!editing)}>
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
        <button
          type="button"
          className="btn btn-danger btn-sm"
          onClick={async () => {
            try {
              await api(`/jobs/${job.id}`, { method: 'DELETE' });
              await refresh();
              notify('Đã đóng tin tuyển dụng.');
            } catch (e) {
              notify(e.message);
            }
          }}
        >
          Đóng tin
        </button>
      </div>

      {editing && (
        <form
          className="form-stack"
          style={{ marginTop: 12 }}
          onSubmit={async (e) => {
            e.preventDefault();
            const values = Object.fromEntries(new FormData(e.currentTarget));
            try {
              await api(`/jobs/${job.id}`, { method: 'PUT', body: JSON.stringify(values) });
              setEditing(false);
              await refresh();
              notify('Đã lưu phiên bản JD mới.');
            } catch (err) {
              notify(err.message);
            }
          }}
        >
          <div className="field">
            <label htmlFor={`edit-title-${job.id}`}>Tiêu đề vị trí</label>
            <input id={`edit-title-${job.id}`} className="input" name="title" defaultValue={job.title} required />
          </div>
          <div className="field">
            <label htmlFor={`edit-desc-${job.id}`}>Yêu cầu công việc (mỗi yêu cầu 1 dòng)</label>
            <textarea id={`edit-desc-${job.id}`} className="textarea" name="description" defaultValue={job.description} required />
          </div>
          <div>
            <button type="submit" className="btn btn-primary btn-sm">
              Lưu phiên bản mới
            </button>
          </div>
        </form>
      )}

      {showVersions && versions.length > 0 && (
        <div className="timeline" style={{ marginTop: 12 }}>
          {versions.map((v) => (
            <div className="timeline-item" key={v.version}>
              <strong>
                <span className="mono">v{v.version}</span> {v.title}
              </strong>
              <p className="muted" style={{ margin: '4px 0 0', whiteSpace: 'pre-wrap' }}>
                {v.description}
              </p>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

export function AdminConsole({ api, tab, notify }) {
  const [data, setData] = useState(null);
  const [services, setServices] = useState(null);
  const [auditFilter, setAuditFilter] = useState('all');

  async function load() {
    try {
      const [adminData, svcData] = await Promise.all([api('/admin'), api('/admin/services')]);
      setData(adminData);
      setServices(svcData);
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

  const refreshBtn = (
    <button type="button" className="btn btn-secondary btn-sm" onClick={load}>
      <IconRefresh size={14} /> Làm mới
    </button>
  );

  if (tab === 'health') {
    return (
      <>
        <div className="page-header">
          <div>
            <h2>Giám sát hệ thống</h2>
            <p>Trạng thái API, PostgreSQL, AI RAG, Qdrant, Redis và Worker xử lý CV.</p>
          </div>
          {refreshBtn}
        </div>

        {services && (
          <>
            <div className="kpi-grid">
              <div className="kpi-card">
                <div className="kpi-label">CV đã lập chỉ mục</div>
                <div className="kpi-value">{services.done}</div>
              </div>
              <div className="kpi-card">
                <div className="kpi-label">Đang chờ xử lý</div>
                <div className="kpi-value">{services.queued}</div>
              </div>
              <div className="kpi-card">
                <div className="kpi-label">Tác vụ lỗi</div>
                <div className="kpi-value" style={{ color: services.failed > 0 ? 'var(--err-ink)' : 'inherit' }}>
                  {services.failed}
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
                        <span className="mono">{w.worker_id}</span>
                        <span className={`badge ${w.status === 'online' ? 'badge-ok' : 'badge-err'}`}>{w.status}</span>
                      </div>
                    ))}
                  </div>
                ) : (
                  <p className="muted">Đang chờ tín hiệu từ worker.</p>
                )}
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
              {(data?.tasks || []).map((t) => (
                <tr key={t.id}>
                  <td className="mono">#{t.id}</td>
                  <td className="mono">CV-{t.cv_id}</td>
                  <td>{t.kind}</td>
                  <td>
                    <StatusBadge value={t.state} />
                  </td>
                  <td>{t.attempts}</td>
                  <td className="mono">{t.error || '—'}</td>
                  <td>
                    {t.state === 'failed' ? (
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
              ))}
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
                        defaultValue={u.org_id || ''}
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

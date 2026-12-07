import React, { useEffect, useMemo, useRef, useState } from 'react';
import { createRoot } from 'react-dom/client';
import {
  IconActivity,
  IconBell,
  IconBriefcase,
  IconCheck,
  IconChevronDown,
  IconEye,
  IconEyeOff,
  IconFileText,
  IconGoogle,
  IconHistory,
  IconLogOut,
  IconRefresh,
  IconSearch,
  IconShield,
  IconSparkles,
  IconTrash,
  IconUpload,
  IconUser,
  IconUsers,
} from './icons';
import {
  AdminConsole,
  CandidateHistory,
  CriteriaEditor,
  JOB_STATUS_OPTIONS,
  ManageJob,
  NotificationKindBadge,
  ReviewPanel,
  StatusBadge,
  sanitizeCriteria,
} from './Review';
import './style.css';

const PENDING_CV_STATES = new Set(['queued', 'running', 'pending', 'processing']);

function initialsOf(name) {
  const parts = (name || 'TB').trim().split(/\s+/);
  if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase();
  return (parts[0][0] + parts[parts.length - 1][0]).toUpperCase();
}

function canManageJob(job, session, profile) {
  if (session?.role !== 'recruiter') return false;
  if (profile?.org_id && job.org_id) {
    return job.org_id === profile.org_id;
  }
  return job.owner_id === session.id;
}

function isCvPending(cv) {
  const idx = String(cv.index_status || '').toLowerCase();
  const ext = String(cv.extraction_status || '').toLowerCase();
  return PENDING_CV_STATES.has(idx) || PENDING_CV_STATES.has(ext);
}

function isCvReady(cv) {
  const idx = String(cv.index_status || '').toLowerCase();
  return idx === 'done' || idx === 'succeeded' || idx === 'indexed';
}

function JobFeedCard({ job, session, canManage, cvs, isApplied, onApply, onViewApplications, onOpenAuth, api, refresh, notify }) {
  const [expanded, setExpanded] = useState(false);
  const [selectedCvId, setSelectedCvId] = useState(() => (cvs.length === 1 ? String(cvs[0].id) : ''));

  useEffect(() => {
    if (cvs.length === 1) {
      setSelectedCvId(String(cvs[0].id));
    } else if (selectedCvId && !cvs.some((cv) => String(cv.id) === selectedCvId)) {
      setSelectedCvId('');
    }
  }, [cvs, selectedCvId]);

  // Build ONE clean requirement list (never repeating description + chips twice!)
  const items = useMemo(() => {
    if (job.criteria && job.criteria.length > 0) {
      return job.criteria.map((c) => ({
        key: c.id || c.ordinal,
        text: c.requirement,
        required: c.required,
        kind: c.kind,
      }));
    }
    return (job.description || '')
      .split('\n')
      .map((line) => line.trim().replace(/^[-•*]\s*/, ''))
      .filter(Boolean)
      .map((text, idx) => ({ key: idx, text, required: true }));
  }, [job]);

  const visibleItems = expanded ? items : items.slice(0, 3);
  const hiddenCount = Math.max(0, items.length - 3);
  const requiredCount = items.filter((i) => i.required).length;
  const versionLabel = job.active_version_no ?? job.active_revision;
  const jobStatus = job.status || 'open';

  return (
    <article className="li-card">
      <div className="feed-post-head">
        <div className="feed-post-meta">
          <div className="org-logo" aria-hidden="true">
            {initialsOf(job.title)}
          </div>
          <div>
            <h3 className="feed-post-title">{job.title}</h3>
            <p className="feed-post-sub">
              {requiredCount} yêu cầu bắt buộc
              {items.length - requiredCount > 0 ? ` · ${items.length - requiredCount} điểm cộng` : ''}
            </p>
          </div>
        </div>
        <div className="row-actions" style={{ gap: 6 }}>
          <StatusBadge value={jobStatus} />
          {versionLabel != null && <span className="badge mono">JD v{versionLabel}</span>}
        </div>
      </div>

      <div className="feed-post-body">
        <ul className="req-list">
          {visibleItems.map((item) => (
            <li className="req-item" key={item.key}>
              <span className={`req-dot ${item.required ? '' : 'opt'}`} aria-hidden="true" />
              <span>
                {item.text}
                {!item.required && <span className="req-tag">(Ưu tiên)</span>}
              </span>
            </li>
          ))}
        </ul>

        {hiddenCount > 0 && (
          <button type="button" className="expand-btn" onClick={() => setExpanded(!expanded)}>
            {expanded ? 'Thu gọn yêu cầu' : `... xem thêm ${hiddenCount} yêu cầu`}
          </button>
        )}
      </div>

      <div className="feed-post-footer">
        {!session && (
          <>
            <span className="muted">Ứng tuyển nhanh với CV PDF / DOCX</span>
            <button type="button" className="btn btn-primary btn-sm" onClick={() => onOpenAuth('login')}>
              Ứng tuyển ngay
            </button>
          </>
        )}

        {session?.role === 'candidate' && isApplied && (
          <div className="row-actions" style={{ width: '100%', justifyContent: 'space-between' }}>
            <span className="badge badge-ok">
              <IconCheck size={13} /> Đã ứng tuyển vị trí này
            </span>
            <button type="button" className="btn btn-secondary btn-sm" onClick={onViewApplications}>
              Xem tiến trình
            </button>
          </div>
        )}

        {session?.role === 'candidate' && !isApplied && (
          <form
            className="row-actions"
            style={{ width: '100%' }}
            onSubmit={(e) => {
              e.preventDefault();
              const rawCvId = String(selectedCvId || '').trim();
              if (rawCvId) {
                const cvId = /^\d+$/.test(rawCvId) ? Number(rawCvId) : rawCvId;
                onApply(job.id, cvId);
              }
            }}
          >
            <select
              className="select"
              style={{ flex: 1, minHeight: 36 }}
              name="cv_id"
              value={selectedCvId}
              onChange={(e) => setSelectedCvId(e.target.value)}
              aria-label={`Chọn CV để ứng tuyển ${job.title}`}
              required
            >
              <option value="">{cvs.length ? 'Chọn CV của bạn để nộp...' : 'Bạn chưa tải CV lên'}</option>
              {cvs.map((cv) => (
                <option value={String(cv.id)} key={cv.id}>
                  {cv.filename} (v{cv.version_no || 1} · {isCvReady(cv) ? 'Sẵn sàng AI' : 'Đang xử lý'})
                </option>
              ))}
            </select>
            <button type="submit" className="btn btn-primary btn-sm" disabled={!cvs.length || jobStatus !== 'open'}>
              Ứng tuyển ngay
            </button>
          </form>
        )}

        {session?.role === 'recruiter' && canManage && (
          <ManageJob job={job} api={api} refresh={refresh} notify={notify} />
        )}

        {session?.role === 'recruiter' && !canManage && (
          <span className="muted">Tin tuyển dụng của tổ chức khác</span>
        )}
      </div>
    </article>
  );
}

function UserAvatar({ name, avatarUrl, className = 'avatar' }) {
  const [imgError, setImgError] = useState(false);

  useEffect(() => {
    setImgError(false);
  }, [avatarUrl]);

  return (
    <div className={className}>
      {avatarUrl && !imgError ? (
        <img
          className="avatar-img"
          src={avatarUrl}
          alt={name || 'Ảnh đại diện'}
          referrerPolicy="no-referrer"
          onError={() => setImgError(true)}
        />
      ) : (
        initialsOf(name)
      )}
    </div>
  );
}

function CvCard({ cv, jobDetails, api, refresh, notify }) {
  const versionInputRef = useRef(null);
  const [uploadingVersion, setUploadingVersion] = useState(false);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [loadingVersions, setLoadingVersions] = useState(false);
  const [versions, setVersions] = useState(null);

  async function loadVersions() {
    setLoadingVersions(true);
    try {
      const list = await api(`/cvs/${cv.id}/versions`);
      setVersions(Array.isArray(list) ? list : []);
    } catch (err) {
      notify(err.message || 'Không thể tải lịch sử phiên bản CV.');
    } finally {
      setLoadingVersions(false);
    }
  }

  function handleToggleHistory() {
    const next = !historyOpen;
    setHistoryOpen(next);
    if (next) {
      loadVersions();
    }
  }

  async function handleNewVersionUpload(event) {
    const file = event.target.files?.[0];
    event.target.value = '';
    if (!file || uploadingVersion) return;

    const fd = new FormData();
    fd.append('file', file);
    setUploadingVersion(true);
    try {
      const res = await api(`/cvs/${cv.id}/versions`, { method: 'POST', body: fd });
      await refresh();
      if (historyOpen) {
        await loadVersions();
      }
      notify(`Đã cập nhật phiên bản v${res.version_no || ''} cho ${cv.filename}.`);
    } catch (err) {
      notify(err.message || 'Cập nhật phiên bản mới thất bại.');
    } finally {
      setUploadingVersion(false);
    }
  }

  return (
    <div className="li-card li-card-pad">
      <div className="row-actions" style={{ justifyContent: 'space-between', alignItems: 'flex-start' }}>
        <div className="row-actions" style={{ alignItems: 'flex-start' }}>
          <div className="org-logo">
            <IconFileText size={20} />
          </div>
          <div>
            <div className="row-actions" style={{ gap: 6 }}>
              <strong>{cv.filename}</strong>
              <span
                className="badge badge-info mono"
                title={cv.cv_version_id ? `CV Version ID: ${cv.cv_version_id}` : `Phiên bản ${cv.version_no || 1}`}
              >
                v{cv.version_no || 1}
              </span>
            </div>
            <div className="cv-meta-row">
              {cv.extraction_status && (
                <span className="cv-meta-pair">
                  <span className="muted">Trích xuất:</span>
                  <StatusBadge value={cv.extraction_status} />
                </span>
              )}
              <span className="cv-meta-pair">
                <span className="muted">Chỉ mục:</span>
                <StatusBadge value={cv.index_status || 'queued'} />
              </span>
              {cv.size_bytes != null && <span className="muted">{(cv.size_bytes / 1024).toFixed(1)} KB</span>}
              {cv.job_id && (
                <span className="muted mono">
                  Job #{cv.job_id}
                  {jobDetails[cv.job_id]?.attempts != null ? ` · thử ${jobDetails[cv.job_id].attempts} lần` : ''}
                </span>
              )}
              {cv.job_id && jobDetails[cv.job_id]?.last_error_code && (
                <span className="badge badge-err mono">{jobDetails[cv.job_id].last_error_code}</span>
              )}
            </div>
          </div>
        </div>
        <button
          type="button"
          className="btn btn-danger btn-sm"
          onClick={async () => {
            try {
              await api(`/cvs/${cv.id}`, { method: 'DELETE' });
              await refresh();
              notify('Đã thu hồi quyền xem và xóa CV khỏi hệ thống.');
            } catch (err) {
              notify(err.message);
            }
          }}
        >
          <IconTrash size={14} /> Xóa & Thu hồi
        </button>
      </div>

      <div className="cv-card-footer">
        <input
          ref={versionInputRef}
          type="file"
          accept=".pdf,.docx"
          style={{ display: 'none' }}
          onChange={handleNewVersionUpload}
        />
        <button
          type="button"
          className="btn btn-outline btn-sm"
          disabled={uploadingVersion}
          onClick={() => versionInputRef.current?.click()}
        >
          <IconUpload size={14} />
          {uploadingVersion ? 'Đang tải phiên bản…' : 'Cập nhật phiên bản mới'}
        </button>

        <button
          type="button"
          className="btn btn-secondary btn-sm"
          aria-expanded={historyOpen}
          onClick={handleToggleHistory}
        >
          <IconHistory size={14} />
          <span>Lịch sử phiên bản</span>
          <IconChevronDown size={14} className={`chevron-icon ${historyOpen ? 'open' : ''}`} />
        </button>
      </div>

      {historyOpen && (
        <div className="cv-version-history">
          {loadingVersions && !versions ? (
            <span className="muted">Đang tải lịch sử phiên bản…</span>
          ) : versions && versions.length ? (
            versions.map((v) => (
              <div className="cv-version-row" key={v.id || v.version_no}>
                <div className="row-actions" style={{ gap: 8 }}>
                  <span className="badge badge-info mono">v{v.version_no}</span>
                  <strong>{v.filename}</strong>
                  <StatusBadge value={v.extraction_status} />
                </div>
                <div className="cv-version-meta">
                  {v.size_bytes != null && <span>{(v.size_bytes / 1024).toFixed(1)} KB</span>}
                  {v.sha256 && (
                    <span className="mono" title={v.sha256}>
                      sha256:{v.sha256.slice(0, 12)}
                    </span>
                  )}
                  {v.created_at && <span>{new Date(v.created_at).toLocaleString('vi-VN')}</span>}
                </div>
              </div>
            ))
          ) : (
            <span className="muted">Chưa có dữ liệu lịch sử phiên bản.</span>
          )}
        </div>
      )}
    </div>
  );
}

function App() {
  const [session, setSession] = useState(() => JSON.parse(sessionStorage.getItem('session') || 'null'));
  const [jobs, setJobs] = useState([]);
  const [cvs, setCvs] = useState([]);
  const [applications, setApplications] = useState([]);
  const [profile, setProfile] = useState(null);
  const [toast, setToast] = useState('');
  const [publicPage, setPublicPage] = useState(() =>
    window.location.hash === '#/login' || window.location.hash === '#/register' ? 'auth' : 'home'
  );
  const [registering, setRegistering] = useState(() => window.location.hash === '#/register');
  const [showPassword, setShowPassword] = useState(false);
  const [searchTerm, setSearchTerm] = useState('');
  const [tab, setTab] = useState('feed');
  const [selectedAppId, setSelectedAppId] = useState(null);
  const [showJobComposer, setShowJobComposer] = useState(false);
  const [draftDesc, setDraftDesc] = useState('');
  const [draftStatus, setDraftStatus] = useState('open');
  const [previewCriteria, setPreviewCriteria] = useState([]);
  const [normalizingDraft, setNormalizingDraft] = useState(false);
  const [uploadingBatch, setUploadingBatch] = useState(false);
  const [uploadBatch, setUploadBatch] = useState(null);
  const [jobDetails, setJobDetails] = useState({});
  const [notifications, setNotifications] = useState([]);
  const [unreadNotifications, setUnreadNotifications] = useState(0);
  const [notifFilter, setNotifFilter] = useState('all');
  const [googleConfig, setGoogleConfig] = useState({ enabled: false, client_id: null });
  const [authRole, setAuthRole] = useState('candidate');
  const [googleRedirecting, setGoogleRedirecting] = useState(false);
  const [oauthCallbackLoading, setOauthCallbackLoading] = useState(() => window.location.pathname === '/login/callback');
  const cvInputRef = useRef(null);
  const oauthHandledRef = useRef(false);
  const prevUnreadRef = useRef(null);

  function notify(msg) {
    setToast(msg);
  }

  useEffect(() => {
    if (!toast) return;
    const t = setTimeout(() => setToast(''), 5500);
    return () => clearTimeout(t);
  }, [toast]);

  async function api(path, options = {}) {
    const headers = {
      ...(options.body instanceof FormData ? {} : { 'Content-Type': 'application/json' }),
      ...(session ? { Authorization: `Bearer ${session.token}` } : {}),
    };
    const response = await fetch('/api' + path, { ...options, headers });
    if (response.ok && options.binary) return response.blob();
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      const err = new Error(typeof data.detail === 'string' ? data.detail : 'Yêu cầu không hợp lệ');
      err.status = response.status;
      err.detail = data.detail;
      err.data = data;
      throw err;
    }
    return data;
  }

  async function refresh() {
    try {
      setJobs(await api(session?.role === 'recruiter' ? '/jobs?fresh=true&include_drafts=true' : '/jobs'));
      if (session) {
        setProfile(await api('/me'));
        if (session.role !== 'admin') {
          const apps = await api('/applications');
          setApplications(apps);
          if (apps.length && !apps.some((a) => a.id === selectedAppId)) {
            setSelectedAppId(apps[0].id);
          }
          if (session.role === 'candidate') {
            const [cvRows, notifPayload] = await Promise.all([api('/cvs'), api('/notifications')]);
            setCvs(cvRows);
            const items = Array.isArray(notifPayload?.items) ? notifPayload.items : [];
            const unread = Number(notifPayload?.unread_count || 0);
            setNotifications(items);
            setUnreadNotifications(unread);
            prevUnreadRef.current = unread;
          }
        }
      } else {
        setProfile(null);
        setApplications([]);
        setCvs([]);
        setNotifications([]);
        setUnreadNotifications(0);
        prevUnreadRef.current = null;
        setSelectedAppId(null);
      }
    } catch (error) {
      notify(error.message);
    }
  }

  useEffect(() => {
    if (!session) {
      setTab('feed');
    } else if (session.role === 'admin') {
      setTab('health');
    } else {
      setTab('feed');
    }
    refresh();
  }, [session]);

  const hasPendingCvs = useMemo(() => cvs.some(isCvPending), [cvs]);

  async function fetchProcessingJobs(cvList) {
    const targets = (cvList || []).filter(
      (cv) => cv.job_id && (isCvPending(cv) || String(cv.index_status || '').toLowerCase() === 'failed')
    );
    if (!targets.length) return;
    const entries = await Promise.all(
      targets.map(async (cv) => {
        try {
          const detail = await api(`/processing-jobs/${cv.job_id}`);
          return [cv.job_id, detail];
        } catch {
          return null;
        }
      })
    );
    const updates = Object.fromEntries(entries.filter(Boolean));
    if (Object.keys(updates).length) {
      setJobDetails((prev) => ({ ...prev, ...updates }));
    }
  }

  useEffect(() => {
    if (session?.role === 'candidate' && cvs.length) {
      fetchProcessingJobs(cvs);
    }
  }, [session, cvs]);

  // Auto-poll /cvs every 4 seconds while any CV is queued/running/pending (FR-10, P-02)
  useEffect(() => {
    if (session?.role !== 'candidate' || !hasPendingCvs) return;
    let cancelled = false;
    const timer = setInterval(async () => {
      try {
        const latest = await api('/cvs');
        if (!cancelled) setCvs(latest);
      } catch {
        // ignore transient polling failure
      }
    }, 4000);
    return () => {
      cancelled = true;
      clearInterval(timer);
    };
  }, [session, hasPendingCvs]);

  // Auto-poll /notifications every 15 seconds for candidate HR updates
  useEffect(() => {
    if (session?.role !== 'candidate') return;
    let cancelled = false;
    const timer = setInterval(async () => {
      try {
        const [notifPayload, apps] = await Promise.all([api('/notifications'), api('/applications')]);
        if (cancelled) return;
        const items = Array.isArray(notifPayload?.items) ? notifPayload.items : [];
        const unread = Number(notifPayload?.unread_count || 0);
        if (prevUnreadRef.current !== null && unread > prevUnreadRef.current) {
          notify('Bạn có thông báo mới từ nhà tuyển dụng!');
        }
        prevUnreadRef.current = unread;
        setNotifications(items);
        setUnreadNotifications(unread);
        setApplications(apps);
      } catch {
        // ignore transient polling failure
      }
    }, 15000);
    return () => {
      cancelled = true;
      clearInterval(timer);
    };
  }, [session]);

  async function markNotificationRead(notifId) {
    try {
      const res = await api(`/notifications/${notifId}/read`, { method: 'POST' });
      const nextUnread = Number(res?.unread_count ?? 0);
      prevUnreadRef.current = nextUnread;
      setUnreadNotifications(nextUnread);
      setNotifications((prev) => prev.map((n) => (n.id === notifId ? { ...n, is_read: true } : n)));
      setApplications(await api('/applications'));
    } catch (err) {
      notify(err.message || 'Không thể đánh dấu đã đọc.');
    }
  }

  async function markAllNotificationsRead() {
    try {
      await api('/notifications/read-all', { method: 'POST' });
      prevUnreadRef.current = 0;
      setUnreadNotifications(0);
      setNotifications((prev) => prev.map((n) => ({ ...n, is_read: true })));
      setApplications((prev) => prev.map((a) => ({ ...a, unread_notifications: 0 })));
      notify('Đã đánh dấu tất cả thông báo là đã đọc.');
    } catch (err) {
      notify(err.message || 'Không thể đánh dấu tất cả đã đọc.');
    }
  }

  useEffect(() => {
    const syncHash = () => {
      if (window.location.hash === '#/login') {
        setRegistering(false);
        setPublicPage('auth');
      } else if (window.location.hash === '#/register') {
        setRegistering(true);
        setPublicPage('auth');
      } else {
        setPublicPage('home');
      }
    };
    window.addEventListener('hashchange', syncHash);
    return () => window.removeEventListener('hashchange', syncHash);
  }, []);

  useEffect(() => {
    if (session) return;
    let cancelled = false;
    api('/auth/google/config')
      .then((cfg) => {
        if (!cancelled && cfg) setGoogleConfig(cfg);
      })
      .catch(() => {
        if (!cancelled) setGoogleConfig({ enabled: false, client_id: null });
      });
    return () => {
      cancelled = true;
    };
  }, [session]);

  useEffect(() => {
    if (window.location.pathname !== '/login/callback') return;
    if (oauthHandledRef.current) return;
    oauthHandledRef.current = true;

    const params = new URLSearchParams(window.location.search);
    const error = params.get('error');
    const code = params.get('code');
    const state = params.get('state');

    if (error) {
      window.history.replaceState(null, '', '/#/login');
      setOauthCallbackLoading(false);
      setRegistering(false);
      setPublicPage('auth');
      notify(`Đăng nhập Google không thành công: ${error}`);
      return;
    }

    if (!code || !state) {
      window.history.replaceState(null, '', '/#/login');
      setOauthCallbackLoading(false);
      setRegistering(false);
      setPublicPage('auth');
      notify('Thiếu thông tin xác thực Google (code hoặc state).');
      return;
    }

    setOauthCallbackLoading(true);
    api('/auth/google/callback', {
      method: 'POST',
      body: JSON.stringify({ code, state }),
    })
      .then((result) => {
        sessionStorage.setItem('session', JSON.stringify(result));
        window.history.replaceState(null, '', '/');
        setSession(result);
        setPublicPage('home');
        setOauthCallbackLoading(false);
        notify(`Chào mừng ${result.name}.`);
      })
      .catch((err) => {
        window.history.replaceState(null, '', '/#/login');
        setOauthCallbackLoading(false);
        setRegistering(false);
        setPublicPage('auth');
        notify(err.message || 'Đăng nhập Google thất bại.');
      });
  }, []);

  async function handleGoogleAuth() {
    if (googleRedirecting) return;
    setGoogleRedirecting(true);
    try {
      const role = registering ? authRole : 'candidate';
      const res = await api(`/auth/google/url?role=${encodeURIComponent(role)}`);
      if (res?.auth_url) {
        window.location.assign(res.auth_url);
      } else {
        throw new Error('Không nhận được đường dẫn xác thực Google.');
      }
    } catch (err) {
      setGoogleRedirecting(false);
      notify(err.message || 'Không thể kết nối Google OAuth.');
    }
  }

  function openAuth(mode = 'login') {
    const isReg = mode === 'register';
    setRegistering(isReg);
    setShowPassword(false);
    setPublicPage('auth');
    window.location.hash = isReg ? '#/register' : '#/login';
    window.scrollTo({ top: 0, behavior: 'instant' });
  }

  function backToHome() {
    setPublicPage('home');
    window.location.hash = '#/';
    window.scrollTo({ top: 0, behavior: 'instant' });
  }

  function logout() {
    sessionStorage.removeItem('session');
    setSession(null);
    setPublicPage('home');
    setUploadBatch(null);
    window.location.hash = '#/';
    notify('Đã đăng xuất an toàn.');
  }

  const filteredJobs = useMemo(() => {
    const q = searchTerm.trim().toLowerCase();
    if (!q) return jobs;
    return jobs.filter((j) => j.title.toLowerCase().includes(q) || j.description.toLowerCase().includes(q));
  }, [jobs, searchTerm]);

  const myJobs = useMemo(
    () => (session?.role === 'recruiter' ? filteredJobs.filter((j) => canManageJob(j, session, profile)) : filteredJobs),
    [filteredJobs, session, profile]
  );

  const orgJobCount = useMemo(
    () => (session?.role === 'recruiter' ? jobs.filter((j) => canManageJob(j, session, profile)).length : jobs.length),
    [jobs, session, profile]
  );

  const appliedJobIds = useMemo(
    () => new Set(applications.filter((a) => !a.revoked && a.status !== 'withdrawn').map((a) => a.job_id)),
    [applications]
  );

  const selectedApp = useMemo(
    () => applications.find((a) => a.id === selectedAppId) || applications[0] || null,
    [applications, selectedAppId]
  );

  async function handleFormSubmit(event, action) {
    event.preventDefault();
    const form = event.currentTarget;
    try {
      await action(new FormData(form));
      form.reset();
      await refresh();
    } catch (error) {
      notify(error.message);
    }
  }

  async function handleCvBatchUpload(event) {
    event.preventDefault();
    const form = event.currentTarget;
    const files = Array.from(cvInputRef.current?.files || []);
    if (!files.length || uploadingBatch) return;

    const initialItems = files.map((file, idx) => ({
      key: `${file.name}-${idx}`,
      name: file.name,
      status: 'pending',
      message: '',
      versionNo: null,
      jobId: null,
    }));

    setUploadingBatch(true);
    setUploadBatch({ total: files.length, completed: 0, failed: 0, items: initialItems });

    let completed = 0;
    let failed = 0;
    const concurrency = Math.min(3, files.length);
    let cursor = 0;

    async function uploadOne(index) {
      const file = files[index];
      setUploadBatch((prev) =>
        prev
          ? {
              ...prev,
              items: prev.items.map((it, i) => (i === index ? { ...it, status: 'uploading' } : it)),
            }
          : prev
      );

      const fd = new FormData();
      fd.append('file', file);
      try {
        const res = await api('/cvs', { method: 'POST', body: fd });
        completed += 1;
        setUploadBatch((prev) =>
          prev
            ? {
                ...prev,
                completed,
                items: prev.items.map((it, i) =>
                  i === index
                    ? {
                        ...it,
                        status: 'done',
                        versionNo: res.version_no || 1,
                        jobId: res.job_id || null,
                      }
                    : it
                ),
              }
            : prev
        );
      } catch (err) {
        failed += 1;
        setUploadBatch((prev) =>
          prev
            ? {
                ...prev,
                failed,
                items: prev.items.map((it, i) =>
                  i === index ? { ...it, status: 'error', message: err.message || 'Tải lên thất bại' } : it
                ),
              }
            : prev
        );
      }
    }

    async function worker() {
      while (cursor < files.length) {
        const nextIndex = cursor;
        cursor += 1;
        await uploadOne(nextIndex);
      }
    }

    await Promise.all(Array.from({ length: concurrency }, () => worker()));
    setUploadingBatch(false);
    form.reset();
    await refresh();

    if (failed === 0) {
      notify(
        files.length === 1
          ? 'Đã tải CV lên thành công. Hệ thống đang xử lý ở nền.'
          : `Đã tải lên ${completed}/${files.length} tệp CV. Hệ thống đang tự động cập nhật tiến trình xử lý.`
      );
    } else {
      notify(`Hoàn tất tải lên: ${completed} thành công, ${failed} lỗi.`);
    }
  }

  async function applyJob(jobId, cvId) {
    try {
      await api('/applications', { method: 'POST', body: JSON.stringify({ job_id: jobId, cv_id: cvId }) });
      await refresh();
      notify('Đã nộp hồ sơ ứng tuyển thành công.');
      setTab('applications');
    } catch (error) {
      notify(error.message);
    }
  }

  async function handleNormalizePreview() {
    if (!draftDesc.trim()) return;
    setNormalizingDraft(true);
    try {
      const res = await api('/jobs/normalize-criteria', {
        method: 'POST',
        body: JSON.stringify({ description: draftDesc }),
      });
      setPreviewCriteria(res.criteria || []);
      notify(`Đã chuẩn hóa ${res.criteria?.length || 0} tiêu chí.`);
    } catch (e) {
      notify(e.message);
    } finally {
      setNormalizingDraft(false);
    }
  }

  const roleLabel =
    session?.role === 'recruiter'
      ? 'Nhà tuyển dụng (HR)'
      : session?.role === 'admin'
        ? 'Quản trị hệ thống'
        : 'Ứng viên tìm việc';

  const displayName = profile?.name || session?.name || '';
  const avatarUrl = profile?.avatar_url || session?.avatar_url || null;

  return (
    <>
      {/* LinkedIn-Style Top Navigation */}
      <header className="li-navbar">
        <div className="li-navbar-inner">
          <div className="li-nav-left">
            <a
              href="#/"
              className="li-brand"
              onClick={(e) => {
                e.preventDefault();
                if (!session) backToHome();
                else setTab(session.role === 'admin' ? 'health' : 'feed');
              }}
            >
              <span className="li-brand-badge">TB</span>
              <span>TalentBridge</span>
            </a>

            {(!session || session.role !== 'admin') && publicPage !== 'auth' && !oauthCallbackLoading && (
              <div className="li-search">
                <IconSearch size={16} />
                <input
                  aria-label="Tìm kiếm việc làm và kỹ năng"
                  value={searchTerm}
                  onChange={(e) => setSearchTerm(e.target.value)}
                  placeholder="Tìm kiếm việc làm, kỹ năng..."
                />
              </div>
            )}
          </div>

          {!session ? (
            <div className="li-nav-auth">
              {publicPage === 'auth' ? (
                <button type="button" className="btn btn-secondary btn-sm" onClick={backToHome}>
                  Quay lại bảng tin việc làm
                </button>
              ) : (
                <>
                  <button type="button" className="btn btn-ghost btn-sm" onClick={() => openAuth('register')}>
                    Tham gia ngay
                  </button>
                  <button type="button" className="btn btn-outline btn-sm" onClick={() => openAuth('login')}>
                    Đăng nhập
                  </button>
                </>
              )}
            </div>
          ) : (
            <nav className="li-nav-tabs" aria-label="Điều hướng chính">
              {session.role === 'candidate' && (
                <>
                  <button type="button" className={`li-nav-tab ${tab === 'feed' ? 'active' : ''}`} onClick={() => setTab('feed')}>
                    <IconBriefcase size={19} />
                    <span>Bảng tin</span>
                  </button>
                  <button type="button" className={`li-nav-tab ${tab === 'cvs' ? 'active' : ''}`} onClick={() => setTab('cvs')}>
                    <IconFileText size={19} />
                    <span>Kho CV</span>
                    {cvs.length > 0 && <span className="li-tab-badge">{cvs.length}</span>}
                  </button>
                  <button type="button" className={`li-nav-tab ${tab === 'applications' ? 'active' : ''}`} onClick={() => setTab('applications')}>
                    <IconCheck size={19} />
                    <span>Đã nộp</span>
                    {applications.length > 0 && <span className="li-tab-badge">{applications.length}</span>}
                  </button>
                  <button type="button" className={`li-nav-tab ${tab === 'notifications' ? 'active' : ''}`} onClick={() => setTab('notifications')}>
                    <IconBell size={19} />
                    <span>Thông báo</span>
                    {unreadNotifications > 0 && <span className="li-tab-badge li-tab-badge-alert">{unreadNotifications}</span>}
                  </button>
                  <button type="button" className={`li-nav-tab ${tab === 'profile' ? 'active' : ''}`} onClick={() => setTab('profile')}>
                    {avatarUrl ? (
                      <UserAvatar name={displayName} avatarUrl={avatarUrl} className="avatar-nav" />
                    ) : (
                      <IconUser size={19} />
                    )}
                    <span>Tôi</span>
                  </button>
                </>
              )}

              {session.role === 'recruiter' && (
                <>
                  <button type="button" className={`li-nav-tab ${tab === 'feed' ? 'active' : ''}`} onClick={() => setTab('feed')}>
                    <IconBriefcase size={19} />
                    <span>Tin tuyển dụng</span>
                  </button>
                  <button type="button" className={`li-nav-tab ${tab === 'applications' ? 'active' : ''}`} onClick={() => setTab('applications')}>
                    <IconSparkles size={19} />
                    <span>Xét duyệt AI</span>
                    {applications.length > 0 && <span className="li-tab-badge">{applications.length}</span>}
                  </button>
                  <button type="button" className={`li-nav-tab ${tab === 'profile' ? 'active' : ''}`} onClick={() => setTab('profile')}>
                    {avatarUrl ? (
                      <UserAvatar name={displayName} avatarUrl={avatarUrl} className="avatar-nav" />
                    ) : (
                      <IconUser size={19} />
                    )}
                    <span>Tôi</span>
                  </button>
                </>
              )}

              {session.role === 'admin' && (
                <>
                  <button type="button" className={`li-nav-tab ${tab === 'health' ? 'active' : ''}`} onClick={() => setTab('health')}>
                    <IconActivity size={19} />
                    <span>Giám sát</span>
                  </button>
                  <button type="button" className={`li-nav-tab ${tab === 'tasks' ? 'active' : ''}`} onClick={() => setTab('tasks')}>
                    <IconFileText size={19} />
                    <span>Hàng đợi</span>
                  </button>
                  <button type="button" className={`li-nav-tab ${tab === 'users' ? 'active' : ''}`} onClick={() => setTab('users')}>
                    <IconUsers size={19} />
                    <span>Tài khoản</span>
                  </button>
                  <button type="button" className={`li-nav-tab ${tab === 'audit' ? 'active' : ''}`} onClick={() => setTab('audit')}>
                    <IconShield size={19} />
                    <span>Kiểm toán</span>
                  </button>
                  {avatarUrl && (
                    <div className="li-nav-avatar-pill" title={displayName}>
                      <UserAvatar name={displayName} avatarUrl={avatarUrl} className="avatar-nav" />
                    </div>
                  )}
                </>
              )}

              <div className="li-nav-divider" />
              <button type="button" className="li-nav-tab" onClick={logout}>
                <IconLogOut size={19} />
                <span>Đăng xuất</span>
              </button>
            </nav>
          )}
        </div>
      </header>

      {/* ============== GOOGLE OAUTH CALLBACK LOADING ============== */}
      {!session && oauthCallbackLoading ? (
        <main className="auth-page">
          <section className="auth-card oauth-loading-card" aria-label="Đang xác thực Google">
            <div className="spinner" aria-hidden="true" />
            <h1 style={{ fontSize: 21, marginBottom: 8 }}>Đang đăng nhập với Google…</h1>
            <p className="auth-card-sub" style={{ marginBottom: 0 }}>
              Hệ thống đang xác thực tài khoản và thiết lập phiên làm việc an toàn.
            </p>
          </section>
        </main>
      ) : !session && publicPage === 'auth' ? (
        <main className="auth-page">
          <section className="auth-card" aria-label="Đăng nhập hoặc đăng ký tài khoản">
            <h1>{registering ? 'Tham gia TalentBridge' : 'Đăng nhập'}</h1>
            <p className="auth-card-sub">
              {registering
                ? 'Tạo tài khoản miễn phí cho ứng viên hoặc nhà tuyển dụng.'
                : 'Cập nhật cơ hội nghề nghiệp và đối chiếu CV thông minh.'}
            </p>

            <div className="segmented">
              <button type="button" className={!registering ? 'active' : ''} onClick={() => openAuth('login')}>
                Đăng nhập
              </button>
              <button type="button" className={registering ? 'active' : ''} onClick={() => openAuth('register')}>
                Đăng ký mới
              </button>
            </div>

            <form
              className="form-stack"
              onSubmit={(e) =>
                handleFormSubmit(e, async (f) => {
                  const body = Object.fromEntries(f);
                  if (registering) {
                    await api('/auth/register', { method: 'POST', body: JSON.stringify(body) });
                    openAuth('login');
                    notify('Đã tạo tài khoản thành công. Hãy đăng nhập.');
                  } else {
                    const result = await api('/auth/login', { method: 'POST', body: JSON.stringify(body) });
                    sessionStorage.setItem('session', JSON.stringify(result));
                    setSession(result);
                    setPublicPage('home');
                    window.location.hash = '#/';
                    notify(`Chào mừng ${result.name}.`);
                  }
                })
              }
            >
              {registering && (
                <div className="field">
                  <label htmlFor="auth-name">Họ và tên</label>
                  <input id="auth-name" className="input" name="name" placeholder="Nguyễn Văn A" required />
                </div>
              )}

              <div className="field">
                <label htmlFor="auth-email">Email</label>
                <input id="auth-email" className="input" name="email" type="email" autoComplete="email" placeholder="ten@congty.com" required />
              </div>

              <div className="field">
                <label htmlFor="auth-password">Mật khẩu</label>
                <div className="password-wrap">
                  <input
                    id="auth-password"
                    className="input"
                    name="password"
                    type={showPassword ? 'text' : 'password'}
                    autoComplete={registering ? 'new-password' : 'current-password'}
                    minLength="8"
                    placeholder="Tối thiểu 8 ký tự"
                    required
                  />
                  <button
                    type="button"
                    className="password-toggle"
                    aria-label={showPassword ? 'Ẩn mật khẩu' : 'Hiện mật khẩu'}
                    onClick={() => setShowPassword(!showPassword)}
                  >
                    {showPassword ? <IconEyeOff size={16} /> : <IconEye size={16} />}
                  </button>
                </div>
              </div>

              {registering && (
                <div className="field">
                  <label htmlFor="auth-role">Bạn là</label>
                  <select
                    id="auth-role"
                    className="select"
                    name="role"
                    value={authRole}
                    onChange={(e) => setAuthRole(e.target.value)}
                  >
                    <option value="candidate">Ứng viên (tải CV & ứng tuyển)</option>
                    <option value="recruiter">Nhà tuyển dụng / HR (đăng tin & chấm CV bằng AI)</option>
                  </select>
                </div>
              )}

              <button type="submit" className="btn btn-primary" style={{ width: '100%', minHeight: 44, marginTop: 4 }}>
                {registering ? 'Đồng ý & Tạo tài khoản' : 'Đăng nhập'}
              </button>
            </form>

            {googleConfig?.enabled && (
              <>
                <div className="auth-divider">
                  <span>hoặc</span>
                </div>
                <button
                  type="button"
                  className="btn-google"
                  disabled={googleRedirecting}
                  onClick={handleGoogleAuth}
                >
                  <IconGoogle size={18} />
                  <span>{googleRedirecting ? 'Đang chuyển hướng đến Google…' : 'Tiếp tục với Google'}</span>
                </button>
              </>
            )}
          </section>
        </main>
      ) : session?.role === 'admin' ? (
        <main className="li-shell-wide">
          <AdminConsole api={api} tab={tab} notify={notify} />
        </main>
      ) : session?.role === 'recruiter' && tab === 'applications' ? (
        <main className="li-shell-wide">
          <div className="page-header">
            <div>
              <h2>Hồ sơ ứng tuyển & Phân tích AI</h2>
              <p>Chọn hồ sơ bên trái để kiểm tra độ phù hợp có trích dẫn từ CV và đưa ra quyết định xét duyệt.</p>
            </div>
            <button type="button" className="btn btn-secondary btn-sm" onClick={refresh}>
              <IconRefresh size={14} /> Làm mới
            </button>
          </div>

          {applications.length ? (
            <div className="workbench">
              <div className="app-list" role="listbox" aria-label="Danh sách hồ sơ">
                {applications.map((a) => (
                  <button
                    key={a.id}
                    type="button"
                    role="option"
                    aria-selected={selectedApp?.id === a.id}
                    className={`app-list-item ${selectedApp?.id === a.id ? 'selected' : ''}`}
                    onClick={() => setSelectedAppId(a.id)}
                  >
                    <div className="row-actions" style={{ justifyContent: 'space-between', width: '100%' }}>
                      <strong style={{ color: 'var(--ink-primary)' }}>{a.job}</strong>
                      <span className="mono muted">#{a.id}</span>
                    </div>
                    <span className="muted">{a.cv}</span>
                    <div>
                      <StatusBadge value={a.status} />
                    </div>
                  </button>
                ))}
              </div>

              {selectedApp && <ReviewPanel api={api} application={selectedApp} refresh={refresh} notify={notify} />}
            </div>
          ) : (
            <div className="empty-state">Chưa có ứng viên nào nộp hồ sơ vào các tin tuyển dụng của tổ chức bạn.</div>
          )}
        </main>
      ) : (
        /* ============== LINKEDIN 3-COLUMN FEED SHELL ============== */
        <div className="li-shell">
          {/* LEFT RAIL: Profile / Identity Card */}
          <aside className="li-stack">
            <div className="li-card">
              <div className="profile-banner" />
              <div className="profile-body">
                {session ? (
                  <UserAvatar name={displayName} avatarUrl={avatarUrl} className="avatar" />
                ) : (
                  <div className="avatar">TB</div>
                )}
                {session ? (
                  <>
                    <h2 className="profile-name">{displayName}</h2>
                    <p className="profile-sub">{roleLabel}</p>
                    {profile?.profile_summary && <p className="profile-sub" style={{ marginTop: 6 }}>{profile.profile_summary}</p>}
                  </>
                ) : (
                  <>
                    <h2 className="profile-name">Chào mừng đến TalentBridge</h2>
                    <p className="profile-sub">Kết nối ứng viên và nhà tuyển dụng bằng trích dẫn CV minh bạch.</p>
                    <div className="form-stack" style={{ marginTop: 14, gap: 8 }}>
                      <button type="button" className="btn btn-primary btn-sm" onClick={() => openAuth('login')}>
                        Đăng nhập
                      </button>
                      <button type="button" className="btn btn-outline btn-sm" onClick={() => openAuth('register')}>
                        Tạo tài khoản mới
                      </button>
                    </div>
                  </>
                )}
              </div>

              {session?.role === 'candidate' && (
                <>
                  <div className="profile-stats">
                    <button type="button" className="profile-stat-row" onClick={() => setTab('cvs')}>
                      <span>CV đang lưu trữ</span>
                      <strong>{cvs.length}</strong>
                    </button>
                    <button type="button" className="profile-stat-row" onClick={() => setTab('applications')}>
                      <span>Hồ sơ đã nộp</span>
                      <strong>{applications.length}</strong>
                    </button>
                    <button type="button" className="profile-stat-row" onClick={() => setTab('notifications')}>
                      <span>Thông báo từ HR</span>
                      <strong>{unreadNotifications > 0 ? `${unreadNotifications} mới` : notifications.length}</strong>
                    </button>
                  </div>
                  <div className="profile-links">
                    <button type="button" className="profile-link-btn" onClick={() => setTab('cvs')}>
                      <IconUpload size={15} /> Tải lên CV mới
                    </button>
                    <button type="button" className="profile-link-btn" onClick={() => setTab('profile')}>
                      <IconUser size={15} /> Cập nhật hồ sơ
                    </button>
                  </div>
                </>
              )}

              {session?.role === 'recruiter' && (
                <>
                  <div className="profile-stats">
                    <button type="button" className="profile-stat-row" onClick={() => setTab('feed')}>
                      <span>{profile?.org_id ? 'Tin tuyển dụng tổ chức' : 'Tin tuyển dụng của bạn'}</span>
                      <strong>{orgJobCount}</strong>
                    </button>
                    <button type="button" className="profile-stat-row" onClick={() => setTab('applications')}>
                      <span>Hồ sơ chờ xét duyệt</span>
                      <strong>{applications.length}</strong>
                    </button>
                  </div>
                  <div className="profile-links">
                    <button
                      type="button"
                      className="profile-link-btn"
                      onClick={() => {
                        setTab('feed');
                        setShowJobComposer(true);
                      }}
                    >
                      <IconBriefcase size={15} /> Đăng tin tuyển dụng mới
                    </button>
                    <button type="button" className="profile-link-btn" onClick={() => setTab('applications')}>
                      <IconSparkles size={15} /> Mở bàn xét duyệt AI
                    </button>
                  </div>
                </>
              )}
            </div>
          </aside>

          {/* CENTER COLUMN: Feed / CVs / Applications / Profile */}
          <main className="li-stack">
            {/* FEED TAB (Public, Candidate, Recruiter) */}
            {tab === 'feed' && (
              <>
                {/* LinkedIn Composer Box */}
                {session?.role === 'candidate' && (
                  <div className="li-card li-card-pad">
                    <div className="composer-row">
                      <UserAvatar name={displayName} avatarUrl={avatarUrl} className="avatar-sm" />
                      <button type="button" className="composer-trigger" onClick={() => setTab('cvs')}>
                        {cvs.length
                          ? 'Tải thêm phiên bản CV mới (PDF hoặc DOCX)...'
                          : 'Bắt đầu bằng cách tải CV PDF/DOCX của bạn lên...'}
                      </button>
                    </div>
                    <div className="composer-actions">
                      <button type="button" className="btn btn-ghost btn-sm" onClick={() => setTab('cvs')}>
                        <IconUpload size={16} /> Tải CV lên
                      </button>
                      <button type="button" className="btn btn-ghost btn-sm" onClick={() => setTab('applications')}>
                        <IconCheck size={16} /> Theo dõi hồ sơ ({applications.length})
                      </button>
                      <button type="button" className="btn btn-ghost btn-sm" onClick={() => setTab('profile')}>
                        <IconUser size={16} /> Hồ sơ cá nhân
                      </button>
                    </div>
                  </div>
                )}

                {session?.role === 'recruiter' && (
                  <div className="li-card li-card-pad">
                    <div className="composer-row">
                      <UserAvatar name={displayName} avatarUrl={avatarUrl} className="avatar-sm" />
                      <button
                        type="button"
                        className="composer-trigger"
                        onClick={() => setShowJobComposer(!showJobComposer)}
                      >
                        {showJobComposer ? 'Đóng khung đăng tin tuyển dụng' : 'Đăng một tin tuyển dụng mới cho tổ chức của bạn...'}
                      </button>
                    </div>

                    {showJobComposer && (
                      <form
                        className="form-stack"
                        style={{ marginTop: 16, paddingTop: 14, borderTop: '1px solid var(--border-card)' }}
                        onSubmit={(e) =>
                          handleFormSubmit(e, async (f) => {
                            const cleaned = sanitizeCriteria(previewCriteria);
                            await api('/jobs', {
                              method: 'POST',
                              body: JSON.stringify({
                                title: f.get('title'),
                                description: f.get('description'),
                                status: draftStatus,
                                criteria: cleaned.length ? cleaned : undefined,
                              }),
                            });
                            setDraftDesc('');
                            setDraftStatus('open');
                            setPreviewCriteria([]);
                            setShowJobComposer(false);
                            notify('Đã đăng tin tuyển dụng thành công.');
                          })
                        }
                      >
                        <div className="form-grid">
                          <div className="field">
                            <label htmlFor="job-title">Tên vị trí tuyển dụng</label>
                            <input id="job-title" className="input" name="title" placeholder="Ví dụ: Kỹ sư Backend Python / FastAPI" required />
                          </div>
                          <div className="field">
                            <label htmlFor="job-status">Trạng thái tin tuyển dụng</label>
                            <select
                              id="job-status"
                              className="select"
                              name="status"
                              value={draftStatus}
                              onChange={(e) => setDraftStatus(e.target.value)}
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
                          <label htmlFor="job-desc">Yêu cầu công việc (viết mỗi tiêu chí trên 1 dòng)</label>
                          <textarea
                            id="job-desc"
                            className="textarea"
                            name="description"
                            value={draftDesc}
                            onChange={(e) => setDraftDesc(e.target.value)}
                            placeholder={'- Thành thạo Python và FastAPI\n- 2+ năm kinh nghiệm PostgreSQL\n- Ưu tiên biết Docker'}
                            required
                          />
                        </div>

                        <CriteriaEditor
                          criteria={previewCriteria}
                          onChange={setPreviewCriteria}
                          onNormalize={handleNormalizePreview}
                          normalizing={normalizingDraft}
                        />

                        <div className="row-actions">
                          <button type="submit" className="btn btn-primary btn-sm">
                            Đăng tin ngay
                          </button>
                        </div>
                      </form>
                    )}
                  </div>
                )}

                {/* Feed Stream */}
                {(session?.role === 'recruiter' ? myJobs : filteredJobs).length ? (
                  (session?.role === 'recruiter' ? myJobs : filteredJobs).map((job) => (
                    <JobFeedCard
                      key={job.id}
                      job={job}
                      session={session}
                      canManage={canManageJob(job, session, profile)}
                      cvs={cvs}
                      isApplied={appliedJobIds.has(job.id)}
                      onApply={applyJob}
                      onViewApplications={() => setTab('applications')}
                      onOpenAuth={openAuth}
                      api={api}
                      refresh={refresh}
                      notify={notify}
                    />
                  ))
                ) : (
                  <div className="empty-state">Không tìm thấy vị trí tuyển dụng nào phù hợp với từ khóa hiện tại.</div>
                )}
              </>
            )}

            {/* CANDIDATE: CVS */}
            {session?.role === 'candidate' && tab === 'cvs' && (
              <>
                <div className="li-card li-card-pad">
                  <div className="row-actions" style={{ justifyContent: 'space-between', marginBottom: 12 }}>
                    <div>
                      <h2 style={{ margin: 0, fontSize: 19 }}>Kho CV của bạn</h2>
                      <p className="muted" style={{ margin: '3px 0 0' }}>
                        Email, số điện thoại và số CCCD trong CV được ẩn tự động trước khi lập chỉ mục AI. Hỗ trợ tải nhiều tệp cùng lúc.
                      </p>
                    </div>
                    <button type="button" className="btn btn-secondary btn-sm" onClick={refresh}>
                      <IconRefresh size={14} /> Cập nhật
                    </button>
                  </div>

                  <form onSubmit={handleCvBatchUpload}>
                    <div className="upload-box">
                      <div className="field" style={{ flex: 1 }}>
                        <label htmlFor="cv-file">Chọn một hoặc nhiều tệp CV (PDF hoặc DOCX, tối đa 2 MB / tệp)</label>
                        <input
                          ref={cvInputRef}
                          id="cv-file"
                          className="input"
                          type="file"
                          name="file"
                          accept=".pdf,.docx"
                          multiple
                          required
                          disabled={uploadingBatch}
                        />
                      </div>
                      <button type="submit" className="btn btn-primary btn-sm" disabled={uploadingBatch}>
                        <IconUpload size={15} />
                        {uploadingBatch ? 'Đang tải lên…' : 'Tải CV lên'}
                      </button>
                    </div>
                  </form>

                  {uploadBatch && (
                    <div className="batch-progress" aria-live="polite">
                      <div className="row-actions" style={{ justifyContent: 'space-between', marginBottom: 6 }}>
                        <strong style={{ fontSize: 13 }}>
                          Tiến độ tải lên: {uploadBatch.completed + uploadBatch.failed} / {uploadBatch.total} tệp
                          {uploadBatch.failed > 0 ? ` (${uploadBatch.failed} lỗi)` : ''}
                        </strong>
                        {!uploadingBatch && (
                          <button type="button" className="btn btn-ghost btn-sm" onClick={() => setUploadBatch(null)}>
                            Ẩn
                          </button>
                        )}
                      </div>
                      <div className="progress-track" role="progressbar" aria-valuenow={uploadBatch.completed + uploadBatch.failed} aria-valuemin={0} aria-valuemax={uploadBatch.total}>
                        <div
                          className="progress-fill"
                          style={{
                            width: `${Math.round(((uploadBatch.completed + uploadBatch.failed) / Math.max(1, uploadBatch.total)) * 100)}%`,
                          }}
                        />
                      </div>
                      <ul className="batch-file-list">
                        {uploadBatch.items.map((item) => (
                          <li className="batch-file-item" key={item.key}>
                            <span className="batch-file-name">{item.name}</span>
                            {item.status === 'pending' && <span className="badge">Đang chờ</span>}
                            {item.status === 'uploading' && <span className="badge badge-info">Đang tải…</span>}
                            {item.status === 'done' && (
                              <span className="badge badge-ok mono">
                                Đã nhận · v{item.versionNo}
                                {item.jobId ? ` · #${item.jobId}` : ''}
                              </span>
                            )}
                            {item.status === 'error' && (
                              <span className="badge badge-err" title={item.message}>
                                Lỗi: {item.message}
                              </span>
                            )}
                          </li>
                        ))}
                      </ul>
                    </div>
                  )}

                  {hasPendingCvs && (
                    <div className="poll-indicator" role="status">
                      <span className="poll-dot" aria-hidden="true" />
                      <span>Đang tự động cập nhật trạng thái trích xuất & lập chỉ mục mỗi 4 giây…</span>
                    </div>
                  )}
                </div>

                {cvs.length ? (
                  cvs.map((cv) => (
                    <CvCard
                      key={cv.id}
                      cv={cv}
                      jobDetails={jobDetails}
                      api={api}
                      refresh={refresh}
                      notify={notify}
                    />
                  ))
                ) : (
                  <div className="empty-state">Bạn chưa có CV nào. Hãy tải tệp PDF hoặc DOCX ở trên để bắt đầu ứng tuyển.</div>
                )}
              </>
            )}

            {/* CANDIDATE: APPLICATIONS */}
            {session?.role === 'candidate' && tab === 'applications' && (
              <>
                <div className="li-card li-card-pad">
                  <div className="row-actions" style={{ justifyContent: 'space-between' }}>
                    <div>
                      <h2 style={{ margin: 0, fontSize: 19 }}>Hồ sơ đã nộp</h2>
                      <p className="muted" style={{ margin: '3px 0 0' }}>
                        Theo dõi phản hồi của nhà tuyển dụng hoặc rút hồ sơ bất kỳ lúc nào.
                      </p>
                    </div>
                    <button type="button" className="btn btn-secondary btn-sm" onClick={refresh}>
                      <IconRefresh size={14} /> Làm mới
                    </button>
                  </div>
                </div>

                {applications.length ? (
                  applications.map((a) => (
                    <article className="li-card li-card-pad" key={a.id}>
                      <div className="row-actions" style={{ justifyContent: 'space-between', alignItems: 'flex-start' }}>
                        <div>
                          <h3 style={{ margin: 0, fontSize: 16.5, color: 'var(--accent)' }}>{a.job}</h3>
                          <p className="muted" style={{ margin: '4px 0 0' }}>
                            CV đã nộp: <strong>{a.cv}</strong>
                          </p>
                        </div>
                        <div className="row-actions">
                          {a.unread_notifications > 0 && (
                            <button
                              type="button"
                              className="badge badge-info"
                              style={{ cursor: 'pointer' }}
                              onClick={() => setTab('notifications')}
                              title="Nhấn để xem thông báo mới từ nhà tuyển dụng"
                            >
                              <IconBell size={12} /> {a.unread_notifications} thông báo mới
                            </button>
                          )}
                          <StatusBadge value={a.status} />
                          {(a.revoked || a.status === 'withdrawn') && !appliedJobIds.has(a.job_id) && (
                            <button
                              type="button"
                              className="btn btn-outline btn-sm"
                              onClick={() => setTab('feed')}
                            >
                              Ứng tuyển lại
                            </button>
                          )}
                          {!a.revoked && a.status !== 'withdrawn' && (
                            <button
                              type="button"
                              className="btn btn-danger btn-sm"
                              onClick={async () => {
                                try {
                                  await api(`/applications/${a.id}/withdraw`, { method: 'POST' });
                                  await refresh();
                                  notify('Đã rút hồ sơ và thu hồi quyền truy cập của HR.');
                                } catch (err) {
                                  notify(err.message);
                                }
                              }}
                            >
                              Rút hồ sơ
                            </button>
                          )}
                        </div>
                      </div>
                      {a.latest_note && (
                        <div className="hr-note-box">
                          <strong>Phản hồi mới nhất từ HR:</strong> {a.latest_note}
                        </div>
                      )}
                      <CandidateHistory api={api} id={a.id} />
                    </article>
                  ))
                ) : (
                  <div className="empty-state">Bạn chưa ứng tuyển vị trí nào. Hãy quay lại Bảng tin để chọn việc làm phù hợp.</div>
                )}
              </>
            )}

            {/* CANDIDATE: NOTIFICATIONS */}
            {session?.role === 'candidate' && tab === 'notifications' && (
              <>
                <div className="li-card li-card-pad">
                  <div className="row-actions" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 10 }}>
                    <div>
                      <h2 style={{ margin: 0, fontSize: 19 }}>Thông báo từ Nhà tuyển dụng</h2>
                      <p className="muted" style={{ margin: '3px 0 0' }}>
                        Nhận cập nhật trạng thái hồ sơ, lời mời phỏng vấn và phản hồi trực tiếp từ HR.
                      </p>
                    </div>
                    <div className="row-actions">
                      <button
                        type="button"
                        className={`btn btn-sm ${notifFilter === 'all' ? 'btn-primary' : 'btn-secondary'}`}
                        onClick={() => setNotifFilter('all')}
                      >
                        Tất cả ({notifications.length})
                      </button>
                      <button
                        type="button"
                        className={`btn btn-sm ${notifFilter === 'unread' ? 'btn-primary' : 'btn-secondary'}`}
                        onClick={() => setNotifFilter('unread')}
                      >
                        Chưa đọc ({unreadNotifications})
                      </button>
                      {unreadNotifications > 0 && (
                        <button type="button" className="btn btn-outline btn-sm" onClick={markAllNotificationsRead}>
                          <IconCheck size={14} /> Đánh dấu tất cả đã đọc
                        </button>
                      )}
                      <button type="button" className="btn btn-secondary btn-sm" onClick={refresh}>
                        <IconRefresh size={14} /> Làm mới
                      </button>
                    </div>
                  </div>
                </div>

                {(() => {
                  const visibleNotifs =
                    notifFilter === 'unread' ? notifications.filter((n) => !n.is_read) : notifications;
                  if (!visibleNotifs.length) {
                    return (
                      <div className="empty-state">
                        {notifFilter === 'unread'
                          ? 'Bạn đã đọc hết tất cả thông báo từ nhà tuyển dụng.'
                          : 'Chưa có thông báo nào từ nhà tuyển dụng.'}
                      </div>
                    );
                  }
                  return visibleNotifs.map((n) => (
                    <article
                      className={`li-card li-card-pad notif-card ${n.is_read ? '' : 'unread'}`}
                      key={n.id}
                    >
                      <div className="row-actions" style={{ justifyContent: 'space-between', alignItems: 'flex-start' }}>
                        <div className="row-actions" style={{ gap: 8 }}>
                          {!n.is_read && <span className="notif-dot" aria-label="Chưa đọc" />}
                          <NotificationKindBadge kind={n.kind} />
                          {n.status && <StatusBadge value={n.status} />}
                        </div>
                        <span className="muted">{new Date(n.created_at).toLocaleString('vi-VN')}</span>
                      </div>

                      <h3 style={{ margin: '8px 0 4px', fontSize: 16, color: 'var(--ink-primary)' }}>{n.title}</h3>
                      {n.message && <p style={{ margin: '0 0 8px', lineHeight: 1.5 }}>{n.message}</p>}

                      <div className="row-actions" style={{ justifyContent: 'space-between', marginTop: 10 }}>
                        <span className="muted" style={{ fontSize: 12.5 }}>
                          {n.job_title ? `Vị trí: ${n.job_title}` : ''}
                          {n.org_name ? ` · ${n.org_name}` : ''}
                          {n.sender_name ? ` · Từ: ${n.sender_name}` : ''}
                        </span>
                        <div className="row-actions">
                          {!n.is_read && (
                            <button
                              type="button"
                              className="btn btn-secondary btn-sm"
                              onClick={() => markNotificationRead(n.id)}
                            >
                              <IconCheck size={14} /> Đánh dấu đã đọc
                            </button>
                          )}
                          {n.application_id && (
                            <button
                              type="button"
                              className="btn btn-outline btn-sm"
                              onClick={async () => {
                                if (!n.is_read) {
                                  await markNotificationRead(n.id);
                                }
                                setTab('applications');
                              }}
                            >
                              Xem hồ sơ đã nộp
                            </button>
                          )}
                        </div>
                      </div>
                    </article>
                  ));
                })()}
              </>
            )}

            {/* PROFILE TAB */}
            {session && tab === 'profile' && profile && (
              <form
                className="li-card li-card-pad form-stack"
                onSubmit={(e) =>
                  handleFormSubmit(e, async (f) => {
                    const payload = Object.fromEntries(f);
                    if (!payload.phone) delete payload.phone;
                    const updated = await api('/me', { method: 'PUT', body: JSON.stringify(payload) });
                    const next = {
                      ...session,
                      name: updated.name,
                      avatar_url: updated.avatar_url ?? session.avatar_url,
                    };
                    sessionStorage.setItem('session', JSON.stringify(next));
                    setSession(next);
                    notify('Đã lưu hồ sơ cá nhân.');
                  })
                }
              >
                <h2 style={{ margin: 0, fontSize: 19 }}>Cài đặt hồ sơ cá nhân</h2>
                <div className="field">
                  <label htmlFor="prof-email">Email tài khoản</label>
                  <input id="prof-email" className="input" value={profile.email} disabled />
                </div>
                <div className="field">
                  <label htmlFor="prof-name">Họ và tên</label>
                  <input id="prof-name" className="input" name="name" defaultValue={profile.name} required />
                </div>
                <div className="field">
                  <label htmlFor="prof-phone">Số điện thoại liên hệ</label>
                  <input
                    id="prof-phone"
                    className="input"
                    name="phone"
                    placeholder={profile.phone_masked ? `Hiện tại: ${profile.phone_masked} (nhập mới để đổi)` : 'Nhập số điện thoại (tùy chọn)'}
                  />
                  <span className="field-hint">Số điện thoại được ẩn mặc định và chỉ hiện khi bạn cho phép hồ sơ ứng tuyển.</span>
                </div>
                <div className="field">
                  <label htmlFor="prof-summary">Giới thiệu bản thân</label>
                  <textarea
                    id="prof-summary"
                    className="textarea"
                    name="profile_summary"
                    defaultValue={profile.profile_summary || ''}
                    placeholder="Kinh nghiệm nổi bật và định hướng nghề nghiệp của bạn"
                  />
                </div>
                <div>
                  <button type="submit" className="btn btn-primary btn-sm">
                    Lưu thay đổi
                  </button>
                </div>
              </form>
            )}
          </main>

          {/* RIGHT RAIL: LinkedIn-Style Insights / Safety Card */}
          <aside className="li-right-rail li-stack">
            <div className="li-card li-card-pad">
              <h3 className="news-title">
                <span>TalentBridge Tin nổi bật</span>
                <IconSparkles size={16} />
              </h3>
              <ul className="news-list">
                <li className="news-item">
                  <strong>{jobs.length} vị trí công nghệ đang tuyển</strong>
                  <span>Cập nhật liên tục từ các doanh nghiệp đối tác</span>
                </li>
                <li className="news-item">
                  <strong>Phân tích CV bằng AI có trích dẫn</strong>
                  <span>Mọi nhận định đính kèm đúng câu gốc và số trang</span>
                </li>
                <li className="news-item">
                  <strong>Bảo vệ dữ liệu cá nhân (PII)</strong>
                  <span>Tự động ẩn email, SĐT và CCCD trước khi lập chỉ mục</span>
                </li>
                <li className="news-item">
                  <strong>Quyền kiểm soát thuộc về bạn</strong>
                  <span>Rút hồ sơ hoặc xóa CV để thu hồi quyền xem ngay lập tức</span>
                </li>
              </ul>
            </div>

            <div className="li-card li-card-pad" style={{ fontSize: 12.5, color: 'var(--ink-muted)' }}>
              <div className="row-actions" style={{ marginBottom: 6 }}>
                <IconShield size={15} />
                <strong style={{ color: 'var(--ink-secondary)' }}>Bảo mật đa lớp nhóm G3</strong>
              </div>
              Dịch vụ AI được cô lập hoàn toàn khỏi cơ sở dữ liệu nghiệp vụ và không bao giờ tự động tuyển hoặc từ chối ứng viên.
            </div>
          </aside>
        </div>
      )}

      {toast && (
        <div className="toast" role="status" aria-live="polite">
          <span>{toast}</span>
          <button type="button" className="toast-close" onClick={() => setToast('')}>
            Đóng
          </button>
        </div>
      )}
    </>
  );
}

createRoot(document.getElementById('root')).render(<App />);

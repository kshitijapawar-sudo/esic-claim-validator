import { useState, useEffect, useRef, useCallback } from 'react';
import './App.css';

const API = 'http://localhost:8000';
const DOCTOR_REVIEW_PCT = 20;

// ── Utility helpers ──────────────────────────────────────────────────────────

function fmtIST(iso) {
  if (!iso) return '—';
  const d = new Date(iso);
  if (isNaN(d)) return iso;
  return d.toLocaleString('en-IN', { timeZone: 'Asia/Kolkata', hour12: false })
    .replace(',', '');
}

function fmtDuration(seconds) {
  if (seconds == null) return '—';
  const s = Math.round(Number(seconds));
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  const rem = s % 60;
  return rem > 0 ? `${m}m ${rem}s` : `${m}m`;
}

function money(v) {
  if (v == null) return '—';
  return 'Rs ' + Number(v).toLocaleString('en-IN', { maximumFractionDigits: 0 });
}

function moneyDecimal(v) {
  if (v == null) return '—';
  return 'Rs ' + Number(v).toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

function deductionPct(claimed, deducted) {
  const c = Number(claimed) || 0;
  const d = Number(deducted) || 0;
  if (c <= 0) return null;
  return Math.round((d / c) * 100 * 10) / 10;
}

function doctorReviewTriggered(claimed, deducted) {
  const c = Number(claimed) || 0;
  const d = Number(deducted) || 0;
  return c > 0 && (d / c) * 100 > DOCTOR_REVIEW_PCT;
}

function verdictLabel(v, claimed, deducted) {
  if (!v) return '—';
  if (v === 'ACCEPTED_WITH_DEDUCTION' || v === 'Accepted with Deduction') {
    return doctorReviewTriggered(claimed, deducted)
      ? "Doctor's Review Required"
      : 'Accepted with Deduction';
  }
  if (v === 'NEEDS_INFO_FROM_HOSPITAL' || v === 'NEEDS INFO FROM HOSPITAL') return 'Need More Information from Hospital';
  if (v === 'FULLY_ACCEPTED' || v === 'Accepted') return 'Accepted';
  return String(v).replace(/_/g, ' ');
}

function verdictClass(v, claimed, deducted) {
  const vUp = String(v || '').toUpperCase();
  if (vUp.includes('ACCEPTED_WITH_DEDUCTION') || vUp.includes('ACCEPTED WITH DEDUCTION') || vUp === 'ACCEPTED WITH DEDUCTION') {
    return doctorReviewTriggered(claimed, deducted) ? 'verdict-review' : 'verdict-ok';
  }
  if (vUp.includes('FULLY_ACCEPTED') || vUp === 'ACCEPTED') return 'verdict-ok';
  if (vUp.includes('NEEDS_INFO') || vUp.includes('NEEDS INFO')) return 'verdict-info';
  if (vUp.includes('DOCTOR') || vUp.includes('REVIEW')) return 'verdict-review';
  return 'verdict-info';
}

function apiHeaders(user) {
  return { 'Content-Type': 'application/json', 'x-user': user?.username || 'admin' };
}

// ── App root ─────────────────────────────────────────────────────────────────

export default function App() {
  const [user, setUser] = useState(() => {
    try { return JSON.parse(sessionStorage.getItem('esic_user')) || null; } catch { return null; }
  });
  const [page, setPage] = useState('upload');
  const [verdictId, setVerdictId] = useState(null);
  const [flash, setFlash] = useState(null);


  function login(u) {
    sessionStorage.setItem('esic_user', JSON.stringify(u));
    setUser(u);
    setPage('upload');
  }
  function logout() {
    sessionStorage.removeItem('esic_user');
    setUser(null);
    setPage('upload');
  }
  function navigate(p, vid) {
    setVerdictId(vid || null);
    setPage(p);
    window.scrollTo(0, 0);
  }

  function showFlash(msg, type = 'ok') {
    setFlash({ msg, type });
    setTimeout(() => setFlash(null), 5000);
  }

  if (!user) return <LoginPage onLogin={login} />;

  return (
    <div style={{ display: 'flex', flexDirection: 'column', minHeight: '100vh' }}>
      <Nav user={user} page={page} navigate={navigate} logout={logout} />
      <main className="content">
        {flash && <div className={`flash flash-${flash.type}`}>{flash.msg}</div>}
        {page === 'upload'   && <UploadPage   user={user} navigate={navigate} showFlash={showFlash} />}
        {page === 'batch'    && <BatchPage    user={user} navigate={navigate} showFlash={showFlash} />}
        {page === 'running'  && <RunningPage  user={user} navigate={navigate} />}
        {page === 'history'  && <HistoryPage  user={user} navigate={navigate} showFlash={showFlash} />}
        {page === 'rules'    && <RulesPage    user={user} showFlash={showFlash} />}
        {page === 'verdict'  && <VerdictPage  user={user} vid={verdictId} navigate={navigate} />}
        {page === 'users'    && <UsersPage    user={user} showFlash={showFlash} />}
        {page === 'audit'    && <AuditPage    user={user} />}
      </main>
      <footer className="footer">
        ESIC Claim Validation System &middot;&nbsp;
        <strong>Rule-Based, Zero Hallucination</strong> &middot;&nbsp;
        All decisions strictly follow ESIC / CGHS / NPPA guidelines &middot;&nbsp;
        &copy; {new Date().getFullYear()}
      </footer>
    </div>
  );
}

// ── Navigation ────────────────────────────────────────────────────────────────

function Nav({ user, page, navigate, logout }) {
  return (
    <header className="nav">
      <div className="nav-brand">
        <span className="nav-shield">&#9876;</span>
        <span className="nav-title">ESIC Claim Validator</span>
      </div>
      <nav className="nav-links">
        <a className={page === 'upload'  ? 'active' : ''} onClick={() => navigate('upload')}>Upload Claim</a>
        <a className={page === 'batch'   ? 'active' : ''} onClick={() => navigate('batch')}>Batch Process</a>
        <a className={page === 'running' ? 'active' : ''} onClick={() => navigate('running')}>Running</a>
        <a className={page === 'history' ? 'active' : ''} onClick={() => navigate('history')}>History</a>
        <a className={page === 'rules'   ? 'active' : ''} onClick={() => navigate('rules')}>Rules &amp; Rates</a>
        {user.role === 'admin' && <>
          <a className={`admin${page === 'users' ? ' active' : ''}`} onClick={() => navigate('users')}>Users</a>
          <a className={`admin${page === 'audit' ? ' active' : ''}`} onClick={() => navigate('audit')}>Audit</a>
        </>}
      </nav>
      <div className="nav-user">
        <span className="nav-username">{user.username}</span>
        <span className={`nav-role role-${user.role}`}>{user.role}</span>
        <button className="nav-logout" onClick={logout}>Logout</button>
      </div>
    </header>
  );
}

// ── Login Page ────────────────────────────────────────────────────────────────

function LoginPage({ onLogin }) {
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);

  async function handleSubmit(e) {
    e.preventDefault();
    setLoading(true);
    setError('');
    try {
      // Try admin first, then operator
      for (const role of ['admin', 'operator']) {
        const res = await fetch(`${API}/api/auth/login`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ username, password, role })
        });
        if (res.ok) {
          const data = await res.json();
          onLogin({ username: data.username, role: data.role });
          return;
        }
      }
      setError('Invalid username or password.');
    } catch {
      setError('Connection error. Is the backend running?');
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="login-wrap">
      <div className="login-card">
        <div className="login-brand">
          <div className="login-shield">&#9876;</div>
          <h1>ESIC Claim Validator</h1>
          <p>Rule-Based, Zero Hallucination</p>
        </div>
        {error && <div className="flash flash-error">{error}</div>}
        <form className="login-form" onSubmit={handleSubmit} autoComplete="off">
          <label>
            <span>Username</span>
            <input type="text" value={username} onChange={e => setUsername(e.target.value)} required autoFocus />
          </label>
          <label>
            <span>Password</span>
            <input type="password" value={password} onChange={e => setPassword(e.target.value)} required />
          </label>
          <button type="submit" disabled={loading}>{loading ? 'Signing in…' : 'Sign in'}</button>
        </form>
        <p className="login-help">
          Use your assigned <strong>admin</strong> or <strong>operator</strong> credentials.<br />
          Forgot your password? Contact the system administrator.
        </p>
      </div>
    </div>
  );
}

// ── Upload Claim Page ─────────────────────────────────────────────────────────

function UploadPage({ user, navigate, showFlash }) {
  const [dragging, setDragging] = useState(false);
  const [chosen, setChosen] = useState(null);
  const [submitting, setSubmitting] = useState(false);
  const inputRef = useRef();
  const [system, setSystem] = useState({ active_count: 0, single_count: 0, batch_count: 0 });
  const [recent, setRecent] = useState([]);
  const [perPage, setPerPage] = useState(10);
  const [page, setPage] = useState(1);
  const [totalRows, setTotalRows] = useState(0);

  const PAGE_OPTIONS = [10, 25, 50];

  async function loadData() {
    try {
      const [histRes, jobsRes] = await Promise.all([
        fetch(`${API}/api/history?page=${page}&per_page=${perPage}`),
        fetch(`${API}/api/jobs/active`)
      ]);
      if (histRes.ok) {
        const d = await histRes.json();
        setRecent(d.records || []);
        setTotalRows(d.total || 0);
      }
      if (jobsRes.ok) {
        const d = await jobsRes.json();
        const jobs = d.jobs || [];
        const activeJobs = jobs.filter(j => j.status === 'running' || j.status === 'queued' || j.status === 'cancel_requested');
        const singles = activeJobs.filter(j => j.kind === 'single');
        const batches = activeJobs.filter(j => j.kind === 'batch');
        setSystem({ active_count: activeJobs.length, single_count: singles.length, batch_count: batches.length });
      }
    } catch {}
  }

  useEffect(() => { loadData(); }, [page, perPage]);

  async function handleSubmit(e) {
    e.preventDefault();
    if (!chosen) return;
    setSubmitting(true);
    try {
      const fd = new FormData();
      fd.append('zipfile', chosen);
      const res = await fetch(`${API}/api/upload`, {
        method: 'POST',
        headers: { 'x-user': user.username },
        body: fd
      });
      if (res.ok) {
        const d = await res.json();
        showFlash('Claim submitted for validation.', 'ok');
        setChosen(null);
        if (inputRef.current) inputRef.current.value = '';
        loadData();
        navigate('running');
      } else {
        const err = await res.json().catch(() => ({}));
        showFlash(err.detail || 'Upload failed.', 'error');
      }
    } catch (ex) {
      showFlash('Upload error: ' + ex.message, 'error');
    } finally {
      setSubmitting(false);
    }
  }

  const nPages = Math.max(1, Math.ceil(totalRows / perPage));

  return (
    <>
      <div className="page-header">
        <h1>Upload Claim</h1>
        <p className="muted">Upload a single claim zip file. The system will unzip, filter
          personal documents, analyze the in-scope files, and produce a verdict.</p>
      </div>

      <div className="card upload-card">
        <form className="upload-form" onSubmit={handleSubmit}>
          <div
            className={`drop-zone${dragging ? ' drag' : ''}`}
            onDragEnter={e => { e.preventDefault(); setDragging(true); }}
            onDragOver={e => { e.preventDefault(); setDragging(true); }}
            onDragLeave={e => { e.preventDefault(); setDragging(false); }}
            onDrop={e => {
              e.preventDefault(); setDragging(false);
              if (e.dataTransfer.files[0]) setChosen(e.dataTransfer.files[0]);
            }}
          >
            <span className="drop-icon">&#8682;</span>
            <p><strong>Drop a .zip file here</strong> or click to choose</p>
            <p className="muted small">Each zip should contain one claim's documents
              (e.g. <code>460667_All_Documents.zip</code>).</p>
            <input
              ref={inputRef}
              type="file"
              accept=".zip"
              required
              onChange={e => setChosen(e.target.files[0] || null)}
            />
          </div>
          {chosen && (
            <div className="chosen-file muted">
              Selected: <strong>{chosen.name}</strong> ({(chosen.size / 1024 / 1024).toFixed(1)} MB)
            </div>
          )}
          <button type="submit" className="btn-primary" disabled={submitting || !chosen}>
            {submitting ? 'Submitting…' : 'Submit for Validation'}
          </button>
        </form>
      </div>

      <div className="card system-status">
        <h3>System Status</h3>
        <p>Active jobs: <strong>{system.active_count}</strong>
          {' '}(singles: {system.single_count}, batches: {system.batch_count}).</p>
        <p className="muted small">
          Queue rules: 1 running + 1 queued single allowed, OR 1 batch + up to 2 queued singles.
          A batch submission requires the system to be idle.
          {system.active_count > 0 && <> <a onClick={() => navigate('running')} style={{ cursor: 'pointer' }}>See running jobs →</a></>}
        </p>
      </div>

      <div className="page-header" style={{ marginTop: 32 }}>
        <h2 style={{ fontSize: 18, margin: 0 }}>Recently Validated Claims</h2>
        <p className="muted">Last {totalRows} of your most recent
          {user.role === 'admin' ? ' (all users)' : ''} validated claims.
          Click a verification ID to open its full verdict.</p>
      </div>

      <div className="card">
        <div className="recent-toolbar">
          <div className="per-page-form">
            <span className="muted small">Per page:</span>
            <select value={perPage} onChange={e => { setPerPage(Number(e.target.value)); setPage(1); }}>
              {PAGE_OPTIONS.map(o => <option key={o} value={o}>{o}</option>)}
            </select>
          </div>
          <div className="muted small">
            Showing {recent.length} of {totalRows}
            {nPages > 1 ? ` · page ${page} of ${nPages}` : ''}
          </div>
        </div>

        {recent.length > 0 ? (
          <>
            <table className="data-table">
              <thead>
                <tr>
                  <th>Submitted (IST)</th>
                  <th>Verification ID</th>
                  <th>Claim</th>
                  <th>Hospital</th>
                  <th>Verdict</th>
                  <th className="num">Claimed</th>
                  <th className="num">Approved</th>
                  <th className="num">Deducted</th>
                  <th>Time taken</th>
                  <th>By</th>
                </tr>
              </thead>
              <tbody>
                {recent.map(r => (
                  <tr key={r.verification_id}>
                    <td className="muted small">{fmtIST(r.submitted_at)}</td>
                    <td>
                      <a style={{ cursor: 'pointer' }} onClick={() => navigate('verdict', r.verification_id)}>
                        {r.verification_id}
                      </a>
                    </td>
                    <td><strong>{r.claim_id || r.claim_number}</strong></td>
                    <td>{r.hospital_name || '—'}</td>
                    <td>
                      <span className={`verdict-pill ${verdictClass(r.verdict, r.claimed_amount, r.deducted_amount)}`}>
                        {verdictLabel(r.verdict, r.claimed_amount, r.deducted_amount)}
                      </span>
                    </td>
                    <td className="num">{money(r.claimed_amount)}</td>
                    <td className="num">{money(r.approved_amount)}</td>
                    <td className="num deducted-val">{money(r.deducted_amount)}</td>
                    <td className="muted small">{fmtDuration(r.time_taken_s)}</td>
                    <td className="muted small">{r.submitted_by || user.username}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            {nPages > 1 && (
              <div className="pager">
                <button className="btn-link-small" disabled={page <= 1} onClick={() => setPage(p => p - 1)}>← Prev</button>
                <span className="muted small">Page {page} of {nPages}</span>
                <button className="btn-link-small" disabled={page >= nPages} onClick={() => setPage(p => p + 1)}>Next →</button>
              </div>
            )}
          </>
        ) : (
          <p className="muted">No claims validated yet.</p>
        )}
      </div>
    </>
  );
}

// ── Batch Process Page ────────────────────────────────────────────────────────

function BatchPage({ user, navigate, showFlash }) {
  const [dragging, setDragging] = useState(false);
  const [chosen, setChosen] = useState([]);
  const [submitting, setSubmitting] = useState(false);
  const [system, setSystem] = useState({ active_count: 0 });
  const [batches, setBatches] = useState([]);
  const [modalOpen, setModalOpen] = useState(false);
  const [modalTitle, setModalTitle] = useState('');
  const [modalClaims, setModalClaims] = useState(null);
  const inputRef = useRef();

  useEffect(() => {
    async function load() {
      try {
        const [batchRes, jobsRes] = await Promise.all([
          fetch(`${API}/api/batches`),
          fetch(`${API}/api/jobs/active`)
        ]);
        if (batchRes.ok) {
          const d = await batchRes.json();
          setBatches(d.records || d.batches || []);
        }
        if (jobsRes.ok) {
          const d = await jobsRes.json();
          const activeJobs = (d.jobs || []).filter(j => j.status === 'running' || j.status === 'queued' || j.status === 'cancel_requested');
          setSystem({ active_count: activeJobs.length });
        }
      } catch {}
    }
    load();
  }, []);

  async function handleSubmit(e) {
    e.preventDefault();
    if (!chosen.length) return;
    setSubmitting(true);
    try {
      const fd = new FormData();
      chosen.forEach(f => fd.append('zipfiles', f));
      const res = await fetch(`${API}/api/batch`, {
        method: 'POST',
        headers: { 'x-user': user.username },
        body: fd
      });
      if (res.ok) {
        showFlash('Batch submitted for validation.', 'ok');
        setChosen([]);
        if (inputRef.current) inputRef.current.value = '';
        navigate('running');
      } else {
        const err = await res.json().catch(() => ({}));
        showFlash(err.detail || 'Batch upload failed.', 'error');
      }
    } catch (ex) {
      showFlash('Error: ' + ex.message, 'error');
    } finally {
      setSubmitting(false);
    }
  }

  async function openModal(batchId, seq) {
    setModalTitle(`Batch #${seq || batchId} — claims`);
    setModalClaims(null);
    setModalOpen(true);
    try {
      const res = await fetch(`${API}/api/batches/${batchId}/claims`);
      if (res.ok) {
        const d = await res.json();
        setModalClaims(d.claims || []);
      } else {
        setModalClaims([]);
      }
    } catch { setModalClaims([]); }
  }

  return (
    <>
      <div className="page-header">
        <h1>Batch Process</h1>
        <p className="muted">Upload multiple claim zips at once. They will be processed
          sequentially. A batch can only start when the system is idle.
          Maximum 100 claim files per batch.</p>
      </div>

      {system.active_count > 0 && (
        <div className="flash flash-error">
          System is busy ({system.active_count} active job{system.active_count !== 1 ? 's' : ''}).
          Batch submissions require an empty system.{' '}
          <a style={{ cursor: 'pointer' }} onClick={() => navigate('running')}>See running jobs →</a>
        </div>
      )}

      <div className="card upload-card">
        <form className="upload-form" onSubmit={handleSubmit}>
          <div
            className={`drop-zone${dragging ? ' drag' : ''}`}
            onDragEnter={e => { e.preventDefault(); setDragging(true); }}
            onDragOver={e => { e.preventDefault(); setDragging(true); }}
            onDragLeave={e => { e.preventDefault(); setDragging(false); }}
            onDrop={e => {
              e.preventDefault(); setDragging(false);
              setChosen(Array.from(e.dataTransfer.files).filter(f => f.name.endsWith('.zip')));
            }}
          >
            <span className="drop-icon">&#8682;</span>
            <p><strong>Drop multiple .zip files here</strong> or click to choose</p>
            <p className="muted small">Hold Ctrl/Shift to select more than one file.</p>
            <input
              ref={inputRef}
              type="file"
              accept=".zip"
              multiple
              required
              onChange={e => setChosen(Array.from(e.target.files))}
            />
          </div>
          {chosen.length > 0 && (
            <div className="chosen-file muted">
              <strong>{chosen.length} file(s) selected:</strong>
              <ul className="filelist">
                {chosen.map((f, i) => (
                  <li key={i}>{f.name} <span className="muted small">({(f.size / 1024 / 1024).toFixed(1)} MB)</span></li>
                ))}
              </ul>
            </div>
          )}
          <button
            type="submit"
            className="btn-primary"
            disabled={submitting || !chosen.length || system.active_count > 0}
          >
            {submitting ? 'Submitting…' : 'Submit Batch for Validation'}
          </button>
        </form>
      </div>

      <div className="page-header" style={{ marginTop: 32 }}>
        <h2 style={{ fontSize: 18, margin: 0 }}>Completed Batches</h2>
        <p className="muted">Click a Batch ID to see its individual claims. Download the
          multi-sheet Excel for all claims in a batch in one file (one sheet per claim).</p>
      </div>

      <div className="card">
        {batches.length > 0 ? (
          <>
            <table className="data-table">
              <thead>
                <tr>
                  <th>Batch ID</th>
                  <th>Started (IST)</th>
                  <th>Finished (IST)</th>
                  <th>Time taken</th>
                  <th>Claims</th>
                  <th>Executed by</th>
                  <th>Download</th>
                </tr>
              </thead>
              <tbody>
                {batches.map((b, i) => (
                  <tr key={b.batch_id}>
                    <td>
                      <a style={{ cursor: 'pointer' }} onClick={() => openModal(b.batch_id, i + 1)}>
                        <strong>Batch #{i + 1}</strong>
                      </a>
                    </td>
                    <td className="muted small">{fmtIST(b.started_at)}</td>
                    <td className="muted small">{b.completed_at ? fmtIST(b.completed_at) : '—'}</td>
                    <td className="muted small">
                      {b.completed_at && b.started_at
                        ? fmtDuration((new Date(b.completed_at) - new Date(b.started_at)) / 1000)
                        : '—'}
                    </td>
                    <td>{b.processed_claims} / {b.total_files || '?'}</td>
                    <td className="muted small">{b.submitted_by || '—'}</td>
                    <td>
                      {b.excel_download_url ? (
                        <a
                          href={`${API}/api/batches/${b.batch_id}/xlsx`}
                          className="btn-primary-small"
                          target="_blank"
                          rel="noreferrer"
                        >
                          Download .xlsx
                        </a>
                      ) : '—'}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
            <p className="muted small" style={{ marginTop: 10 }}>
              Note: Batch exports are Excel (.xlsx) — CSV doesn't support multiple sheets.
              Open in Excel/LibreOffice to browse one sheet per claim.
            </p>
          </>
        ) : (
          <p className="muted">No completed batches yet.</p>
        )}
      </div>

      {/* Batch Modal */}
      <div className={`modal${modalOpen ? '' : ' hidden'}`} onClick={e => { if (e.target.classList.contains('modal-backdrop')) setModalOpen(false); }}>
        <div className="modal-backdrop" />
        <div className="modal-window">
          <div className="modal-header">
            <h3>{modalTitle}</h3>
            <button className="modal-close" onClick={() => setModalOpen(false)}>&times;</button>
          </div>
          <div className="modal-body">
            {modalClaims === null ? (
              <p className="muted">Loading…</p>
            ) : modalClaims.length === 0 ? (
              <p className="muted">No claims recorded for this batch.</p>
            ) : (
              <table className="data-table">
                <thead>
                  <tr>
                    <th>Submitted (IST)</th>
                    <th>Verification ID</th>
                    <th>Claim</th>
                    <th>Hospital</th>
                    <th>Verdict</th>
                    <th className="num">Claimed</th>
                    <th className="num">Approved</th>
                    <th className="num">Deducted</th>
                  </tr>
                </thead>
                <tbody>
                  {modalClaims.map(c => (
                    <tr key={c.verification_id}>
                      <td className="muted small">{fmtIST(c.submitted_at)}</td>
                      <td>
                        <a style={{ cursor: 'pointer' }} onClick={() => { setModalOpen(false); navigate('verdict', c.verification_id); }}>
                          {c.verification_id}
                        </a>
                      </td>
                      <td><strong>{c.claim_id}</strong></td>
                      <td>{c.hospital_name || '—'}</td>
                      <td>
                        <span className={`verdict-pill ${verdictClass(c.verdict, c.claimed, c.deducted)}`}>
                          {verdictLabel(c.verdict, c.claimed, c.deducted)}
                        </span>
                      </td>
                      <td className="num">{money(c.claimed)}</td>
                      <td className="num">{money(c.approved)}</td>
                      <td className="num deducted-val">{money(c.deducted)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>
        </div>
      </div>
    </>
  );
}

// ── Running & Queue Page ──────────────────────────────────────────────────────

function RunningPage({ user, navigate }) {
  const [jobs, setJobs] = useState([]);
  const [serverTime, setServerTime] = useState('');
  const [cancelling, setCancelling] = useState(new Set());

  const tick = useCallback(async () => {
    try {
      const res = await fetch(`${API}/api/jobs/active`);
      if (res.ok) {
        const d = await res.json();
        setJobs(d.jobs || []);
        setServerTime(d.server_time || '');
        // clear cancelling set for jobs that are no longer active
        const ids = new Set((d.jobs || []).map(j => j.id));
        setCancelling(prev => {
          const next = new Set(prev);
          for (const id of prev) if (!ids.has(id)) next.delete(id);
          return next;
        });
      }
    } catch {}
  }, []);

  useEffect(() => {
    tick();
    const iv = setInterval(tick, 2000);
    return () => clearInterval(iv);
  }, [tick]);

  async function cancelJob(id) {
    if (!confirm('Do you want to cancel this job?')) return;
    setCancelling(prev => new Set([...prev, id]));
    try {
      await fetch(`${API}/api/jobs/${id}/cancel`, {
        method: 'POST',
        headers: { 'x-requested-with': 'XMLHttpRequest' }
      });
      tick();
    } catch {
      setCancelling(prev => { const next = new Set(prev); next.delete(id); return next; });
    }
  }

  function statusBadge(status) {
    const cls = {
      queued: 'badge-queued',
      running: 'badge-running',
      cancel_requested: 'badge-cancelling',
      cancelled: 'badge-cancelled',
      completed: 'badge-ok',
      failed: 'badge-fail',
    }[status] || '';
    return <span className={`job-status ${cls}`}>{status}</span>;
  }

  return (
    <>
      <div className="page-header">
        <h1>Running &amp; Queue</h1>
        <p className="muted">
          Live status of in-progress and queued jobs. Updates every 2 seconds.
          {serverTime && <span className="muted small"> (server time {serverTime})</span>}
        </p>
      </div>

      <div className="card">
        {jobs.length === 0 ? (
          <p className="muted">No active jobs. The system is idle.</p>
        ) : (
          <table className="data-table">
            <thead>
              <tr>
                <th>#</th>
                <th>Kind</th>
                <th>Submitted by</th>
                <th>Claim / Files</th>
                <th>Status</th>
                <th>Stage</th>
                <th>Started</th>
                <th></th>
              </tr>
            </thead>
            <tbody>
              {jobs.map(j => (
                <tr key={j.id}>
                  <td><strong>{j.id}</strong></td>
                  <td>{j.kind}</td>
                  <td>{j.submitted_by}</td>
                  <td>
                    {j.claim_id || j.zip_filename || '-'}
                    {j.kind === 'batch' && j.batch_progress && (
                      <details className="batch-progress">
                        <summary>{j.batch_processed || 0} / {j.batch_total || 0} processed</summary>
                        <ul>
                          {Object.entries(j.batch_progress).map(([claim, st]) => (
                            <li key={claim}><strong>{claim}</strong>: {st}</li>
                          ))}
                        </ul>
                      </details>
                    )}
                  </td>
                  <td>{statusBadge(j.status)}</td>
                  <td><span className="stage-text">{j.stage_label || '—'}</span></td>
                  <td className="muted small">{j.started_at || 'in queue'}</td>
                  <td>
                    {cancelling.has(j.id) || j.status === 'cancel_requested' ? (
                      <button className="btn-danger-small disabled" disabled>Cancelling...</button>
                    ) : (j.status === 'queued' || j.status === 'running') ? (
                      <button className="btn-danger-small" onClick={() => cancelJob(j.id)}>Cancel</button>
                    ) : null}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </>
  );
}

// ── History Page ──────────────────────────────────────────────────────────────

function HistoryPage({ user, navigate, showFlash }) {
  const [rows, setRows] = useState([]);
  const [total, setTotal] = useState(0);
  const [filters, setFilters] = useState({ claim_id: '', hospital: '', verdict: '', since: '', until: '', ded_pct: '' });
  const [applied, setApplied] = useState({});
  const [selected, setSelected] = useState(new Set());

  useEffect(() => { load(applied); }, [applied]);

  async function load(f) {
    try {
      const params = new URLSearchParams({ per_page: 500 });
      if (f.claim_id) params.append('claim_id', f.claim_id);
      if (f.hospital) params.append('hospital', f.hospital);
      if (f.verdict) params.append('verdict', f.verdict);
      if (f.since) params.append('since', f.since);
      if (f.until) params.append('until', f.until);
      if (f.ded_pct) params.append('deduction', f.ded_pct);
      const res = await fetch(`${API}/api/history?${params}`);
      if (res.ok) {
        const d = await res.json();
        setRows(d.records || []);
        setTotal(d.total || 0);
      }
    } catch {}
  }

  function handleFilter(e) {
    e.preventDefault();
    setSelected(new Set());
    setApplied({ ...filters });
  }
  function clearFilters() {
    const empty = { claim_id: '', hospital: '', verdict: '', since: '', until: '', ded_pct: '' };
    setFilters(empty);
    setApplied({});
    setSelected(new Set());
  }

  function toggleAll(checked) {
    if (checked) setSelected(new Set(rows.map(r => r.verification_id)));
    else setSelected(new Set());
  }
  function toggleOne(vid) {
    setSelected(prev => {
      const next = new Set(prev);
      if (next.has(vid)) next.delete(vid); else next.add(vid);
      return next;
    });
  }

  async function deleteSelected() {
    if (!confirm(`Delete ${selected.size} file(s)?`)) return;
    try {
      const res = await fetch(`${API}/api/history/delete`, {
        method: 'POST',
        headers: apiHeaders(user),
        body: JSON.stringify({ verification_ids: Array.from(selected) })
      });
      if (res.ok) {
        showFlash(`Deleted ${selected.size} claim(s).`, 'ok');
        setSelected(new Set());
        load(applied);
      } else {
        showFlash('Delete failed.', 'error');
      }
    } catch { showFlash('Error deleting.', 'error'); }
  }

  const allSelected = rows.length > 0 && selected.size === rows.length;

  return (
    <>
      <div className="page-header">
        <h1>History</h1>
        <p className="muted">
          All past verifications.{' '}
          {user.role === 'admin' ? 'You see runs by every user.' : 'You see only your own runs.'}
        </p>
      </div>

      <div className="card">
        <form className="filter-form" onSubmit={handleFilter}>
          <label>
            <span>Claim ID</span>
            <input type="text" value={filters.claim_id} onChange={e => setFilters(p => ({ ...p, claim_id: e.target.value }))} placeholder="e.g. 460667" />
          </label>
          <label>
            <span>Hospital</span>
            <input type="text" value={filters.hospital} onChange={e => setFilters(p => ({ ...p, hospital: e.target.value }))} placeholder="e.g. Suyash" />
          </label>
          <label>
            <span>Verdict</span>
            <select value={filters.verdict} onChange={e => setFilters(p => ({ ...p, verdict: e.target.value }))}>
              <option value="">— all —</option>
              <option value="ACCEPTED_WITH_DEDUCTION">Accepted with Deduction</option>
              <option value="DOCTORS_REVIEW">Doctor's Review Required</option>
              <option value="NEEDS_INFO_FROM_HOSPITAL">Need More Information from Hospital</option>
            </select>
          </label>
          <label>
            <span>Since</span>
            <input type="date" value={filters.since} onChange={e => setFilters(p => ({ ...p, since: e.target.value }))} />
          </label>
          <label>
            <span>Until</span>
            <input type="date" value={filters.until} onChange={e => setFilters(p => ({ ...p, until: e.target.value }))} />
          </label>
          <label>
            <span>Deduction %</span>
            <select value={filters.ded_pct} onChange={e => setFilters(p => ({ ...p, ded_pct: e.target.value }))}>
              <option value="">— any —</option>
              <option value="lt20">Less than 20%</option>
              <option value="gt20">More than 20%</option>
            </select>
          </label>
          <div className="filter-buttons">
            <button type="submit" className="btn-primary-small">Filter</button>
            <button type="button" className="btn-link-small" onClick={clearFilters}>Clear</button>
          </div>
        </form>
      </div>

      <div className="card">
        {rows.length > 0 ? (
          <>
            {user.role === 'admin' && (
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 }}>
                <div className="muted small">{selected.size === 0 ? 'No claims selected' : `${selected.size} claim${selected.size !== 1 ? 's' : ''} selected`}</div>
                <button
                  className="btn-primary-small"
                  style={{ background: '#b00020' }}
                  disabled={selected.size === 0}
                  onClick={deleteSelected}
                >Delete selected</button>
              </div>
            )}
            <table className="data-table">
              <thead>
                <tr>
                  {user.role === 'admin' && (
                    <th style={{ width: 28 }}>
                      <input type="checkbox" checked={allSelected} onChange={e => toggleAll(e.target.checked)} />
                    </th>
                  )}
                  <th>Submitted (IST)</th>
                  <th>Verification ID</th>
                  <th>Claim</th>
                  <th>Hospital</th>
                  <th>Verdict</th>
                  <th className="num">Claimed</th>
                  <th className="num">Approved</th>
                  <th className="num">Deducted</th>
                  <th>Time taken</th>
                  <th>By</th>
                </tr>
              </thead>
              <tbody>
                {rows.map(r => (
                  <tr key={r.verification_id}>
                    {user.role === 'admin' && (
                      <td>
                        <input type="checkbox" checked={selected.has(r.verification_id)} onChange={() => toggleOne(r.verification_id)} />
                      </td>
                    )}
                    <td className="muted small">{fmtIST(r.submitted_at)}</td>
                    <td>
                      <a style={{ cursor: 'pointer' }} onClick={() => navigate('verdict', r.verification_id)}>
                        {r.verification_id}
                      </a>
                    </td>
                    <td><strong>{r.claim_id || r.claim_number}</strong></td>
                    <td>{r.hospital_name || '—'}</td>
                    <td>
                      <span className={`verdict-pill ${verdictClass(r.verdict, r.claimed_amount, r.deducted_amount)}`}>
                        {verdictLabel(r.verdict, r.claimed_amount, r.deducted_amount)}
                      </span>
                    </td>
                    <td className="num">{money(r.claimed_amount)}</td>
                    <td className="num">{money(r.approved_amount)}</td>
                    <td className="num deducted-val">{money(r.deducted_amount)}</td>
                    <td className="muted small">{fmtDuration(r.time_taken_s)}</td>
                    <td className="muted small">{r.submitted_by || '—'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            {user.role === 'admin' && (
              <p className="muted small" style={{ marginTop: 10 }}>
                {rows.length} row(s) shown (max 500). Deleted verdicts are archived as JSON files in <code>data/output/archive/</code>.
              </p>
            )}
            {user.role !== 'admin' && (
              <p className="muted small" style={{ marginTop: 10 }}>{rows.length} row(s) shown (max 500).</p>
            )}
          </>
        ) : (
          <p className="muted">No verifications match the current filters.</p>
        )}
      </div>
    </>
  );
}

// ── Verdict Page ──────────────────────────────────────────────────────────────

function VerdictPage({ user, vid, navigate }) {
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);

  useEffect(() => {
    if (!vid) { setError('No verification ID'); setLoading(false); return; }
    fetch(`${API}/api/verdicts/${vid}`)
      .then(r => r.ok ? r.json() : Promise.reject('Not found'))
      .then(d => { setData(d); setLoading(false); })
      .catch(e => { setError(String(e)); setLoading(false); });
  }, [vid]);

  if (loading) return <p className="muted">Loading verdict…</p>;
  if (error) return <div className="flash flash-error">{error}</div>;
  if (!data) return null;

  const ver = data.verification || {};
  const verdict = data.verdict || {};
  const v = verdict.verdict || '';
  const dates = verdict.dates || {};
  const hospital = verdict.hospital || {};
  const ph = verdict.pharmacy || {};
  const fb = verdict.final_bill || {};
  const totals = verdict.totals || {};
  const docs = verdict.documents_present || {};
  const deds = verdict.deductions || [];
  const rules = verdict.rule_results || [];
  const needs = verdict.needs_info_reasons || [];
  const notes = verdict.extraction_notes || '';
  const nppa = ph.nppa_meta || {};
  const cghs_meta = fb.cghs_meta || {};

  const tClaimed = totals.claimed;
  const tDeducted = totals.deducted;
  const dedPct = deductionPct(tClaimed, tDeducted);
  const deductionRules = [...new Set(deds.map(d => d.rule).filter(Boolean))];

  const docLabels = [
    ['discharge_summary', 'Discharge Summary'],
    ['referral_letter', 'Referral Letter'],
    ['extension_letter', 'Extension Letter'],
    ['extension_letter_has_stamp', 'Extension Stamp'],
    ['final_bill', 'Final Bill'],
    ['pharmacy_bill', 'Pharmacy Bill'],
    ['lab_bill', 'Lab Bill'],
    ['prescription', 'Prescription'],
  ];
  const stayDays = dates.stay_days_extension_rule;
  const extensionRequired = stayDays != null && stayDays > 3;
  const extensionKeys = ['extension_letter', 'extension_letter_has_stamp'];

  return (
    <>
      <div className="verdict-header">
        <div>
          <div className="muted small">VERIFICATION</div>
          <h1>Claim {ver.claim_id || data.claim_id}</h1>
          <div className="muted small">
            {ver.verification_id || vid} &middot; submitted by {ver.submitted_by || user.username} &middot; {fmtIST(ver.submitted_at)}
          </div>
        </div>
      </div>

      <div className="verdict-actions">
        <button className="btn-link" onClick={() => navigate('history')}>← Back to history</button>
        <a className="btn-link" href={`${API}/api/verdicts/${vid}/csv`} target="_blank" rel="noreferrer">Download CSV</a>
      </div>

      {/* Status / Impacted Rule */}
      <div className="card">
        <table className="data-table status-table">
          <thead><tr><th style={{ width: '30%' }}>Status</th><th>Impacted Rule</th></tr></thead>
          <tbody>
            {needs.length > 0 ? needs.map((n, i) => (
              <tr key={i}>
                <td><span className={`verdict-pill ${verdictClass(v, tClaimed, tDeducted)}`}>{verdictLabel(v, tClaimed, tDeducted)}</span></td>
                <td><strong>{n.rule}</strong> &mdash; {n.reason}</td>
              </tr>
            )) : deductionRules.length > 0 ? (
              <tr>
                <td><span className={`verdict-pill ${verdictClass(v, tClaimed, tDeducted)}`}>{verdictLabel(v, tClaimed, tDeducted)}</span></td>
                <td>{deductionRules.join(', ')} &mdash; see Itemised Deductions below</td>
              </tr>
            ) : (
              <tr>
                <td><span className={`verdict-pill ${verdictClass(v, tClaimed, tDeducted)}`}>{verdictLabel(v, tClaimed, tDeducted)}</span></td>
                <td className="muted">No rule issues recorded.</td>
              </tr>
            )}
          </tbody>
        </table>
      </div>

      {/* Totals row */}
      <div className="totals-row">
        <div className="total-card">
          <div className="muted small">CLAIMED</div>
          <div className="total-value">Rs {(totals.claimed || 0).toLocaleString('en-IN', { maximumFractionDigits: 0 })}</div>
        </div>
        <div className="total-card approved">
          <div className="muted small">APPROVED</div>
          <div className="total-value">Rs {(totals.approved || 0).toLocaleString('en-IN', { maximumFractionDigits: 0 })}</div>
        </div>
        <div className="total-card deducted">
          <div className="muted small">DEDUCTED</div>
          <div className="total-value">Rs {(totals.deducted || 0).toLocaleString('en-IN', { maximumFractionDigits: 0 })}</div>
        </div>
        <div className={`total-card ${dedPct != null && dedPct > DOCTOR_REVIEW_PCT ? 'pct-high' : 'pct-low'}`}>
          <div className="muted small">DEDUCTION %</div>
          <div className={`total-value ${dedPct != null && dedPct > DOCTOR_REVIEW_PCT ? 'deduction-high' : dedPct != null ? 'deduction-low' : ''}`}>
            {dedPct != null ? `${dedPct}%` : '—'}
          </div>
        </div>
      </div>

      {/* Claim Review Details */}
      <div className="card">
        <h3>Claim Review Details</h3>
        <table className="kv-table">
          <tbody>
            <tr><th>Hospital</th><td>{hospital.name || '—'}{hospital.source_pdf && <span className="muted small"> ({hospital.source_pdf})</span>}</td></tr>
            {hospital.nabh_classification && (
              <tr><th>NABH status</th><td>
                {hospital.nabh_classification.nabh
                  ? <span className="verdict-pill verdict-ok">NABH</span>
                  : <span className="verdict-pill verdict-info">Non-NABH</span>}
                {' '}<span className="muted small">
                  {hospital.nabh_classification.matched_via === 'default_non_nabh'
                    ? '(no match in authorized list — defaulted to Non-NABH)'
                    : `(matched ${hospital.nabh_classification.primary} via ${hospital.nabh_classification.matched_via})`}
                </span>
              </td></tr>
            )}
            {ver.extraction_method && (
              <tr>
                <th>Extraction Method</th>
                <td>
                  <strong>{ver.extraction_method}</strong>
                  {ver.extraction_errors && (
                    <span className="muted small" style={{ marginLeft: 8, color: '#b00020', fontWeight: 'bold' }}>
                      (Gemini fallback: {ver.extraction_errors})
                    </span>
                  )}
                </td>
              </tr>
            )}
            <tr><th>Admission</th><td>{dates.admission_iso || '—'}</td></tr>
            <tr><th>Discharge</th><td>{dates.discharge_iso || '—'}</td></tr>
            <tr><th>Days (Extension rule)</th><td>{dates.stay_days_extension_rule ?? '—'}</td></tr>
            <tr><th>Days (Billed calendar)</th><td>{dates.billed_calendar_days ?? '—'}</td></tr>
            {(dates.icu_days != null || dates.general_ward_days != null) && (
              <tr><th>Days (ICU / General ward)</th><td>
                {dates.icu_days ?? '—'} ICU / {dates.general_ward_days ?? '—'} general
              </td></tr>
            )}
            <tr><th>Deduction %</th><td>
              {dedPct == null ? '—' : (
                <>
                  <strong className={dedPct > DOCTOR_REVIEW_PCT ? 'deduction-high' : 'deduction-low'}>{dedPct}%</strong>
                  {dedPct > DOCTOR_REVIEW_PCT && <span className="muted small"> (exceeds {DOCTOR_REVIEW_PCT}% — doctor's review)</span>}
                </>
              )}
            </td></tr>
          </tbody>
        </table>
      </div>

      {/* Documents Present */}
      <div className="card">
        <h3>Documents Present</h3>
        <div className="docs-grid">
          {docLabels.map(([key, label]) => {
            const val = docs[key];
            if (extensionKeys.includes(key) && !extensionRequired) {
              return (
                <div key={key} className="doc-chip not-required" title={`Stay is ${stayDays || 0} day(s); extension not required.`}>
                  <span className="doc-mark">○</span>
                  <span className="doc-label">{label} <span className="muted small">(Not Required)</span></span>
                </div>
              );
            }
            return (
              <div key={key} className={`doc-chip ${val ? 'present' : 'absent'}`}>
                <span className="doc-mark">{val ? '✓' : '✗'}</span>
                <span className="doc-label">{label}</span>
              </div>
            );
          })}
          {(() => {
            const wrappers = docs.wrappers || [];
            return (
              <div className={`doc-chip ${wrappers.length > 0 ? 'present' : 'absent'}`}>
                <span className="doc-mark">{wrappers.length > 0 ? '✓' : '✗'}</span>
                <span className="doc-label">Wrappers ({wrappers.length})</span>
              </div>
            );
          })()}
        </div>
      </div>

      {/* Rule Results */}
      <div className="card">
        <h3>Rule Results</h3>
        <table className="data-table">
          <thead><tr><th>Rule</th><th>Status</th><th>Detail</th></tr></thead>
          <tbody>
            {rules.map((r, i) => (
              <tr key={i}>
                <td><strong>{r.rule}</strong></td>
                <td><span className={`rule-status rule-${r.status}`}>{r.status}</span></td>
                <td>{r.detail}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {/* Pharmacy Summary */}
      <div className="card">
        <h3>Pharmacy Summary</h3>
        <table className="kv-table">
          <tbody>
            <tr><th>Lines parsed</th><td>{ph.lines_parsed || 0}</td></tr>
            <tr><th>Subtotal claimed</th><td>{moneyDecimal(ph.subtotal_claimed || 0)}</td></tr>
            <tr><th>Disposables deducted</th><td>{moneyDecimal(ph.deductions_disposable || 0)}</td></tr>
            <tr><th>Wrapper-missing deductions</th><td>{moneyDecimal(ph.deductions_wrapper_missing || 0)}</td></tr>
            <tr><th>NPPA over-cap deductions</th><td>{moneyDecimal(ph.deductions_nppa_overcap || 0)}</td></tr>
            <tr><th>Blanket 10% deduction</th><td>{moneyDecimal(ph.blanket_10pct_deduction || 0)}</td></tr>
            <tr><th>Pharmacy approved</th><td><strong>{moneyDecimal(ph.subtotal_approved || 0)}</strong></td></tr>
          </tbody>
        </table>
        {nppa.list_used && (
          <p className="muted small" style={{ marginTop: 10 }}>
            NPPA list: <strong>{nppa.list_used}</strong> (effective {nppa.list_effective})
            &middot; matched {nppa.matched} of {nppa.lines_checked}
            &middot; GST {nppa.gst_pct}%
            &middot; total NPPA cut {moneyDecimal(nppa.total_deduction_inr || 0)}
          </p>
        )}
      </div>

      {/* CGHS Cap Summary */}
      {Object.keys(cghs_meta).length > 0 && (
        <div className="card">
          <h3>CGHS Cap Summary</h3>
          <table className="kv-table">
            <tbody>
              <tr><th>Sheet used</th><td>
                <strong>{cghs_meta.sheet_used || '—'}</strong>
                <span className="muted small"> ({cghs_meta.route_reason})</span>
              </td></tr>
              <tr><th>Rate column</th><td>{cghs_meta.column_used === 'nabh' ? 'NABH' : 'Non-NABH'}</td></tr>
              <tr><th>Bill lines checked</th><td>{cghs_meta.items_checked || 0}</td></tr>
              <tr><th>Lines matched</th><td>{cghs_meta.items_matched || 0}</td></tr>
              <tr><th>Total CGHS cut</th><td><strong>{moneyDecimal(cghs_meta.total_deduction_inr || 0)}</strong></td></tr>
              {cghs_meta.error && <tr><th>Error</th><td className="deduction-high">{cghs_meta.error}</td></tr>}
            </tbody>
          </table>
        </div>
      )}

      {/* Itemised Deductions */}
      <div className="card">
        <h3>Itemised Deductions ({deds.length})</h3>
        {deds.length > 0 ? (
          <table className="data-table">
            <thead>
              <tr>
                <th>Rule</th><th>Description</th><th>Claimed</th><th>Approved</th>
                <th>Deducted</th><th>Reason</th><th>Source</th>
              </tr>
            </thead>
            <tbody>
              {deds.map((d, i) => {
                const deducted = (d.amount_claimed || 0) - (d.amount_approved || 0);
                return (
                  <tr key={i}>
                    <td><strong>{d.rule}</strong></td>
                    <td>{d.description}</td>
                    <td className="num">{moneyDecimal(d.amount_claimed || 0)}</td>
                    <td className="num">{moneyDecimal(d.amount_approved || 0)}</td>
                    <td className="num deducted-val">{moneyDecimal(deducted)}</td>
                    <td className="muted small">{d.reason}</td>
                    <td className="muted small">{d.source_pdf}{d.source_page ? ` p.${d.source_page}` : ''}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        ) : (
          <p className="muted">No deductions recorded.</p>
        )}
      </div>

      {notes && (
        <div className="card">
          <h3>Extraction Notes</h3>
          <p className="muted">{notes}</p>
        </div>
      )}

      <div className="verdict-actions">
        <button className="btn-link" onClick={() => navigate('history')}>← Back to history</button>
        <a className="btn-link" href={`${API}/api/verdicts/${vid}/csv`} target="_blank" rel="noreferrer">Download CSV</a>
      </div>
    </>
  );
}

// ── Rules & Rates Page ────────────────────────────────────────────────────────

function RulesPage({ user, showFlash }) {
  const [tab, setTab] = useState('esic');
  const isAdmin = user.role === 'admin';

  return (
    <>
      <div className="page-header">
        <h1>Rules &amp; Rates</h1>
        <p className="muted">
          All rules, rate caps, and lists are loaded from <code>config/</code> files.
          {isAdmin ? ' You can edit these values directly here.' : ' Read-only — only the admin can change values.'}
        </p>
      </div>
      <div className="tabs">
        {[
          ['esic','ESIC Rules'],
          ['hospitals','Hospitals'],
          ['cghs_old','CGHS Old'],
          ['cghs_new','CGHS New'],
          ['npa','NPA Rates'],
          ...(isAdmin ? [['apikey','API Key']] : []),
          ['system','System']
        ].map(([k,l]) => (
          <button key={k} className={`tab${tab === k ? ' active' : ''}`} onClick={() => setTab(k)}>{l}</button>
        ))}
      </div>
      {tab === 'esic'      && <TabESIC     isAdmin={isAdmin} showFlash={showFlash} />}
      {tab === 'hospitals' && <TabHospitals isAdmin={isAdmin} showFlash={showFlash} />}
      {tab === 'cghs_old'  && <TabCGHS     which="old" />}
      {tab === 'cghs_new'  && <TabCGHS     which="new" />}
      {tab === 'npa'       && <TabNPA      isAdmin={isAdmin} showFlash={showFlash} />}
      {tab === 'apikey'    && <TabAPIKey   isAdmin={isAdmin} showFlash={showFlash} />}
      {tab === 'system'    && <TabSystem   />}
    </>
  );
}

function TabESIC({ isAdmin, showFlash }) {
  const [rules, setRules] = useState(null);
  const [dispos, setDispos] = useState({ patterns: [], allowed_iv_fluids: [] });
  const [antibs, setAntibs] = useState({ patterns: { from_nppa_list: [], common_brand_and_iv_antibiotics: [] } });
  const [services, setServices] = useState({ items: [] });

  useEffect(() => {
    fetch(`${API}/api/rules/esic`).then(r => r.json()).then(setRules).catch(() => {});
    fetch(`${API}/api/rules/disposables`).then(r => r.json()).then(setDispos).catch(() => {});
    fetch(`${API}/api/rules/antibiotics`).then(r => r.json()).then(setAntibs).catch(() => {});
    fetch(`${API}/api/rules/services`).then(r => r.json()).then(setServices).catch(() => {});
  }, []);

  async function saveESIC(e) {
    e.preventDefault();
    const fd = new FormData(e.target);
    const payload = Object.fromEntries(fd.entries());
    const res = await fetch(`${API}/api/rules/esic`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
    if (res.ok) showFlash('ESIC rules saved.', 'ok');
    else showFlash('Save failed.', 'error');
  }

  async function saveDisposables(e) {
    e.preventDefault();
    const fd = new FormData(e.target);
    const res = await fetch(`${API}/api/rules/disposables`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        patterns: (fd.get('patterns') || '').split('\n').map(l => l.trim()).filter(Boolean),
        allowed_iv_fluids: (fd.get('iv_allowlist') || '').split('\n').map(l => l.trim()).filter(Boolean)
      })
    });
    if (res.ok) showFlash('Disposables saved.', 'ok');
    else showFlash('Save failed.', 'error');
  }

  async function saveAntibiotics(e) {
    e.preventDefault();
    const fd = new FormData(e.target);
    const res = await fetch(`${API}/api/rules/antibiotics`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        from_nppa_list: (fd.get('nppa_patterns') || '').split('\n').map(l => l.trim()).filter(Boolean),
        common_brand_and_iv_antibiotics: (fd.get('other_patterns') || '').split('\n').map(l => l.trim()).filter(Boolean)
      })
    });
    if (res.ok) showFlash('Antibiotics saved.', 'ok');
    else showFlash('Save failed.', 'error');
  }

  if (!rules) return <p className="muted">Loading…</p>;
  const stay = rules.hospital_stay || {};
  const doc = rules.doctor_visit || {};
  const ph = rules.pharmacy || {};

  return (
    <>
      <form className="card" onSubmit={saveESIC}>
        <h3>Hospital Stay Rules</h3>
        <table className="kv-table edit-table">
          <tbody>
            <tr><th>Max days without extension</th><td><input type="number" name="max_days_without_extension" defaultValue={stay.max_days_without_extension} disabled={!isAdmin} /></td></tr>
            <tr><th>Round-up partial day after (hours)</th><td><input type="number" name="round_up_partial_day_after_hours" defaultValue={stay.round_up_after_hours} disabled={!isAdmin} /></td></tr>
            <tr><th>Bed charges cap (Rs/day, general)</th><td><input type="number" name="bed_cap" defaultValue={stay.bed_cap_general_per_day} disabled={!isAdmin} /></td></tr>
            <tr><th>ICU bed cap (Rs/day, no GST)</th><td><input type="number" name="icu_cap" defaultValue={stay.icu_bed_cap_no_gst || 4590} disabled={!isAdmin} /></td></tr>
          </tbody>
        </table>
        <h3>Doctor Visit Rules</h3>
        <table className="kv-table edit-table">
          <tbody>
            <tr><th>General consultation rate (Rs/visit)</th><td><input type="number" name="gp_rate" defaultValue={doc.general_consultation_rate} disabled={!isAdmin} /></td></tr>
            <tr><th>General consultation max visits/day</th><td><input type="number" name="gp_max" defaultValue={doc.general_max_visits_per_day} disabled={!isAdmin} /></td></tr>
            <tr><th>Specialist rate (Rs/visit)</th><td><input type="number" name="sp_rate" defaultValue={doc.specialist_rate} disabled={!isAdmin} /></td></tr>
            <tr><th>Specialist max visits (entire stay)</th><td><input type="number" name="sp_total" defaultValue={doc.specialist_max_visits_stay} disabled={!isAdmin} /></td></tr>
          </tbody>
        </table>
        <h3>Pharmacy Rules</h3>
        <table className="kv-table edit-table">
          <tbody>
            <tr><th>Antibiotic wrapper threshold (Rs)</th><td><input type="number" name="abx_threshold" defaultValue={ph.antibiotic_wrapper_threshold} disabled={!isAdmin} /></td></tr>
            <tr><th>Antibiotic wrapper rule effective from</th><td><input type="date" name="abx_effective_from" defaultValue={ph.antibiotic_wrapper_effective_from || '2024-01-01'} disabled={!isAdmin} /></td></tr>
            <tr><th>Disposable kept when unit price &gt; (Rs)</th><td><input type="number" name="disposable_keep_above" defaultValue={ph.high_value_device_threshold || 2500} disabled={!isAdmin} /><p className="muted small" style={{ margin: '4px 0 0 0' }}>High-value disposable exception. Per-unit price strictly above this value bypasses the disposable deduction.</p></td></tr>
            <tr><th>Blanket pharmacy deduction (%)</th><td><input type="number" name="blanket_pct" defaultValue={ph.blanket_pharmacy_deduction_pct} disabled={!isAdmin} /></td></tr>
            <tr><th>NPPA GST on top of ceiling (%)</th><td><input type="number" name="gst_pct" defaultValue={ph.nppa_gst_on_ceiling_pct} disabled={!isAdmin} /></td></tr>
          </tbody>
        </table>
        {isAdmin && <button type="submit" className="btn-primary">Save ESIC Rules</button>}
      </form>

      <div className="card">
        <h3>Disposable Patterns ({dispos.patterns.length})</h3>
        <p className="muted small">Any pharmacy line containing one of these (case-insensitive substring) is excluded — UNLESS the line also matches the IV-fluid allowlist below.</p>
        {isAdmin ? (
          <form onSubmit={saveDisposables}>
            <label className="muted small">Disposable patterns ({dispos.patterns.length}) — one per line</label>
            <textarea name="patterns" rows="10" className="big-textarea" defaultValue={dispos.patterns.join('\n')} />
            <label className="muted small" style={{ marginTop: 12, display: 'block' }}>IV Fluid allowlist ({(dispos.allowed_iv_fluids || []).length}) — one per line</label>
            <textarea name="iv_allowlist" rows="6" className="big-textarea" defaultValue={(dispos.allowed_iv_fluids || []).join('\n')} />
            <button type="submit" className="btn-primary-small" style={{ marginTop: 8 }}>Save Disposables</button>
          </form>
        ) : (
          <>
            <h4 className="muted small">Disposable patterns</h4>
            <ul className="pattern-list">{dispos.patterns.map((p, i) => <li key={i}><code>{p}</code></li>)}</ul>
            <h4 className="muted small" style={{ marginTop: 12 }}>IV Fluid allowlist (always kept)</h4>
            <ul className="pattern-list">{(dispos.allowed_iv_fluids || []).map((p, i) => <li key={i}><code>{p}</code></li>)}</ul>
          </>
        )}
      </div>

      <div className="card">
        <h3>Antibiotic Patterns</h3>
        <p className="muted small">Used to detect antibiotic lines for the wrapper rule.</p>
        {isAdmin ? (
          <form onSubmit={saveAntibiotics}>
            <label className="muted small">From NPPA list ({antibs.patterns.from_nppa_list.length})</label>
            <textarea name="nppa_patterns" rows="4" className="big-textarea" defaultValue={antibs.patterns.from_nppa_list.join('\n')} />
            <label className="muted small">Common brand &amp; IV antibiotics ({antibs.patterns.common_brand_and_iv_antibiotics.length})</label>
            <textarea name="other_patterns" rows="8" className="big-textarea" defaultValue={antibs.patterns.common_brand_and_iv_antibiotics.join('\n')} />
            <button type="submit" className="btn-primary-small">Save Antibiotics</button>
          </form>
        ) : (
          <>
            <p><strong>From NPPA list:</strong> {antibs.patterns.from_nppa_list.join(', ')}</p>
            <p><strong>Brand + IV:</strong> {antibs.patterns.common_brand_and_iv_antibiotics.join(', ')}</p>
          </>
        )}
      </div>

      <div className="card">
        <h3>Service Charges Reference (read-only)</h3>
        <table className="data-table">
          <thead><tr><th>Code</th><th>Description</th><th className="num">Max Rate (Rs)</th></tr></thead>
          <tbody>
            {services.items.map((s, i) => (
              <tr key={i}><td><code>{s.code}</code></td><td>{s.full_name || s.description}</td><td className="num">{s.max_rate_inr}</td></tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  );
}

function TabHospitals({ isAdmin, showFlash }) {
  const [hospitals, setHospitals] = useState([]);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    fetch(`${API}/api/rules/hospitals`).then(r => r.json()).then(d => {
      setHospitals(d || []);
      setLoading(false);
    }).catch(() => setLoading(false));
  }, []);

  async function save(e) {
    e.preventDefault();
    const fd = new FormData(e.target);
    const rowCount = parseInt(fd.get('row_count') || hospitals.length);
    const updated = [];
    for (let i = 0; i < rowCount; i++) {
      if (fd.get(`remove_${i}`) === '1') continue;
      const primary = fd.get(`primary_${i}`) || '';
      if (!primary.trim()) continue;
      updated.push({
        primary_name: primary.trim(),
        nabh: fd.get(`nabh_${i}`) || 'No (Non-NABH)',
        aliases: fd.get(`aliases_${i}`) || ''
      });
    }
    const newPrimary = (fd.get('new_primary') || '').trim();
    if (newPrimary) {
      updated.push({
        primary_name: newPrimary,
        nabh: fd.get('new_nabh') || 'No (Non-NABH)',
        aliases: fd.get('new_aliases') || ''
      });
    }
    const res = await fetch(`${API}/api/rules/hospitals`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(updated)
    });
    if (res.ok) {
      showFlash('Hospital list saved.', 'ok');
      fetch(`${API}/api/rules/hospitals`).then(r => r.json()).then(setHospitals);
    } else showFlash('Save failed.', 'error');
  }

  if (loading) return <p className="muted">Loading…</p>;

  if (isAdmin) return (
    <div className="card">
      <h3>Authorized Hospitals ({hospitals.length})</h3>
      <p className="muted small">
        The hospital extracted from each claim is matched against this list to determine
        NABH status. Match is case-insensitive. If a claim's hospital doesn't match anything below,
        the system defaults to <strong>Non-NABH</strong>.
      </p>
      <form onSubmit={save}>
        <table className="data-table">
          <thead>
            <tr>
              <th style={{ width: '35%' }}>Primary Name</th>
              <th style={{ width: '15%' }}>NABH</th>
              <th>Aliases (one per line)</th>
              <th style={{ width: 60 }}>Remove</th>
            </tr>
          </thead>
          <tbody>
            {hospitals.map((h, i) => (
              <tr key={i}>
                <td><input type="text" name={`primary_${i}`} defaultValue={h.primary_name} style={{ width: '100%' }} /></td>
                <td>
                  <select name={`nabh_${i}`} defaultValue={h.nabh || 'No (Non-NABH)'}>
                    <option value="No (Non-NABH)">No (Non-NABH)</option>
                    <option value="Yes (NABH)">Yes (NABH)</option>
                  </select>
                </td>
                <td><textarea name={`aliases_${i}`} rows="2" style={{ width: '100%' }} defaultValue={h.aliases || ''} /></td>
                <td style={{ textAlign: 'center' }}>
                  <label><input type="checkbox" name={`remove_${i}`} value="1" /> Del</label>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        <input type="hidden" name="row_count" value={hospitals.length} />
        <h4 style={{ marginTop: 18 }}>Add new hospital</h4>
        <table className="data-table">
          <thead>
            <tr>
              <th style={{ width: '35%' }}>Primary Name</th>
              <th style={{ width: '15%' }}>NABH</th>
              <th>Aliases (one per line)</th>
            </tr>
          </thead>
          <tbody>
            <tr>
              <td><input type="text" name="new_primary" style={{ width: '100%' }} placeholder="e.g. Some New Hospital" /></td>
              <td>
                <select name="new_nabh">
                  <option value="No (Non-NABH)">No (Non-NABH)</option>
                  <option value="Yes (NABH)">Yes (NABH)</option>
                </select>
              </td>
              <td><textarea name="new_aliases" rows="2" style={{ width: '100%' }} placeholder="Optional aliases, one per line" /></td>
            </tr>
          </tbody>
        </table>
        <div style={{ marginTop: 14 }}>
          <button type="submit" className="btn-primary">Save Hospital List</button>
        </div>
      </form>
    </div>
  );

  return (
    <div className="card">
      <h3>Authorized Hospitals ({hospitals.length})</h3>
      <table className="data-table">
        <thead><tr><th>Primary Name</th><th>NABH</th><th>Aliases</th></tr></thead>
        <tbody>
          {hospitals.map((h, i) => (
            <tr key={i}>
              <td><strong>{h.primary_name}</strong></td>
              <td>{h.nabh === 'Yes (NABH)' ? 'Yes' : 'No'}</td>
              <td className="muted small">{h.aliases ? h.aliases.split('\n').filter(Boolean).join(', ') : '—'}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function TabCGHS({ which }) {
  const [q, setQ] = useState('');
  const [search, setSearch] = useState('');
  const [page, setPage] = useState(1);
  const [data, setData] = useState({ total: 0, items: [], matched: 0, offset: 0 });
  const [total_db, setTotalDb] = useState(0);
  const PER = 50;

  useEffect(() => {
    async function load() {
      try {
        const params = new URLSearchParams({ rule_set: which, page, per_page: PER });
        if (search) params.append('search', search);
        const res = await fetch(`${API}/api/rules/cghs?${params}`);
        if (res.ok) {
          const d = await res.json();
          setData({ total: d.total, items: d.items || [], matched: d.total, offset: (page - 1) * PER });
          setTotalDb(d.total);
        }
      } catch {}
    }
    load();
  }, [which, search, page]);

  const nPages = Math.max(1, Math.ceil(data.total / PER));

  return (
    <div className="card">
      <h3>{which === 'old' ? 'CGHS Old Rates (Mumbai 2010)' : 'CGHS New Rates (Revised 2025 Office Memorandum)'}</h3>
      <p className="muted small">
        Used automatically for claims with admission date{' '}
        {which === 'old' ? 'strictly before the new rates effective date.' : 'on or after the new rates effective date.'}
        {' '}({data.total} rows total).
      </p>
      <form className="filter-form" style={{ marginTop: 12 }} onSubmit={e => { e.preventDefault(); setSearch(q); setPage(1); }}>
        <label><span>Search</span>
          <input type="text" value={q} onChange={e => setQ(e.target.value)} placeholder="e.g. coronary angiography" />
        </label>
        <label><span>Page</span>
          <input type="number" min="1" value={page} onChange={e => setPage(Math.max(1, Number(e.target.value)))} style={{ width: 80 }} />
        </label>
        <div className="filter-buttons">
          <button type="submit" className="btn-primary-small">Search</button>
          <button type="button" className="btn-link-small" onClick={() => { setQ(''); setSearch(''); setPage(1); }}>Clear</button>
        </div>
      </form>
      {data.items.length > 0 ? (
        <>
          <table className="data-table" style={{ marginTop: 12 }}>
            <thead>
              <tr>
                <th>SNo</th><th>Code</th><th>Procedure</th>
                <th className="num">NABH (Rs)</th><th className="num">Non-NABH (Rs)</th>
                <th className="num">Super-Specialty</th><th>Classification</th><th>Pg</th>
              </tr>
            </thead>
            <tbody>
              {data.items.map((r, i) => (
                <tr key={i}>
                  <td className="muted small">{r.sl_no || '—'}</td>
                  <td className="muted small">{r.cghs_code || '—'}</td>
                  <td>{r.procedure_name}</td>
                  <td className="num">{r.rate_nabh_inr != null ? r.rate_nabh_inr.toLocaleString('en-IN') : '—'}</td>
                  <td className="num">{r.rate_non_nabh_inr != null ? r.rate_non_nabh_inr.toLocaleString('en-IN') : '—'}</td>
                  <td className="num">{r.rate_super_specialty_inr != null ? r.rate_super_specialty_inr.toLocaleString('en-IN') : '—'}</td>
                  <td className="muted small">{r.speciality_classification || '—'}</td>
                  <td className="muted small">{r.source_page || '—'}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <p className="muted small" style={{ marginTop: 8 }}>
            Showing rows {data.offset + 1}–{data.offset + data.items.length} of {data.matched}.
            {nPages > 1 && <>
              {' '}Page {page} / {nPages}.
              {page > 1 && <button className="btn-link-small" onClick={() => setPage(p => p - 1)}>« Prev</button>}
              {page < nPages && <button className="btn-link-small" onClick={() => setPage(p => p + 1)}>Next »</button>}
            </>}
          </p>
        </>
      ) : (
        <p className="muted">No rows match the current search.</p>
      )}
    </div>
  );
}

function TabNPA({ isAdmin, showFlash }) {
  const [versions, setVersions] = useState([]);
  const [items, setItems] = useState([]);
  const [nppaPager, setNppaPager] = useState({ page: 1, total: 0, per_page: 50, list_label: '' });
  const [nppaQ, setNppaQ] = useState('');
  const [nppaSearch, setNppaSearch] = useState('');
  const [nppaPage, setNppaPage] = useState(1);

  useEffect(() => {
    fetch(`${API}/api/nppa/versions`).then(r => r.json()).then(d => setVersions(d.versions || [])).catch(() => {});
  }, []);

  useEffect(() => {
    async function load() {
      const params = new URLSearchParams({ page: nppaPage });
      if (nppaSearch) params.append('q', nppaSearch);
      const res = await fetch(`${API}/api/nppa/items?${params}`);
      if (res.ok) {
        const d = await res.json();
        setItems(d.items || []);
        setNppaPager({ page: d.page, total: d.total, per_page: d.per_page, list_label: d.list_label });
      }
    }
    load();
  }, [nppaSearch, nppaPage]);

  async function revertVersion(versionId, label) {
    if (!confirm(`Revert ${label}? New claims will fall back to the next applicable list.`)) return;
    const res = await fetch(`${API}/api/nppa/revert/${versionId}`, { method: 'POST' });
    if (res.ok) { showFlash('Reverted.', 'ok'); fetch(`${API}/api/nppa/versions`).then(r => r.json()).then(d => setVersions(d.versions || [])); }
    else showFlash('Revert failed.', 'error');
  }

  const nppaTotalPages = Math.max(1, Math.ceil(nppaPager.total / nppaPager.per_page));

  return (
    <>
      {isAdmin && (
        <div className="card">
          <h3>Upload New NPPA Price List</h3>
          <p className="muted small">
            PDF will be processed locally with our table extractor (no external service required).
            Typical PDF (≈ 800 pages) takes ~2 minutes. New claims with admission date ≥ the
            effective-from date will use this list automatically.
          </p>
          <form className="nppa-upload-form" onSubmit={async e => {
            e.preventDefault();
            const fd = new FormData(e.target);
            const res = await fetch(`${API}/api/nppa/upload`, { method: 'POST', body: fd });
            if (res.ok) showFlash('NPPA list uploaded.', 'ok');
            else showFlash('Upload failed.', 'error');
          }}>
            <label><span>NPPA Price List PDF</span><input type="file" name="nppa_pdf" accept=".pdf" required /></label>
            <label><span>Effective From (YYYY-MM-DD)</span><input type="date" name="effective_from" required /></label>
            <label><span>Note (optional)</span><input type="text" name="note" placeholder="e.g. quarterly revision" /></label>
            <button type="submit" className="btn-primary">Upload &amp; Extract</button>
          </form>
        </div>
      )}

      <div className="card">
        <h3>NPPA Version History</h3>
        <table className="data-table">
          <thead>
            <tr>
              <th>Label</th><th>Effective From</th><th className="num">Rows</th>
              <th>Uploaded By</th><th>Uploaded At</th><th>Status</th>
              {isAdmin && <th></th>}
            </tr>
          </thead>
          <tbody>
            {versions.length === 0 ? (
              <tr><td colSpan={isAdmin ? 7 : 6} className="muted">No NPPA versions recorded yet.</td></tr>
            ) : versions.map(v => (
              <tr key={v.id}>
                <td><strong>{v.label}</strong></td>
                <td>{v.effective_from}</td>
                <td className="num">{v.rows_extracted || '—'}</td>
                <td>{v.uploaded_by || '—'}</td>
                <td className="muted small">{v.uploaded_at}</td>
                <td>
                  {v.is_active
                    ? <span className="job-status badge-ok">active</span>
                    : <span className="job-status badge-cancelled">inactive (since {v.superseded_at || '?'})</span>}
                </td>
                {isAdmin && <td>
                  {v.is_active && (
                    <button className="btn-danger-small" onClick={() => revertVersion(v.id, v.label)}>Revert</button>
                  )}
                </td>}
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <div className="card">
        <h3>NPPA Items (Active List)</h3>
        <form id="nppaSearch" className="filter-form" style={{ marginBottom: 12 }} onSubmit={e => { e.preventDefault(); setNppaSearch(nppaQ); setNppaPage(1); }}>
          <label><span>Search</span>
            <input type="text" value={nppaQ} onChange={e => setNppaQ(e.target.value)} placeholder="e.g. paracetamol, amoxicillin" />
          </label>
          <div className="filter-buttons">
            <button type="submit" className="btn-primary-small">Search</button>
            <button type="button" className="btn-link-small" onClick={() => { setNppaQ(''); setNppaSearch(''); setNppaPage(1); }}>Clear</button>
          </div>
        </form>
        {items.length === 0 ? (
          <p className="muted">No items.</p>
        ) : (
          <>
            <table className="data-table">
              <thead>
                <tr><th>Sl.No</th><th>Medicine</th><th>Strength</th><th>Unit</th><th className="num">Ceiling Price (Rs)</th><th>p.</th></tr>
              </thead>
              <tbody>
                {items.map((it, i) => (
                  <tr key={i}>
                    <td>{it.sl_no}</td>
                    <td>{it.medicine_name}</td>
                    <td>{it.strength_raw || ''}</td>
                    <td>{it.unit_packaging || ''}</td>
                    <td className="num">{Number(it.ceiling_price_inr).toFixed(2)}</td>
                    <td className="muted small">{it.source_page}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            <div className="pager">
              <button className="btn-link-small" disabled={nppaPage <= 1} onClick={() => setNppaPage(p => p - 1)}>← Prev</button>
              <span className="muted small">Page {nppaPager.page} of {nppaTotalPages} ({nppaPager.total} items in list <strong>{nppaPager.list_label}</strong>)</span>
              <button className="btn-link-small" disabled={nppaPage >= nppaTotalPages} onClick={() => setNppaPage(p => p + 1)}>Next →</button>
            </div>
          </>
        )}
      </div>
    </>
  );
}

function TabSystem() {
  const [status, setStatus] = useState(null);

  useEffect(() => {
    fetch(`${API}/api/system/status`).then(r => r.json()).then(setStatus).catch(() => {});
  }, []);

  return (
    <div className="card">
      <h3>Validation Engine Status</h3>
      <table className="kv-table">
        <tbody>
          <tr><th>Engine Type</th><td><span className="verdict-pill verdict-ok">Rule-Based (Local)</span></td></tr>
          <tr><th>External AI</th><td><span className="verdict-pill verdict-info">None (Zero Hallucination Mode)</span></td></tr>
          <tr><th>CGHS DB (New)</th><td>{status?.cghs_new_ok ? <span className="verdict-pill verdict-ok">Available</span> : <span className="verdict-pill verdict-info">Not Found</span>}</td></tr>
          <tr><th>CGHS DB (Old)</th><td>{status?.cghs_old_ok ? <span className="verdict-pill verdict-ok">Available</span> : <span className="verdict-pill verdict-info">Not Found</span>}</td></tr>
          <tr><th>NPPA DB</th><td>{status?.nppa_ok ? <span className="verdict-pill verdict-ok">Available</span> : <span className="verdict-pill verdict-info">Not Found</span>}</td></tr>
          <tr><th>Active NPPA List</th><td>{status?.active_nppa_label || '—'}</td></tr>
          <tr><th>Backend Version</th><td>{status?.version || '—'}</td></tr>
        </tbody>
      </table>
      <p className="muted small" style={{ marginTop: 12 }}>
        This system uses a purely rule-based validation engine. All decisions follow ESIC / CGHS / NPPA
        guidelines exactly. No AI or external service is used for validation decisions.
      </p>
    </div>
  );
}

// ── Admin: Users Page ─────────────────────────────────────────────────────────

function UsersPage({ user, showFlash }) {
  const [users, setUsers] = useState([]);

  useEffect(() => {
    fetch(`${API}/api/users`).then(r => r.json()).then(setUsers).catch(() => {});
  }, []);

  async function changePassword(username, e) {
    e.preventDefault();
    const fd = new FormData(e.target);
    const password = fd.get('new_password');
    const res = await fetch(`${API}/api/users/${username}/change-password`, {
      method: 'POST',
      headers: apiHeaders(user),
      body: JSON.stringify({ password })
    });
    if (res.ok) { showFlash(`Password changed for ${username}.`, 'ok'); e.target.reset(); }
    else showFlash('Change failed.', 'error');
  }

  return (
    <>
      <div className="page-header">
        <h1>Users</h1>
        <p className="muted">Only the admin can change passwords. Operators must request changes from the admin.</p>
      </div>
      <div className="card">
        <table className="data-table">
          <thead>
            <tr>
              <th>Username</th><th>Role</th><th>Created</th><th>Last Login</th><th>Change Password</th>
            </tr>
          </thead>
          <tbody>
            {users.map(u => (
              <tr key={u.username}>
                <td><strong>{u.username}</strong></td>
                <td><span className={`badge badge-${u.role}`}>{u.role}</span></td>
                <td>{fmtIST(u.created_at)}</td>
                <td>{u.last_login ? fmtIST(u.last_login) : 'never'}</td>
                <td>
                  <form className="inline-form" onSubmit={e => changePassword(u.username, e)} autoComplete="off">
                    <input type="password" name="new_password" placeholder="new password" required minLength="6" />
                    <button type="submit" className="btn-small">Set</button>
                  </form>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  );
}

// ── Admin: Audit Log Page ─────────────────────────────────────────────────────

function AuditPage({ user }) {
  const [rows, setRows] = useState([]);
  const [users, setUsers] = useState([]);
  const [actions, setActions] = useState([]);
  const [filters, setFilters] = useState({ user: '', action: '', since: '', until: '' });
  const [applied, setApplied] = useState({});

  useEffect(() => {
    fetch(`${API}/api/users`).then(r => r.json()).then(d => setUsers(d.map(u => u.username))).catch(() => {});
  }, []);

  useEffect(() => {
    async function load() {
      const params = new URLSearchParams();
      if (applied.user) params.append('username', applied.user);
      if (applied.action) params.append('action', applied.action);
      if (applied.since) params.append('since', applied.since);
      if (applied.until) params.append('until', applied.until);
      const res = await fetch(`${API}/api/audit-logs?${params}`);
      if (res.ok) {
        const d = await res.json();
        setRows(d);
        const acts = [...new Set(d.map(r => r.action).filter(Boolean))].sort();
        setActions(acts);
      }
    }
    load();
  }, [applied]);

  return (
    <>
      <div className="page-header">
        <h1>Audit Log</h1>
        <p className="muted">All GUI actions are recorded here. Admin-only.</p>
      </div>

      <div className="card">
        <form className="filter-form" onSubmit={e => { e.preventDefault(); setApplied({ ...filters }); }}>
          <label>
            <span>User</span>
            <select value={filters.user} onChange={e => setFilters(p => ({ ...p, user: e.target.value }))}>
              <option value="">— any —</option>
              {users.map(u => <option key={u} value={u}>{u}</option>)}
            </select>
          </label>
          <label>
            <span>Action</span>
            <select value={filters.action} onChange={e => setFilters(p => ({ ...p, action: e.target.value }))}>
              <option value="">— any —</option>
              {actions.map(a => <option key={a} value={a}>{a}</option>)}
            </select>
          </label>
          <label>
            <span>Since</span>
            <input type="date" value={filters.since} onChange={e => setFilters(p => ({ ...p, since: e.target.value }))} />
          </label>
          <label>
            <span>Until</span>
            <input type="date" value={filters.until} onChange={e => setFilters(p => ({ ...p, until: e.target.value }))} />
          </label>
          <div className="filter-buttons">
            <button type="submit" className="btn-primary-small">Filter</button>
            <button type="button" className="btn-link-small" onClick={() => {
              setFilters({ user: '', action: '', since: '', until: '' });
              setApplied({});
            }}>Clear</button>
          </div>
        </form>
      </div>

      <div className="card">
        <table className="data-table">
          <thead>
            <tr>
              <th>Timestamp (UTC)</th><th>User</th><th>Action</th><th>Target</th><th>Result</th><th>IP</th><th>Details</th>
            </tr>
          </thead>
          <tbody>
            {rows.length === 0 ? (
              <tr><td colSpan="7" className="muted">No audit entries match the filters.</td></tr>
            ) : rows.map(r => (
              <tr key={r.id}>
                <td className="muted small">{fmtIST(r.timestamp)}</td>
                <td><strong>{r.username}</strong></td>
                <td><span className="action-tag">{r.action}</span></td>
                <td>{r.target || '—'}</td>
                <td><span className={`result-tag result-${r.result}`}>{r.result || 'success'}</span></td>
                <td className="muted small">{r.ip_address || '-'}</td>
                <td className="muted small audit-details">{r.details || ''}</td>
              </tr>
            ))}
          </tbody>
        </table>
        <p className="muted small" style={{ marginTop: 10 }}>{rows.length} row(s) shown (max 500).</p>
      </div>
    </>
  );
}


// ── TabAPIKey Component ───────────────────────────────────────────────────────

function TabAPIKey({ isAdmin, showFlash }) {
  const [status, setStatus] = useState(null);
  const [modalOpen, setModalOpen] = useState(false);
  const [pw, setPw] = useState('');
  const [pwError, setPwError] = useState('');
  const [editStage, setEditStage] = useState(false);
  const [apiKey, setApiKey] = useState('');
  const [saveError, setSaveError] = useState('');

  async function loadStatus() {
    try {
      const res = await fetch(`${API}/api/admin/apikey/status`);
      if (res.ok) {
        const d = await res.json();
        setStatus(d);
      }
    } catch {}
  }

  useEffect(() => { loadStatus(); }, []);

  async function handleVerify(e) {
    e.preventDefault();
    setPwError('');
    try {
      const res = await fetch(`${API}/api/admin/apikey/verify`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ password: pw })
      });
      const d = await res.json();
      if (d.ok) {
        setEditStage(true);
      } else {
        setPwError(d.error || 'Verification failed');
      }
    } catch (err) {
      setPwError('Network error: ' + err.message);
    }
  }

  async function handleSave(e) {
    e.preventDefault();
    setSaveError('');
    if (!apiKey.trim()) {
      setSaveError('API Key cannot be empty');
      return;
    }
    try {
      const res = await fetch(`${API}/api/admin/apikey/save`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ password: pw, api_key: apiKey.trim() })
      });
      const d = await res.json();
      if (d.ok) {
        showFlash('Gemini API Key saved successfully.', 'ok');
        setModalOpen(false);
        setPw('');
        setApiKey('');
        setEditStage(false);
        loadStatus();
      } else {
        setSaveError(d.error || 'Save failed');
      }
    } catch (err) {
      setSaveError('Network error: ' + err.message);
    }
  }

  if (!status) return <p className="muted">Loading status…</p>;

  return (
    <>
      <div className="card">
        <h3>Validation Key</h3>
        <table className="kv-table">
          <tbody>
            <tr>
              <th>Status</th>
              <td>
                {status.present ? (
                  <span className="verdict-pill verdict-ok">Configured</span>
                ) : (
                  <span className="verdict-pill verdict-info">Not set</span>
                )}
              </td>
            </tr>
            <tr>
              <th>Key (masked)</th>
              <td>
                {status.present && status.last4 ? (
                  <code>••••••••••••••••••••••••{status.last4}</code>
                ) : (
                  <span className="muted">—</span>
                )}
              </td>
            </tr>
            <tr>
              <th>Last updated</th>
              <td className="muted small">{status.updated_at || '—'}</td>
            </tr>
            <tr>
              <th>Last updated by</th>
              <td className="muted small">{status.updated_by || '—'}</td>
            </tr>
          </tbody>
        </table>
        {isAdmin && (
          <button 
            type="button" 
            className="btn-primary" 
            style={{ marginTop: '14px' }}
            onClick={() => {
              setPw('');
              setPwError('');
              setApiKey('');
              setSaveError('');
              setEditStage(false);
              setModalOpen(true);
            }}
          >
            {status.present ? 'Edit Key' : 'Set Key'}
          </button>
        )}
      </div>

      {modalOpen && (
        <div className="modal" onClick={e => { if (e.target.classList.contains('modal-backdrop')) setModalOpen(false); }}>
          <div className="modal-backdrop" />
          <div className="modal-window">
            <div className="modal-header">
              <h3>{editStage ? 'Set Gemini API Key' : 'Authenticate'}</h3>
              <button className="modal-close" onClick={() => setModalOpen(false)}>&times;</button>
            </div>
            <div className="modal-body">
              {!editStage ? (
                <div>
                  <p className="muted small">Enter the admin password to view or change the API key.</p>
                  <form onSubmit={handleVerify} autoComplete="off">
                    <label className="muted small" style={{ display: 'block', marginBottom: '8px' }}>
                      <span>Admin password</span>
                      <input 
                        type="password" 
                        value={pw} 
                        onChange={e => setPw(e.target.value)} 
                        required 
                        autoFocus
                        style={{ width: '100%', padding: '8px', marginTop: '4px', boxSizing: 'border-box' }}
                      />
                    </label>
                    {pwError && <div className="flash flash-error" style={{ margin: '8px 0' }}>{pwError}</div>}
                    <div style={{ marginTop: '12px', display: 'flex', gap: '10px' }}>
                      <button type="submit" className="btn-primary">Verify</button>
                      <button type="button" className="btn-link-small" onClick={() => setModalOpen(false)}>Cancel</button>
                    </div>
                  </form>
                </div>
              ) : (
                <div>
                  <p className="muted small">Enter the new Gemini API key. Save replaces the existing key.</p>
                  <form onSubmit={handleSave} autoComplete="off">
                    <label className="muted small" style={{ display: 'block', marginBottom: '8px' }}>
                      <span>Gemini API Key</span>
                      <input 
                        type="text" 
                        value={apiKey} 
                        onChange={e => setApiKey(e.target.value)} 
                        required 
                        autoFocus
                        placeholder="AIzaSy..."
                        style={{ width: '100%', padding: '8px', marginTop: '4px', fontFamily: 'monospace', boxSizing: 'border-box' }}
                      />
                    </label>
                    {saveError && <div className="flash flash-error" style={{ margin: '8px 0' }}>{saveError}</div>}
                    <div style={{ marginTop: '12px', display: 'flex', gap: '10px' }}>
                      <button type="submit" className="btn-primary">Save</button>
                      <button type="button" className="btn-link-small" onClick={() => setModalOpen(false)}>Cancel</button>
                    </div>
                  </form>
                </div>
              )}
            </div>
          </div>
        </div>
      )}
    </>
  );
}


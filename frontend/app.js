window.NETRA_READY.then(function () {
  const api = (path) => (window.NETRA_API_PREFIX || '') + path;
  const BASE = window.NETRA_CONFIG;
  const D = window.NETRA_DATA;
  const SRC = window.NETRA_SOURCE || { mode: 'demo' };
  const LIVE = SRC.mode === 'live';
  const KEY = LIVE ? 'netra.live.v1' : 'netra.v1'; // live reviews never mix with demo ones

  // ---------- persistence (prototype: browser storage; production: Netra API) ----------
  let store = {};
  try { store = JSON.parse(localStorage.getItem(KEY) || '{}'); } catch (e) { store = {}; }
  const save = () => { try { localStorage.setItem(KEY, JSON.stringify(store)); } catch (e) { /* private mode */ } };
  store.reviews = store.reviews || {};
  store.genderOverride = store.genderOverride || {};
  // Live: exceptions are shared on the server (auditors and Netra's routing see them); demo keeps them here.
  store.exceptions = LIVE ? D.exceptions || [] : store.exceptions || D.exceptions;
  // Who is signed in (from the server's login; a stand-in in demo). Admins change settings; only
  // auditors (QualityVP, ClinicalAuditor) mark and lock. The server enforces the same rules on its side.
  const ME = window.NETRA_ME;
  // Settings: with a server they are shared (saved on the server by an admin); in demo, this browser.
  const SERVER_CFG = !!window.NETRA_SETTINGS;
  const savedCfg = SERVER_CFG ? (window.NETRA_SETTINGS.parameters ? window.NETRA_SETTINGS : null) : store.config;
  let CFG = { ...JSON.parse(JSON.stringify(BASE)), ...(savedCfg ? JSON.parse(JSON.stringify(savedCfg)) : {}) };
  // Which parameters exist comes from config.js; a saved copy only keeps its edited fail reasons.
  // So a parameter removed in code (makeup, belt, henna) does not come back from saved settings.
  if (savedCfg) {
    const saved = Object.fromEntries((savedCfg.parameters || []).map((p) => [p.id, p]));
    CFG.parameters = JSON.parse(JSON.stringify(BASE.parameters)).map((p) => (saved[p.id] ? { ...p, failReasons: saved[p.id].failReasons } : p));
  }
  // Work type comes from TrainingAcademy; anyone it cannot place shows as "Not known" (older saved settings lack it).
  if (!CFG.categories.some((c) => c.id === 'UNK')) CFG.categories.push({ id: 'UNK', label: 'Not known' });
  // Live: locked reviews are saved on the server. A lock made before that (or while offline) that is
  // only in this browser is uploaded once the day loads, so no auditor's work is lost.
  const SERVER_REV = (LIVE && D.live.reviews) || null;
  const post = (path, body) => fetch(api(path), { method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body) }).then((r) => r.json()).catch(() => ({ ok: false, error: 'offline' }));
  const postReview = (a, review = a.review) => post('/api/review', { id: a.id, review });
  if (SERVER_REV) for (const [id, r] of Object.entries(SERVER_REV)) store.reviews[id] = r;
  for (const a of D.audits) if (store.reviews[a.id]) a.review = store.reviews[a.id];
  if (SERVER_REV && ME.auditor) {
    const mine = D.audits.filter((a) => a.review?.locked && !SERVER_REV[a.id] && a.review.by === ME.auditor);
    Promise.all(mine.map(postReview)).then((rs) => { const n = rs.filter((r) => r.ok).length; if (n) console.info(`Uploaded ${n} earlier lock(s) to the server.`); });
  }

  // One selfie, one reviewer: the first auditor to open a case holds it until they lock it (server: reviews.claim).
  // Blind calibration-sample cases are the exception: both auditors mark them, each without seeing the other.
  const CLAIMS = (LIVE && D.live.claims) || {};
  const holders = (c) => (c ? [c.by, c.second?.by].filter(Boolean) : []);

  const AUDITORS = ME.auditorNames?.length ? ME.auditorNames : BASE.auditors;
  const EM = Object.fromEntries(D.specialist.map((e) => [e.id, e]));
  const TODAY = D.today;

  // ---------- helpers ----------
  const h = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const addDays = (iso, k) => { const d = new Date(iso + 'T00:00:00'); d.setDate(d.getDate() + k); return fmtISO(d); };
  const fmtISO = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
  const nice = (iso) => new Date(iso + 'T00:00:00').toLocaleDateString('en-IN', { day: 'numeric', month: 'short' });
  const pct = (a, b) => (b ? (100 * a) / b : null);
  const fmtPct = (x, dp = 1) => (x == null ? '—' : `${x.toFixed(dp)}%`);
  const catLabel = (id) => CFG.categories.find((c) => c.id === id)?.label || id;
  const paramById = (id) => CFG.parameters.find((p) => p.id === id);
  const genderOf = (e) => store.genderOverride[e.id] || e.gender;
  // Gender 'U' (not set — Scheduler attendance has none) shows every row until the auditor sets it.
  const paramsFor = (g) => CFG.parameters.filter((p) => !p.paused && (p.gender === 'all' || g === 'U' || p.gender === g));
  const ruleFor = (p, cat) => p.ruleByCategory?.[cat] || p.rule;
  const weekStart = (iso) => { const d = new Date(iso + 'T00:00:00'); const k = (d.getDay() + 6) % 7; d.setDate(d.getDate() - k); return fmtISO(d); };
  const download = (name, rows) => {
    const csv = rows.map((r) => r.map((c) => `"${String(c ?? '').replace(/"/g, '""')}"`).join(',')).join('\n');
    const a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob([csv], { type: 'text/csv' }));
    a.download = name; a.click();
  };

  // Matched on employee id, so an exception holds on every day (Scheduler's schedule id changes).
  // Shift: Scheduler's label per case (an FieldSpecialist can work two shifts in a day). "Unknown" has no cut-off.
  const shiftsOf = (a) => a.shifts || [a.shift];
  const shiftText = (a) => shiftsOf(a).join(' + ');
  // A case's cut-off: ServiceHub has its own shift timings (config shiftsByCategory), everyone else the shift's.
  const cutoff = (a) => (CFG.shiftsByCategory || {})[a.category]?.[a.shift]?.deadline || CFG.shifts[a.shift]?.deadline || '—';
  const inShifts = (a, f) => !f.shifts.length || shiftsOf(a).some((s) => f.shifts.includes(s));
  // Search by name (any part) or employee ID.
  const findEm = (q) => { q = (q || '').trim().toLowerCase(); return !q ? D.specialist
    : D.specialist.filter((e) => (e.name || '').toLowerCase().includes(q) || String(e.empId || '').toLowerCase().includes(q)); };

  const activeException = (specialistId, paramId, date, empId = EM[specialistId]?.empId) =>
    store.exceptions.find((x) => (x.empId && empId ? String(x.empId) === String(empId) : x.specialistId === specialistId)
      && x.paramId === paramId && x.from <= date && date <= x.to);

  // Which parameters are exempt for this selfie, shown above the marks so the auditor knows before starting.
  const exNote = (a) => {
    const xs = paramsFor(genderOf(EM[a.specialistId])).map((p) => [p, activeException(a.specialistId, p.id, a.date)]).filter(([, x]) => x);
    return xs.length ? `<div class="note exnote"><span class="pill exempt">Exception</span> ${xs.map(([p, x]) => `<b>${h(p.label)}</b> is exempt (${h(x.type)}, till ${nice(x.to)}, approved by ${h(x.approvedBy)})`).join('; ')}. Do not mark ${xs.length > 1 ? 'these' : 'it'}; check the rest as usual.</div>` : '';
  };

  // The review this auditor sees: on a double-reviewed sample case, their own — never the other auditor's calls.
  const myRev = (a) => (S.me && a.queue === 'sample' && a.review?.locked && a.review.by !== S.me
    ? (a.review.second?.by === S.me ? a.review.second : null) : a.review);
  // Who else holds this case, if this auditor cannot take it.
  const takenBy = (a) => {
    if (!LIVE || !S.me || myRev(a)?.locked) return null;
    const hs = holders(CLAIMS[a.id]);
    if (!hs.length || hs.includes(S.me) || (a.queue === 'sample' && hs.length < 2)) return null;
    return hs[0];
  };

  const uploadMissed = (a) => a.upload.status === 'none' || a.upload.status === 'late';

  // ---------- calibration ----------
  function calStats(audits) {
    const byDate = {}, byParam = {}, byAud = {};
    const conf = { pass: { pass: 0, fail: 0, cant: 0 }, fail: { pass: 0, fail: 0, cant: 0 }, cant: { pass: 0, fail: 0, cant: 0 } };
    const bump = (o, k, m) => { o[k] = o[k] || { n: 0, a: 0 }; o[k].n++; o[k].a += m ? 1 : 0; };
    let n = 0, agree = 0;
    for (const a of audits) {
      if (!a.review?.locked) continue;
      for (const [pid, ai] of Object.entries(a.ai)) {
        if (paramById(pid)?.paused || activeException(a.specialistId, pid, a.date, a.empId)) continue; // paused: left out, old reviews too
        const hv = a.review.verdicts[pid]?.v;
        if (!hv) continue;
        conf[ai.v][hv]++;
        if (ai.v !== 'cant' && hv !== 'cant') {
          const m = ai.v === hv; n++; agree += m ? 1 : 0;
          bump(byDate, a.date, m); bump(byParam, pid, m); bump(byAud, a.review.by, m);
        }
      }
    }
    return { n, agree, pct: pct(agree, n), byDate, byParam, byAud, conf };
  }

  // Admins: locked reviews from earlier days (server), so the score is not just the day on screen.
  let GATE_HIST = [];
  function gateStatus(endDate = TODAY) {
    const from = addDays(endDate, -(CFG.calibration.windowDays - 1));
    const s = calStats(D.audits.concat(GATE_HIST).filter((a) => a.date >= from && a.date <= endDate));
    const met = s.pct != null && s.pct >= CFG.calibration.gatePct && s.n >= CFG.calibration.minParamsInWindow;
    return { ...s, from, to: endDate, met };
  }
  let GATE = gateStatus();

  // Before the gate: every AI fail goes to a human. After: AI results go out directly; only not-clear + sample stay.
  const inQueue = (a) => a.queue === 'live' || a.queue === 'cant' || a.queue === 'sample' || a.queue === 'exempt' || (a.queue === 'fail' && !GATE.met);

  function outcome(a) {
    if (uploadMissed(a)) return 'missed';
    if (inQueue(a) && !a.review?.locked) return 'pending';
    const params = paramsFor(genderOf(EM[a.specialistId]));
    let fail = false, cant = false;
    for (const p of params) {
      if (activeException(a.specialistId, p.id, a.date)) continue;
      const v = a.review?.locked ? a.review.verdicts[p.id]?.v : a.ai[p.id]?.v;
      if (v === 'fail') fail = true; else if (v === 'cant') cant = true;
    }
    return fail ? 'fail' : cant ? 'cant' : 'pass';
  }

  // One result per selfie: Pass / Fail / Not clear (or Not uploaded / Late). No amounts — the tool only informs.
  const resultLabel = { pass: 'Pass', fail: 'Fail', cant: 'Not clear', none: 'Not uploaded', late: 'Uploaded late' };
  function resultFor(a) {
    const e = EM[a.specialistId];
    const base = { auditId: a.id, date: a.date, specialistId: e.id, name: e.name, empId: e.empId, city: a.city, category: a.category, shift: shiftText(a) };
    if (uploadMissed(a)) {
      const dl = cutoff(a);
      return { ...base, result: a.upload.status, details: a.upload.status === 'late' ? `Uploaded at ${a.upload.photos[0].at} (cut-off ${dl})` : `No selfie by cut-off ${dl}`, source: 'System' };
    }
    const human = a.review?.locked;
    if (!human && inQueue(a)) return null; // still waiting for a person
    const fails = [], unclear = [];
    for (const p of paramsFor(genderOf(e))) {
      if (activeException(e.id, p.id, a.date)) continue;
      const x = human ? a.review.verdicts[p.id] : a.ai[p.id];
      if (x?.v === 'fail') fails.push(`${p.label}: ${(human ? x.reasons || [] : [x.reason]).filter(Boolean).join(', ') || 'fail'}`);
      else if (x?.v === 'cant') unclear.push(`${p.label}${human && x.cantReason ? ` (${x.cantReason === 'Other' ? x.other || 'Other' : x.cantReason})` : ''}`);
    }
    const result = fails.length ? 'fail' : unclear.length ? 'cant' : 'pass';
    const details = [fails.length ? 'Failed — ' + fails.join('; ') : '', unclear.length ? 'Not clear — ' + unclear.join('; ') : ''].filter(Boolean).join(' · ') || 'All parameters passed';
    return { ...base, result, details, source: human ? `Auditor (${a.review.by})` : 'Netra AI' };
  }

  const VIEWS_KEYS = ['calibrate', 'dashboard', 'uploads', 'scores', 'results', 'exceptions', 'settings'];

  // ---------- UI state ----------
  const defaultFilter = (from, to) => ({ category: 'ALL', city: 'ALL', shifts: [], from, to, q: '' });
  const S = {
    gal: null, galDays: {}, // Calibration: the parameter whose failed selfies are open, and days already loaded
    session: { durs: [] },                              // seconds per locked selfie, this browser session only
    tab: VIEWS_KEYS.includes(location.hash.slice(1)) ? location.hash.slice(1) : 'calibrate',
    me: ME.auditor || null,                              // null = view only
    f: {
      calibrate: { ...defaultFilter(TODAY, TODAY), queue: 'open' },
      dashboard: defaultFilter(addDays(TODAY, -13), TODAY),
      uploads: defaultFilter(TODAY, TODAY),
      scores: { ...defaultFilter(TODAY, TODAY), period: 'week' },
      results: defaultFilter(addDays(TODAY, -6), TODAY),
    },
    selected: null,
    drafts: {},
    errors: {},
    bulkCant: CFG.cantTellReasons[0],
    exForm: { specialistId: '', paramId: '', type: 'Religious', note: '', from: TODAY, days: 30, approvedBy: '' }, exDel: null,
    toast: '',
  };

  // Search matches the FieldSpecialist's name (any part) or employee ID.
  const matchesQ = (a, q) => {
    q = (q || '').trim().toLowerCase(); if (!q) return true;
    const e = EM[a.specialistId] || {};
    return (e.name || '').toLowerCase().includes(q) || String(e.empId || '').toLowerCase().includes(q);
  };
  const inFilter = (a, f) => a.date >= f.from && a.date <= f.to && (f.category === 'ALL' || a.category === f.category) && (f.city === 'ALL' || a.city === f.city) && inShifts(a, f) && matchesQ(a, f.q);

  // ---------- shared pieces ----------
  function filterBar(key, opts = {}) {
    const f = S.f[key];
    const shiftChips = Object.keys(CFG.shifts).map((s) => `<button class="chip ${f.shifts.includes(s) ? 'on' : ''}" data-act="shift" data-k="${key}" data-v="${s}">${s}</button>`).join('');
    return `<div class="filters">
      <label class="search">Search<span class="sbox"><svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="11" cy="11" r="7"/><path d="M20 20l-4-4"/></svg><input type="search" autocomplete="off" spellcheck="false" data-act="search" data-k="${key}" value="${h(f.q || '')}" placeholder="FieldSpecialist name or employee ID" aria-label="Search by FieldSpecialist name or employee ID"><kbd>/</kbd></span></label>
      <label>Category<select data-act="filter" data-k="${key}" data-f="category"><option value="ALL">All categories</option>${CFG.categories.map((c) => `<option value="${c.id}" ${f.category === c.id ? 'selected' : ''}>${c.label}</option>`).join('')}</select></label>
      ${opts.noDates ? '' : `<label>From<input type="date" data-act="filter" data-k="${key}" data-f="from" value="${f.from}" max="${TODAY}"></label>
      <label>To<input type="date" data-act="filter" data-k="${key}" data-f="to" value="${f.to}" max="${TODAY}"></label>`}
      <label>City<select data-act="filter" data-k="${key}" data-f="city"><option value="ALL">All cities</option>${CFG.cities.map((c) => `<option ${f.city === c ? 'selected' : ''}>${c}</option>`).join('')}</select></label>
      <div class="shiftbox"><span>Shift</span><button class="chip ${f.shifts.length ? '' : 'on'}" data-act="shift" data-k="${key}" data-v="ALL">All shifts</button>${shiftChips}</div>
      ${opts.extra || ''}
    </div>`;
  }

  const verdictPill = (v) => v ? `<span class="pill ${v}">${{ pass: 'Pass', fail: 'Fail', cant: 'Not clear', exempt: 'Exempt' }[v]}</span>` : '<span class="muted">—</span>';
  const kpi = (label, value, sub = '', cls = '') => `<div class="kpi ${cls}"><div class="kpi-l">${label}</div><div class="kpi-v">${value}</div><div class="kpi-s">${sub}</div></div>`;

  // ---------- TAB 1: calibration queue ----------
  const queueLabel = { cant: 'Netra not clear', fail: 'Netra fail', sample: 'Calibration sample', live: 'Not AI-audited yet — mark by hand' };

  const initials = (name) => name.split(/\s+/).filter(Boolean).slice(0, 2).map((w) => w[0]).join('').toUpperCase();

  function tabCalibrate() {
    const f = S.f.calibrate;
    const inQ = D.audits.filter((a) => inQueue(a) && inFilter(a, f));
    const others = inQ.filter(takenBy);                  // opened by the other auditor: theirs, not shown here
    const all = inQ.filter((a) => !takenBy(a));
    const open = all.filter((a) => !myRev(a)?.locked);
    const list = f.queue === 'open' ? open : f.queue === 'done' ? all.filter((a) => myRev(a)?.locked) : all;
    const order = { live: 0, cant: 0, fail: 1, exempt: 1, sample: 2 };
    // Same day and queue: earliest selfie first, across all cities (the roster arrives city by city, which put
    // only Bengaluru on top).
    const upAt = (a) => a.upload.photos[0]?.at || '99:99';
    list.sort((x, y) => (x.date < y.date ? 1 : x.date > y.date ? -1 : order[x.queue] - order[y.queue] || upAt(x).localeCompare(upAt(y)) || x.city.localeCompare(y.city)));
    if (!S.selected || (!list.find((a) => a.id === S.selected) && S.selected !== S.justLocked)) S.selected = list[0]?.id || null;
    const sel = D.audits.find((a) => a.id === S.selected);

    const extra = `<label>Queue<select data-act="filter" data-k="calibrate" data-f="queue">
      <option value="open" ${f.queue === 'open' ? 'selected' : ''}>To review (${open.length})</option>
      <option value="done" ${f.queue === 'done' ? 'selected' : ''}>Locked (${all.length - open.length})</option>
      <option value="all" ${f.queue === 'all' ? 'selected' : ''}>All (${all.length})</option></select></label>`;

    // 3D stack: the selfie on screen in front, the next four leaning back into the distance.
    const at = Math.max(0, list.findIndex((a) => a.id === S.selected));
    const stack = (sel && !list.includes(sel) ? [sel, ...list] : list.slice(at)).slice(0, 5);
    const cards = stack.map((a, k) => {
      const e = EM[a.specialistId];
      return `<button class="qcard d${k} ${myRev(a)?.locked ? 'done' : ''}" data-act="select" data-id="${a.id}" aria-label="Open ${h(e.name)}">
        ${k === 0 ? `<span class="now">${myRev(a)?.locked ? 'LOCKED' : 'NOW'}</span>` : ''}
        <b>${h(e.name)}</b><span>${h(a.city)} · ${a.upload.photos[0]?.at || '—'}${a.upload.status === 'one' ? ' · 1 photo' : ''}</span></button>`;
    }).join('');
    const flat = list.slice(0, 400).map((a) => `<button class="qrow ${a.id === S.selected ? 'sel' : ''} ${myRev(a)?.locked ? 'done' : ''}" data-act="select" data-id="${a.id}">
      <span class="qdot"></span><span class="qn">${h(EM[a.specialistId].name)}</span><span class="qc">${h(a.city)}</span></button>`).join('');

    // Search also finds FieldSpecialist who are not waiting for a person, so an admin can check them (e.g. an exception).
    const why = (a) => (a.upload.status === 'none' ? 'No selfie this day' : a.upload.status === 'late' ? 'Uploaded late'
      : a.queue === 'fail' ? 'Netra fail (sent out directly)' : 'Netra passed: not sent to a person');
    const elsewhere = f.q ? D.audits.filter((a) => !inQueue(a) && inFilter(a, f)) : [];
    const lookup = elsewhere.slice(0, 20).map((a) => {
      const e = EM[a.specialistId];
      const exs = paramsFor(genderOf(e)).map((p) => [p, activeException(e.id, p.id, a.date)]).filter(([, x]) => x)
        .map(([p, x]) => `<span class="pill exempt">Exempt</span> ${h(p.label)} till ${nice(x.to)}`).join('<br>');
      return `<div class="qrow look"><span class="qn">${h(e.name)} <span class="muted">· ${h(e.empId)}</span></span><span class="qc">${why(a)}</span>${exs ? `<div class="pnote">${exs}</div>` : ''}</div>`;
    }).join('');

    if (sel) setTimeout(() => holdCase(sel));
    return `${filterBar('calibrate', { extra })}
      ${LIVE ? (ME.admin ? aiPanel() : '') : `<div class="gatebar ${GATE.met ? 'met' : ''}">
        <div><b>Netra vs auditor (last ${CFG.calibration.windowDays} days): ${fmtPct(GATE.pct)}</b> on ${GATE.n.toLocaleString('en-IN')} parameter calls · target ${CFG.calibration.gatePct}%</div>
        <div class="muted">${GATE.met ? 'Gate met — Netra results now go out directly; people only see not-clear selfies + the daily sample.' : 'Until the gate is met, every Netra fail and not-clear selfie plus a ' + CFG.calibration.samplePct + '% random sample of passes comes here.'}</div>
      </div>`}
      <div class="cockpit">
        <aside class="q3d" aria-label="Queue">
          <div class="qhead"><h2>Queue</h2><span><b>${open.length}</b> left${others.length ? ` · ${others.length} with ${h([...new Set(others.map(takenBy))].join(', '))}` : ''}</span></div>
          ${f.city === 'ALL' && open.length ? `<div class="muted qcities">${Object.entries(open.reduce((m, a) => ((m[a.city] = (m[a.city] || 0) + 1), m), {})).sort((p, q) => q[1] - p[1]).map(([c, n]) => `${h(c)} ${n}`).join(' · ')}</div>` : ''}
          <div class="qbar" role="img" aria-label="${all.length - open.length} of ${all.length} locked"><i style="width:${all.length ? (100 * (all.length - open.length)) / all.length : 0}%"></i></div>
          ${sessionCard()}
          <div class="stack">${cards || '<div class="empty">Nothing in this queue for these filters.</div>'}</div>
          ${list.length ? `<details class="qall"><summary>All in queue (${list.length})</summary><div class="qlist">${flat}</div></details>` : ''}
          ${lookup ? `<details class="qall" open><summary>Not waiting for review (${elsewhere.length})</summary><div class="qlist">${lookup}</div></details>` : ''}
        </aside>
        ${sel ? cockpitStage(sel) + paramPanel(sel, all.length - open.length, all.length) : '<section class="stage"><div class="hero-empty"><img class="hero-illo" src="assets/illo/00-hero-netra.jpg" alt="An FieldSpecialist sends a grooming selfie and an auditor checks it"><h2>Every selfie, checked with care.</h2><p>Pick a selfie from the queue to start, or change the filters.</p></div></section>'}
      </div>`;
  }

  // This sitting only: how many you locked and your usual time per selfie.
  function sessionCard() {
    const d = S.session.durs;
    if (!d.length) return `<div class="sess"><span>This session</span><b>Lock your first selfie to start your count</b></div>`;
    const med = [...d].sort((x, y) => x - y)[Math.floor(d.length / 2)];
    return `<div class="sess ${S.celebrate ? 'bump' : ''}"><span>This session</span><div class="sgrid">
      <div><b>${d.length}</b><em>locked</em></div><div><b>${med < 60 ? med + 's' : Math.floor(med / 60) + 'm ' + (med % 60) + 's'}</b><em>usual time each</em></div></div></div>`;
  }

  // Why the AI sent cases to a person: per check, counted by ai_audit.breakdown from answers already paid for.
  function whyPanel(w, R) {
    if (!w || !w.routed) return '';
    // Only the Decisions model gives a confidence; with it off, the confidence and model-split columns are empty.
    const dec = ((R?.rules?.models) || {}).decisions !== 'off';
    const top = Math.max(1, ...w.checks.map((c) => c.cases));
    const pct = (n) => Math.round((100 * n) / w.routed) + '%';
    const rows = w.checks.map((c) => `<tr><td>${h(c.label)}</td>
      <td class="barcell"><i style="width:${(100 * c.cases) / top}%"></i></td>
      <td class="num"><b>${c.cases}</b> <span class="muted">${pct(c.cases)}</span></td>
      <td class="num">${c.fail || '–'}</td>
      ${dec ? `<td class="num ${c.fail && c.low_conf_fail / c.fail >= 0.5 ? 'a' : ''}">${c.fail ? c.low_conf_fail : '–'}</td>
      <td class="num">${c.fail ? `${c.fail_gpt4o} · ${c.fail_decisions}` : '–'}</td>
      <td class="num ${c.low_conf_pass && c.low_conf_pass >= c.fail ? 'a' : ''}">${c.low_conf_pass || '–'}</td>` : ''}
      <td class="num">${c.cant || '–'}</td>
      <td class="num">${c.only || '–'}</td></tr>`).join('');
    return `<details class="qall why" ${S.whyOpen !== false ? 'open' : ''} data-act="fold" data-k="whyOpen"><summary>Why the AI sent ${w.routed} cases to a person</summary>
      <p class="muted">One case can be flagged by several checks. Blind-sample cases are not counted: the AI did not pick them.${w.no_check ? ` ${w.no_check} cases had no single check flagged (one photo, or a model error).` : ''}</p>
      <div class="tblwrap"><table class="tbl"><thead><tr><th>Check</th><th></th><th class="num">Cases flagged</th><th class="num">Said FAIL</th>${dec ? `<th class="num" title="FAIL answers below the 0.90 confidence threshold">FAIL, under 90% sure</th><th class="num" title="Cases where ${h(chatLabel())} / Decisions said FAIL">FAIL by ${h(chatLabel())} · Decisions</th><th class="num" title="No FAIL: a model said PASS but was under 0.90 sure, so it counts as not clear">PASS, under 90% sure</th>` : ''}<th class="num" title="No FAIL: a model said it could not tell">Can't tell</th><th class="num" title="Cases this check alone sent to a person">Only reason</th></tr></thead>
      <tbody>${rows}</tbody></table></div>
      <p class="muted">“Only reason”: cases that would not need a person if this check were fixed.${dec ? " Orange: most of this check's flags were the model being unsure, not a FAIL." : ''}</p></details>`;
  }

  // AI rules: how the stored answers decide who a person checks. Super admins edit; report viewers read.
  // Changing a rule re-routes answers already paid for (no AI calls). The blind 10% sample is not a rule.
  const RULE_MODES = [['on', 'FAIL or not clear → person'], ['fail_only', 'Only a FAIL → person'], ['off', 'Ignore this check']];
  const clone = (o) => JSON.parse(JSON.stringify(o));
  const normRules = (r) => ({ threshold: Number(r.threshold), unsure_pass: r.unsure_pass, unsure_fail: r.unsure_fail,
    checks: Object.fromEntries(Object.entries(r.checks || {}).filter(([, v]) => v !== 'on').sort()),
    // Keep only changes from each model's default (nails starts off), so switching nails on is saved.
    models: Object.fromEntries(Object.entries(r.models || {}).filter(([k, v]) => v !== (k === 'nails' ? 'off' : 'on')).sort()),
    quality_gate: r.quality_gate !== false, min_sharp: Number(r.min_sharp ?? 15), min_bright: Number(r.min_bright ?? 35) });
  function rulesPanel(R) {
    if (!R) return '';
    const ed = ME.superAdmin;
    const d = S.rd || (S.rd = clone(R.rules));
    const changed = JSON.stringify(normRules(d)) !== JSON.stringify(normRules(R.rules));
    const sel = (f, v, opts) => ed ? `<select data-act="rule" data-f="${f}">${opts.map(([k, l]) => `<option value="${k}" ${v === k ? 'selected' : ''}>${h(l)}</option>`).join('')}</select>`
      : `<b>${h((opts.find(([k]) => k === v) || [, v])[1])}</b>`;
    const checkRows = Object.entries(R.labels).filter(([c]) => c !== 'photo_quality').map(([c, label]) => {
      const v = d.checks[c] || 'on', was = R.rules.checks[c] || 'on';
      const ctl = ed ? `<select data-act="rule" data-f="check" data-c="${c}">${RULE_MODES.map(([k, l]) => `<option value="${k}" ${v === k ? 'selected' : ''}>${l}</option>`).join('')}</select>`
        : h(RULE_MODES.find(([k]) => k === v)[1]);
      return `<tr class="${v !== was ? 'chg' : ''}"><td>${h(label)}</td><td>${ctl}</td></tr>`;
    }).join('');
    const p = S.rprev, person = (c) => c.fail + c.cant + c.sample + (c.exempt || 0);
    const prev = p ? (p.error ? `<div class="errors">${h(p.error)}</div>`
      : `<div class="rprev">On ${nice(TODAY)} (${p.scored} AI-audited): <b>${person(p.now)}</b> go to a person now → <b>${person(p.proposed)}</b> with these rules
         <span class="muted">· fail ${p.now.fail} → ${p.proposed.fail} · not clear ${p.now.cant} → ${p.proposed.cant} · sample ${p.now.sample} → ${p.proposed.sample} · AI pass ${p.now.auto} → ${p.proposed.auto}</span></div>`) : '';
    const hist = R.history.slice(-5).reverse().map((x) => `<li>${h(x.at.slice(0, 16).replace('T', ' '))} UTC · ${h(x.by)}${x.note ? ` · ${h(x.note)}` : ''}</li>`).join('');
    return `<details class="qall why rules" ${S.rulesOpen ? 'open' : ''} data-act="fold" data-k="rulesOpen"><summary>AI rules: who the AI sends to a person${changed ? ' · unsaved changes' : ''}</summary>
      <p class="muted">These rules decide routing from answers already paid for. A change re-routes today's cases at no AI cost. The questions sent to the AI do not change. The blind 10% sample is fixed so calibration stays fair.${ed ? '' : ' Only QualityLead, Mohan and TrainingLead can change them.'}</p>
      <div class="rgrid">
        ${(d.models || {}).decisions === 'off' ? '' : `<label>Confidence needed (Decisions model)${ed ? `<input type="number" min="0.5" max="0.99" step="0.01" data-act="rule" data-f="threshold" value="${d.threshold}">` : ` <b>${d.threshold}</b>`}</label>
        <label>When the AI says PASS but is less sure than that${sel('unsure_pass', d.unsure_pass, [['cant', 'Person checks (not clear)'], ['pass', 'Count as PASS']])}</label>
        <label>When the AI says FAIL but is less sure than that${sel('unsure_fail', d.unsure_fail, [['fail', 'Person checks (fail)'], ['cant', 'Person checks (not clear)'], ['pass', 'Count as PASS']])}</label>`}
        ${[['gpt4o', `${chatLabel()} answers`, 'on'], ['nails', `Nails check (zoomed hands, asked twice) — replaces ${chatLabel()} on nails`, 'off']].map(([m, l, def]) => `<label>${l}${sel('model:' + m, (d.models || {})[m] || def, [['on', 'Use'], ['off', 'Ignore (not called, no cost)']])}</label>`).join('')}
        <label>Blurry or dark photo${sel('quality_gate', d.quality_gate === false ? 'off' : 'on', [['on', 'Person checks (not clear), no AI cost'], ['off', 'Send to the AI anyway']])}</label>
        <label>Blurry below (sharpness)${ed ? `<input type="number" min="0" max="500" step="1" data-act="rule" data-f="min_sharp" value="${d.min_sharp ?? 15}">` : ` <b>${d.min_sharp ?? 15}</b>`}</label>
        <label>Dark below (brightness 0–255)${ed ? `<input type="number" min="0" max="200" step="1" data-act="rule" data-f="min_bright" value="${d.min_bright ?? 35}">` : ` <b>${d.min_bright ?? 35}</b>`}</label>
      </div>
      <div class="tblwrap"><table class="tbl"><thead><tr><th>Check</th><th>Sends the case to a person when</th></tr></thead><tbody>${checkRows}</tbody></table></div>
      ${ed ? `<div class="ractions"><button class="ghost sm" data-act="rulesPreview">Preview on ${nice(TODAY)}</button>
        <input type="text" data-act="rule" data-f="note" maxlength="300" placeholder="Why this change (saved with it)" value="${h(S.rnote || '')}">
        <button class="primary sm" data-act="rulesSave" ${changed ? '' : 'disabled'}>Save rules</button>
        ${changed ? '<button class="ghost sm" data-act="rulesUndo">Undo changes</button>' : ''}
        <button class="ghost sm" data-act="rulesDefault">Back to Netra default</button></div>${prev}` : ''}
      ${hist ? `<div class="muted rhist">Changes:<ul>${hist}</ul></div>` : '<p class="muted">No changes yet: Netra default rules.</p>'}</details>`;
  }

  const chatLabel = () => (S.aiRun || D.live.ai || {}).chat_label || 'Chat model';
  function aiPanel() {
    const st = S.aiRun || D.live.ai || {};
    const total = D.audits.filter((a) => a.upload.photos.length === 2).length;
    const scored = st.scored ?? D.audits.filter((a) => Object.keys(a.ai).length).length;
    const left = Math.max(0, total - scored);
    const cost = (left * (st.cost_per_selfie_usd || 0.026)).toFixed(0); // estimate: both models + beard check
    const counts = { cant: 0, fail: 0, sample: 0, exempt: 0, auto: 0 };
    for (const a of D.audits) if (Object.keys(a.ai).length) counts[a.queue || 'auto']++;
    const run = st.running
      ? `<div class="prog"><span>Netra AI is auditing… <b>${st.done || 0}</b> of ${st.total || left}${st.failed ? ` · ${st.failed} failed` : ''}</span><div class="meter"><i style="width:${st.total ? (100 * (st.done || 0)) / st.total : 0}%"></i></div></div>`
      : !ME.superAdmin ? (st.has_key || !st.needs_key ? '' : '<span class="muted">A super admin adds the OpenAI key.</span>')
      : !st.has_key && st.needs_key !== false
        ? `<div class="addrow"><input type="password" id="aikey" placeholder="OpenAI API key (sk-…) — the same key Netra uses" autocomplete="off"><button class="primary" data-act="saveAiKey">Save key</button></div>${S.aiErr ? `<div class="errors">${h(S.aiErr)}</div>` : ''}`
        : left ? `<button class="primary" data-act="runAi">Run AI audit on ${left} selfies <span class="muted-w">· about $${cost}</span></button>` : '<span class="tag ok">All selfies with 2 photos are AI-audited</span>';
    const au = st.auto;
    const autoLine = au ? (au.on ? `<div class="muted">Runs by itself every ${au.every_min} min on new selfies · cap $${au.cap_usd}/day${au.last_at ? ` · last check ${h(au.last_at.slice(11))}: ${h(au.note)}` : ''}</div>`
      : '<div class="muted">Automatic run is off on this server (NETRA_AI_AUTORUN).</div>') : '';
    const score = `<div class="muted">Netra vs auditors, last ${CFG.calibration.windowDays} days: <b>${fmtPct(GATE.pct)}</b> on ${GATE.n.toLocaleString('en-IN')} compared calls · target ${CFG.calibration.gatePct}%${GATE.n ? '' : ' — none yet: a call is compared only when Netra has scored a selfie that an auditor locked'}</div>`;
    return `<div class="aipanel ${st.running ? 'running' : ''}">
      <div class="ai-top"><div><b>Netra AI audit · ${nice(TODAY)}</b> <span class="muted">${h(st.model || 'rubric v1.2')}${st.spent_usd ? ` · $${st.spent_usd.toFixed(2)} spent` : ''}</span>
        <div class="muted">${D.audits.length} on the roster · ${total} sent both photos · <b>${scored}</b> AI-audited${st.error ? ` · <span class="bad-t">last error: ${h(st.error)}</span>` : ''}</div>${autoLine}${score}</div>${run}</div>
      ${scored ? `<div class="ai-split">
        <div><b>${counts.fail}</b><span>AI fail → person checks</span></div>
        <div><b>${counts.cant}</b><span>AI not clear → person checks</span></div>
        <div><b>${counts.sample}</b><span>Blind sample (10%) + 2% of passes → person checks</span></div>
        ${counts.exempt ? `<div><b>${counts.exempt}</b><span>FieldSpecialist has an exception → person checks</span></div>` : ''}
        <div><b>${counts.auto}</b><span>AI pass → no check</span></div>
        <div class="${GATE.met ? 'g' : ''}"><b>${fmtPct(GATE.pct)}</b><span>agreement so far on ${GATE.n.toLocaleString('en-IN')} calls · target ${CFG.calibration.gatePct}% on ${CFG.calibration.minParamsInWindow.toLocaleString('en-IN')}</span></div>
      </div>${whyPanel(st.why, st.rules)}${rulesPanel(st.rules)}${nailsPanel()}` : ''}
      ${D.live.errors.length ? `<div class="muted">Could not load: ${h(D.live.errors.join(', '))}.</div>` : ''}</div>`;
  }

  // Nails check trial: run the new nails check on selfies auditors already locked, and compare it with
  // The chat model's nail answers against the auditors' Nails call (server: nails_trial_report). Paid, super admins.
  function nailsPanel() {
    const t = S.nt = S.nt || { from: addDays(TODAY, -7), to: addDays(TODAY, -1), limit: 300 };
    const load = () => {
      t.loading = true;
      fetch(api(`/api/ai/nails-trial?from=${t.from}&to=${t.to}`)).then((r) => r.json()).then((j) => {
        t.loading = false; t.data = j.ok ? j : null; t.err = j.ok ? '' : j.error || 'Could not load.';
        if (j.trial?.running) setTimeout(() => { if (S.nt === t) load(); }, 5000);
        render();
      }, () => { t.loading = false; t.err = 'Server not reachable.'; render(); });
    };
    if (!t.data && !t.loading && !t.err) setTimeout(load);
    const r = t.data, tr = r?.trial || {};
    const row = (l, x) => x ? `<tr><td>${l}</td><td class="num"><b>${fmtPct(x.agree_pct)}</b> <span class="muted">${x.compared}</span></td><td class="num">${fmtPct(x.not_clear_pct)}</td><td class="num">${x.false_fail}</td><td class="num">${x.missed_fail}</td></tr>` : '';
    return `<details class="qall nails" ${S.ntOpen ? 'open' : ''} data-act="fold" data-k="ntOpen"><summary>Nails check (new) · trial on locked selfies</summary>
      <p class="muted">Finds the hands, crops and enlarges them, and asks only the nail questions twice (the photo and its mirror). It fails a check only if both looks see the defect. Also checks henna. Running the trial changes no queue; switching it on in AI rules does.</p>
      <div class="ntctl"><label>From<input type="date" data-act="ntf" data-f="from" value="${t.from}"></label><label>To<input type="date" data-act="ntf" data-f="to" value="${t.to}"></label>
        ${ME.superAdmin ? `<label>Up to<input type="number" min="1" max="3000" data-act="ntf" data-f="limit" value="${t.limit}"></label><button class="primary" data-act="ntRun" ${tr.running ? 'disabled' : ''}>Run on locked selfies <span class="muted-w">· up to about $${(t.limit * 0.007).toFixed(2)}</span></button>` : ''}
        <button class="ghost sm" data-act="ntLoad">Refresh</button></div>
      ${tr.running ? `<div class="muted">Running… <b>${tr.done}</b> of ${tr.total} · $${(tr.spent_usd || 0).toFixed(2)} spent${tr.failed ? ` · ${tr.failed} failed` : ''}</div>`
        : tr.total ? `<div class="muted">Last trial (${h(tr.dates || '')}): ${tr.done} of ${tr.total} done · $${(tr.spent_usd || 0).toFixed(2)}${tr.error ? ` · <span class="bad-t">${h(tr.error)}</span>` : ''}</div>` : ''}
      ${t.err ? `<div class="errors">${h(t.err)}</div>` : t.loading && !r ? '<p class="muted">Loading…</p>' : !r?.selfies ? '<p class="muted">No locked selfie in these dates has the nails check yet. Run the trial to compare.</p>'
        : `<div class="tblwrap"><table class="tbl"><thead><tr><th>${r.selfies} locked selfies · auditor failed nails on ${r.auditor_fails}</th><th class="num">Agrees with auditor</th><th class="num">Not clear</th><th class="num">False fails</th><th class="num">Missed fails</th></tr></thead>
          <tbody>${row(`Today: ${h(chatLabel())} rubric`, r.old)}${row('<b>New nails check</b> (both looks agree)', r.new)}${row('New nails check, one look only', r.one_look)}</tbody></table></div>
          <p class="muted">New check's fails by question: ${Object.entries(r.new_fails_by_check || {}).map(([k, v]) => `${h(k.replace('nail_', ''))} ${v}`).join(' · ')}. Target: ${CFG.calibration.gatePct}% agreement before switching it on.</p>`}
    </details>`;
  }

  // Placeholder figures for demo mode (no real photo): full body and face/nails close-up.
  const FIG = {
    close: (g) => `<svg viewBox="0 0 280 380" class="fig" aria-hidden="true"><path d="M28 380 C36 292 84 262 140 262 C196 262 244 292 252 380 Z" fill="#46597F"/><path d="M112 266 L140 312 L168 266 Z" fill="#E8ECF4"/><rect x="124" y="226" width="32" height="44" fill="#5F6C88"/><ellipse cx="140" cy="168" rx="56" ry="68" fill="#6B7894"/><path d="M84 156 C86 104 120 92 140 92 C168 92 196 108 196 156 C186 128 160 120 140 120 C118 120 94 128 84 156 Z" fill="#2A3348"/>${g === 'F' ? '<circle cx="140" cy="86" r="24" fill="#2A3348"/>' : '<path d="M92 182 C98 232 120 240 140 240 C160 240 182 232 188 182 C176 214 160 220 140 220 C120 220 104 214 92 182 Z" fill="#2A3348" opacity=".85"/>'}<rect x="180" y="302" width="34" height="46" rx="5" fill="#F5F7FB"/><rect x="180" y="302" width="34" height="10" rx="3" fill="#F7941D"/></svg>`,
    full: (g) => `<svg viewBox="0 0 280 380" class="fig" aria-hidden="true">${g === 'F' ? '<circle cx="140" cy="46" r="14" fill="#2A3348"/>' : ''}<circle cx="140" cy="72" r="28" fill="#6B7894"/><path d="M112 66 C114 44 128 40 140 40 C154 40 168 46 168 66 C160 54 150 52 140 52 C130 52 120 54 112 66 Z" fill="#2A3348"/><path d="M92 112 C96 104 116 100 140 100 C164 100 184 104 188 112 L196 236 L84 236 Z" fill="#46597F"/><path d="M126 102 L140 128 L154 102 Z" fill="#E8ECF4"/><rect x="158" y="150" width="20" height="28" rx="3" fill="#F5F7FB"/><rect x="158" y="150" width="20" height="6" rx="2" fill="#F7941D"/><rect x="104" y="236" width="30" height="104" rx="8" fill="#2E3A55"/><rect x="146" y="236" width="30" height="104" rx="8" fill="#2E3A55"/><ellipse cx="116" cy="344" rx="22" ry="9" fill="#11151F"/><ellipse cx="164" cy="344" rx="22" ry="9" fill="#11151F"/></svg>`,
  };

  function selfieCard(p, a, idx, g) {
    const side = idx ? 'right' : 'left';
    const kind = idx ? 'Close-up' : 'Full body';
    const locked = !!a.review?.locked;
    if (!p) {
      return `<div class="float ${idx ? 'late' : ''}"><div class="selfie ${side} missing"><div class="miss"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 4l16 16M20 4L4 20"/></svg>${kind} photo not received</div></div><div class="shadow"></div></div>`;
    }
    const late = a.upload.status === 'late';
    const body = p.url
      ? `<img src="${h(p.url)}" alt="${kind} selfie" loading="lazy" onload="this.parentNode.classList.add('loaded')" onerror="this.replaceWith(Object.assign(document.createElement('div'),{className:'ph-err',textContent:'Could not load photo — Scheduler token may have expired'}))">`
      : `<img class="fig" src="data:image/svg+xml;charset=utf-8,${encodeURIComponent(FIG[idx ? 'close' : 'full'](g).replace('<svg ', '<svg xmlns="http://www.w3.org/2000/svg" width="560" height="760" '))}" alt="">`; // an <img> so the magnifier works on placeholders too
    return `<div class="float ${idx ? 'late' : ''}"><div class="selfie ${side} ${p.url ? 'ld' : 'loaded'}">${body}
        <div class="sbadges"><span class="sb">${kind} · ${p.at || '—'}</span><span class="sb ${late ? 'bad' : 'ok'}">${late ? 'Late' : 'On time'}</span></div>
        ${p.url ? `<button class="zoom" data-act="zoom" data-src="${h(p.url)}" aria-label="Zoom ${kind.toLowerCase()} selfie"><svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="11" cy="11" r="7"/><path d="M20 20l-4-4M11 8v6M8 11h6"/></svg></button>` : ''}
      </div><div class="shadow"></div></div>`;
  }

  function cockpitStage(a) {
    const e = EM[a.specialistId];
    const g = genderOf(e);
    const locked = !!a.review?.locked;
    return `<section class="stage ${S._panelEnter ? 'swap' : ''}" aria-label="Selfies">
      <div class="shead">
        <div class="who"><span class="key3d">${h(initials(e.name))}</span><div><b>${h(e.name)}</b><span>${h(e.empId)} · ${h(a.city)} · ${catLabel(a.category)} · Shift ${h(shiftText(a))}${CFG.shifts[a.shift] ? ` (cut-off ${cutoff(a)})` : ''} · ${nice(a.date)}</span></div></div>
        ${locked ? `<span class="blind on">Locked by ${h(a.review.by)} · Netra's call shown</span>`
          : `<span class="blind"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3 3l18 18M10.6 6.1A9.8 9.8 0 0 1 12 6c5 0 9 6 9 6a17 17 0 0 1-2.6 3.3M6.5 7.6C4.3 9.2 3 12 3 12s4 6 9 6a8.6 8.6 0 0 0 4.1-1"/></svg>Blind review · Netra's call is hidden</span>`}
      </div>
      <div class="arena">
        <div class="selfies">${selfieCard(a.upload.photos[0], a, 0, g)}${selfieCard(a.upload.photos[1], a, 1, g)}</div>
        ${(a.upload.more || []).length ? `<div class="moreph"><div class="muted">Also uploaded today${a.upload.photos[0]?.shift ? ` (Netra checked the ${h(a.upload.photos[0].shift)} pair)` : ''}</div><div class="mrow">${a.upload.more.map((p) =>
          `<button class="mthumb" data-act="zoom" data-src="${h(p.url)}" aria-label="Open ${h(p.kind)} photo"><img src="${h(p.url)}" alt="" loading="lazy"><span>${h(p.kind)} · ${h(p.shift || 'shift not known')} · ${h(p.at || '—')}</span></button>`).join('')}</div></div>` : ''}
        ${S.celebrate === a.id ? `<div class="stamp is-${resultFor(a).result}"><span>${resultLabel[resultFor(a).result]}</span></div>` : ''}
        <div class="tags">${a.upload.reusedFrom ? `<span class="tag bad">Same photo as ${nice(a.upload.reusedFrom)} — check for reuse</span>` : ''}${a.aiRemark && locked ? `<span class="tag">Netra: ${h(a.aiRemark)}</span>` : ''}</div>
        <p class="cap">${a.upload.photos.some((p) => p.url) ? 'Hover a photo to look closer · click the magnifier for full size' :'Live Scheduler selfies replace these placeholders'}</p>
      </div>
    </section>`;
  }

  function paramPanel(a, reviewed, total) {
    const e = EM[a.specialistId];
    const g = genderOf(e);
    const params = paramsFor(g);
    const rv = myRev(a);
    const locked = !!rv?.locked;
    const ro = locked || !S.me;                          // read-only: locked, or not an auditor
    const dr = (S.drafts[a.id] = S.drafts[a.id] || { verdicts: {}, comment: '' });
    const V = locked ? rv.verdicts : dr.verdicts;
    const res = locked ? resultFor({ ...a, review: rv }) : null;
    const cl = CLAIMS[a.id];
    const hold = !S.me && LIVE && cl ? `<div class="note">Opened by ${h(holders(cl).join(' and '))}${a.review?.locked ? '' : ' · not locked yet'}${ME.admin && !(a.review?.locked && (a.queue !== 'sample' || a.review.second)) ? ` <button class="ghost" data-act="release" data-id="${a.id}">Release</button>` : ''}</div>` : '';
    const live = params.filter((p) => !activeException(e.id, p.id, a.date));
    const marked = live.filter((p) => V[p.id]?.v).length;
    const nextId = live.find((p) => !V[p.id]?.v)?.id;
    const hasAi = Object.keys(a.ai).length > 0;
    let agree = 0, compared = 0;

    const rows = params.map((p) => {
      const ex = activeException(e.id, p.id, a.date);
      if (ex) return `<div class="prow exempt"><div class="pl"><span class="pn">${h(p.label)}</span><span class="pill exempt">Exempt</span></div><div class="pnote">${h(ex.type)} exception till ${nice(ex.to)} · ${h(ex.approvedBy)}</div></div>`;
      const x = V[p.id] || {};
      const key = (v, l) => `<button class="key ${v} ${x.v === v ? 'on' : ''} ${x.v === v && S.just === a.id + p.id ? 'just' : ''}" ${ro ? 'disabled' : ''} data-act="verdict" data-id="${a.id}" data-p="${p.id}" data-v="${v}" aria-label="${{ pass: 'Pass', fail: 'Fail', cant: 'Not clear' }[v]}: ${h(p.label)}">${l}</button>`;
      let detail = '';
      if (x.v === 'fail') detail = `<div class="reasons">${p.failReasons.map((fr) => `<label class="rchk"><input type="checkbox" ${ro ? 'disabled' : ''} data-act="reason" data-id="${a.id}" data-p="${p.id}" value="${h(fr.label)}" ${(x.reasons || []).includes(fr.label) ? 'checked' : ''}> ${h(fr.label)}</label>`).join('')}</div>`;
      else if (x.v === 'cant') detail = `<div class="reasons"><select ${ro ? 'disabled' : ''} data-act="cantReason" data-id="${a.id}" data-p="${p.id}"><option value="">Why is it not clear? (required)</option>${CFG.cantTellReasons.map((r) => `<option ${x.cantReason === r ? 'selected' : ''}>${h(r)}</option>`).join('')}</select>
          ${x.cantReason === 'Other' ? `<input class="other" placeholder="Write the reason" ${ro ? 'disabled' : ''} data-act="cantOther" data-id="${a.id}" data-p="${p.id}" value="${h(x.other || '')}">` : ''}</div>`;
      let netra = '', diff = false;
      if (locked) {
        const ai = a.ai[p.id];
        const counted = ai && ai.v !== 'cant' && x.v && x.v !== 'cant';
        const same = counted && ai.v === x.v;
        if (counted) { compared++; if (same) agree++; }
        diff = counted && !same;
        netra = `<div class="netra"><span>${ai ? 'Netra: ' + { pass: 'Pass', fail: 'Fail', cant: 'Not clear' }[ai.v] + (ai.reason ? ' — ' + h(ai.reason) : '') : hasAi ? 'Netra does not check this' : 'Netra not run'}</span>
          <span class="verdict ${!counted ? 'skip' : same ? 'ok' : 'bad'}">${!counted ? 'Not counted' : same ? 'Agree' : 'Differ'}</span></div>`;
      }
      return `<div class="prow ${diff ? 'diff' : ''} ${x.v ? 'is-' + x.v : ''} ${p.id === nextId && !ro ? 'next' : ''}" title="${h(ruleFor(p, a.category))}">
        <div class="pl"><span class="pn">${h(p.label)}</span>${key('pass', 'P')}${key('fail', 'F')}${key('cant', 'N')}</div>${detail}${netra}</div>`;
    }).join('');

    const errs = S.errors[a.id] || [];
    // One segment per check, filled in the verdict's colour as it is marked.
    const segs = live.map((p) => `<i class="${V[p.id]?.v || ''} ${p.id === nextId && !locked ? 'nx' : ''} ${S.just === a.id + p.id ? 'just' : ''}" title="${h(p.label)}"></i>`).join('');
    return `<section class="params ${S._panelEnter ? 'swap' : ''}" aria-label="Parameters">
      <div class="meter2"><div class="mh"><b class="big">${marked}<small> / ${live.length}</small></b><span>${locked ? 'checks locked' : marked === live.length ? 'all checked · press Enter to lock' : 'checks marked'}</span></div>
        <div class="segs" role="img" aria-label="${marked} of ${live.length} checks marked">${segs}</div></div>
      <div class="gender"><span>Gender <em>${store.genderOverride[e.id] ? 'set by auditor' : g === 'U' ? 'not in feed' : e.genderSrc ? 'pre-filled' : 'from Scheduler'}</em></span>
        <div><button class="seg2 ${g === 'M' ? 'on' : ''}" data-act="setGender" data-e="${e.id}" data-v="M" ${ro ? 'disabled' : ''}>Male</button><button class="seg2 ${g === 'F' ? 'on' : ''}" data-act="setGender" data-e="${e.id}" data-v="F" ${ro ? 'disabled' : ''}>Female</button></div></div>
      ${a.upload.status === 'one' && !locked ? '<div class="note">Only 1 of 2 photos — mark rows you cannot see as Not clear.</div>' : ''}
      ${hold}${a.queue === 'sample' && LIVE ? '<div class="note">Calibration sample: both auditors mark this one, each on their own.</div>' : ''}${exNote(a)}
      <div class="plist">${rows}</div>
      ${locked ? `<div class="agree"><b>You and Netra agree on ${agree} of ${compared}</b><span>${hasAi ? 'Rows with a Not clear, or that Netra does not check, are not counted.' : 'Netra has not audited this selfie yet.'}</span></div>
        <div class="verdict-box is-${res.result} ${S.celebrate === a.id ? 'celebrate' : ''}">${S.celebrate === a.id ? '<span class="burst">' + '<i></i>'.repeat(12) + '</span>' : ''}<div>Result</div><b>${resultLabel[res.result]}</b><div class="muted">${h(res.details)}</div></div>
        <button class="lock ready" data-act="next">Next selfie <span class="kbd">J</span></button>`
      : !S.me ? `<div class="note">View only. Selfies are marked and locked by ${h(AUDITORS.join(' or '))}.</div>`
      : `<div class="markrow"><span>${marked} of ${live.length} marked</span><span class="bulk"><button class="ghost" data-act="bulk" data-v="pass" data-id="${a.id}">All Pass</button><button class="ghost" data-act="bulk" data-v="fail" data-id="${a.id}">All Fail</button><button class="ghost" data-act="bulk" data-v="cant" data-id="${a.id}">All Not clear</button><button class="ghost" data-act="restPass" data-id="${a.id}">Rest Pass</button></span></div>
        <details class="cmt"${dr.comment ? ' open' : ''}><summary>Add a note for the Netra team</summary><textarea data-act="comment" data-id="${a.id}" placeholder="E.g. Netra marked socks fail but socks are not in frame">${h(dr.comment)}</textarea></details>
        ${errs.length ? `<div class="errors"><b>Can't lock yet:</b><ul>${errs.map((x) => `<li>${h(x)}</li>`).join('')}</ul></div>` : ''}
        <button class="lock ${marked === live.length ? 'ready' : 'wait'}" data-act="lock" data-id="${a.id}">Lock my calls <span class="kbd">Enter</span></button>`}
      <div class="legend"><span><span class="kbd">P</span> Pass</span><span><span class="kbd">F</span> Fail</span><span><span class="kbd">N</span> Not clear</span><span><span class="kbd">J</span>/<span class="kbd">K</span> Next / back</span></div>
    </section>`;
  }

  function validate(a) {
    const e = EM[a.specialistId];
    const dr = S.drafts[a.id];
    const errs = [];
    for (const p of paramsFor(genderOf(e))) {
      if (activeException(e.id, p.id, a.date)) continue;
      const x = dr.verdicts[p.id];
      if (!x) errs.push(`${p.label}: pick Pass, Fail or Not clear.`);
      else if (x.v === 'fail' && !(x.reasons || []).length) errs.push(`${p.label}: pick at least one fail reason.`);
      else if (x.v === 'cant' && !x.cantReason) errs.push(`${p.label}: pick why it is not clear.`);
      else if (x.v === 'cant' && x.cantReason === 'Other' && !(x.other || '').trim()) errs.push(`${p.label}: write the "Other" reason.`);
    }
    return errs;
  }

  // Opening a case holds it for this auditor on the server. If the other auditor got there first, move on.
  const asking = new Set();
  function holdCase(a) {
    if (!LIVE || !S.me || myRev(a)?.locked || holders(CLAIMS[a.id]).includes(S.me) || asking.has(a.id)) return;
    asking.add(a.id);
    post('/api/claim', { id: a.id }).then((r) => {
      asking.delete(a.id);
      if (r.claim) CLAIMS[a.id] = r.claim;
      if (r.ok || r.error === 'offline') return;
      if (S.selected === a.id) S.selected = null;
      toast(r.error || 'Someone else is reviewing this selfie.');
    });
  }
  // Keep holds fresh, so a case the other auditor just opened leaves this queue within half a minute.
  if (LIVE) setInterval(() => {
    if (document.hidden) return;
    fetch(api('/api/claims?date=' + TODAY)).then((r) => r.json()).then((c) => {
      if (!c || c.error) return;
      const before = JSON.stringify(CLAIMS);
      for (const k of Object.keys(CLAIMS)) if (!c[k]) delete CLAIMS[k];
      Object.assign(CLAIMS, c);
      if (JSON.stringify(CLAIMS) !== before && S.tab === 'calibrate' && !/INPUT|SELECT|TEXTAREA/.test(document.activeElement?.tagName)) render();
    }).catch(() => {});
  }, 30000);

  // ---------- Reviewers over a date range (admins; from the server) ----------
  // Every locked review in the range, with Netra's per-row answer rebuilt exactly as on the review screen.
  const VL = { pass: 'Pass', fail: 'Fail', cant: 'Not clear' };
  function calCases(data) {
    const out = [];
    for (const d of data.days) for (const [id, r] of Object.entries(d.reviews)) {
      const sid = id.split('-s').pop(), raw = d.ai[sid];
      const ai = raw && window.NETRA_AIFOR ? window.NETRA_AIFOR(raw, 'U') : {};
      for (const rv of [r, r.second].filter(Boolean)) out.push({ id, date: d.date, sid, rv, ai, other: rv === r ? r.second : r, who: r.who || {}, sample: raw?.bucket === 'control_pass' });
    }
    return out;
  }
  function calSummary(cases) {
    const aud = {}, chk = {}, diffs = [];
    const A = (n) => (aud[n] = aud[n] || { n: 0, days: new Set(), ai: { n: 0, a: 0 }, pair: { n: 0, a: 0 } });
    for (const c of cases) {
      const x = A(c.rv.by); x.n++; x.days.add(c.date);
      for (const [pid, hv] of Object.entries(c.rv.verdicts)) {
        const nv = c.ai[pid]?.v;
        if (c.other?.verdicts?.[pid]) { x.pair.n++; x.pair.a += c.other.verdicts[pid].v === hv.v ? 1 : 0; }
        if (!nv) continue;
        const k = (chk[pid] = chk[pid] || { n: 0, a: 0, fp: 0, fn: 0, cant: 0 });
        if (nv === 'cant') { if (hv.v !== 'cant') k.cant++; continue; }
        if (hv.v === 'cant') continue;
        k.n++; x.ai.n++;
        if (nv === hv.v) { k.a++; x.ai.a++; continue; }
        if (nv === 'fail') k.fp++; else k.fn++;
        diffs.push({ c, pid, nv, hv });
      }
    }
    return { aud, chk, diffs };
  }
  function reviewerPanel(f) {
    const key = f.from + '|' + f.to;
    if (!S.cal || S.cal.key !== key) {
      S.cal = { key, loading: true };
      fetch(api(`/api/calibration?from=${f.from}&to=${f.to}`)).then((r) => r.json()).then((j) => {
        S.cal = { key, data: j.ok ? j : null, error: j.ok ? '' : j.error || 'Could not load.' };
        if (S.tab === 'dashboard') render();
      }).catch(() => { S.cal = { key, error: 'Server not reachable.' }; if (S.tab === 'dashboard') render(); });
    }
    const head = `<div class="cardhead"><h3>Reviewers and disagreements · ${nice(f.from)} – ${nice(f.to)}</h3>
      <div><button data-act="exportDisagree" ${S.cal.data ? '' : 'disabled'}>Disagreements CSV</button> <button data-act="exportLabels" ${S.cal.data ? '' : 'disabled'}>Labelled cases for prompt testing</button></div></div>`;
    if (S.cal.loading) return `<div class="card">${head}<div class="muted">Loading every locked review in these dates…</div></div>`;
    if (S.cal.error) return `<div class="card">${head}<div class="errors">${h(S.cal.error)}</div></div>`;
    const cases = calCases(S.cal.data), { aud, chk, diffs } = calSummary(cases);
    S.calDiffs = diffs; S.calCases = cases;
    const audRows = Object.entries(aud).sort((a, b) => b[1].n - a[1].n).map(([n, x]) => `<tr><td>${h(n)}</td><td class="num">${x.n}</td><td class="num">${x.days.size}</td>
      <td class="num">${(x.n / Math.max(1, x.days.size)).toFixed(1)}</td><td class="num">${fmtPct(pct(x.ai.a, x.ai.n))} <span class="muted">${x.ai.n}</span></td>
      <td class="num">${x.pair.n ? fmtPct(pct(x.pair.a, x.pair.n)) + ` <span class="muted">${x.pair.n}</span>` : '—'}</td></tr>`).join('');
    const chkRows = Object.entries(chk).sort((a, b) => (b[1].fp + b[1].fn) - (a[1].fp + a[1].fn)).map(([pid, k]) => {
      const mine = diffs.filter((d) => d.pid === pid);
      const latest = mine.reduce((m, d) => (d.c.date > m ? d.c.date : m), '');
      const list = mine.slice(0, 60).map(({ c, nv, hv }) => `<tr><td><button class="linkbtn" data-act="pgal" data-p="${pid}" data-d="${c.date}" data-v="disagree" title="See this day's photos">${nice(c.date)}</button></td><td>${h(c.who.name || 'Scheduler #' + c.sid)}</td><td>${h(c.rv.by)}</td>
        <td>${VL[nv]}${c.ai[pid]?.reason ? ' — ' + h(c.ai[pid].reason) : ''}</td><td>${VL[hv.v]}${(hv.reasons || []).length ? ' — ' + h(hv.reasons.join(', ')) : ''}</td></tr>`).join('');
      return `<tr><td>${h(paramById(pid)?.label || pid)}${latest ? ` <button class="ghost sm" data-act="pgal" data-p="${pid}" data-d="${latest}" data-v="disagree">See photos</button>` : ''}</td><td class="num">${k.n}</td><td class="num">${fmtPct(pct(k.a, k.n))}</td><td class="num ${k.fp ? 'a' : ''}">${k.fp || '–'}</td><td class="num">${k.fn || '–'}</td><td class="num">${k.cant || '–'}</td></tr>
        ${list ? `<tr><td colspan="6"><details class="qall"><summary>See the ${k.fp + k.fn} cases</summary><div class="tblwrap"><table class="tbl"><thead><tr><th>Date</th><th>FieldSpecialist</th><th>Auditor</th><th>Netra said</th><th>Auditor said</th></tr></thead><tbody>${list}</tbody></table></div></details></td></tr>` : ''}`;
    }).join('');
    return `<div class="card">${head}
      <p class="muted">Every locked review on the server for these dates, not just today. Netra's answers are the ones saved when it ran. Rows marked Not clear by either side are not counted.</p>
      <h3 class="mt">Per reviewer</h3>
      <div class="tblwrap"><table class="tbl"><thead><tr><th>Auditor</th><th class="num">Locked</th><th class="num">Days</th><th class="num">Per day</th><th class="num" title="Rows where both gave Pass or Fail">Agrees with Netra</th><th class="num" title="Calibration-sample rows both auditors marked">Agrees with the other auditor</th></tr></thead>
      <tbody>${audRows || '<tr><td colspan="6" class="muted">No locked reviews in these dates.</td></tr>'}</tbody></table></div>
      <h3 class="mt">Where Netra and the auditors disagree, by check</h3>
      <p class="muted">Netra Fail / auditor Pass are false fails: the prompt for that check is too strict. Fix the biggest row first, then test the new prompt on these same cases before it goes live.</p>
      <div class="tblwrap"><table class="tbl"><thead><tr><th>Check</th><th class="num">Compared</th><th class="num">Agree</th><th class="num">Netra Fail, auditor Pass</th><th class="num">Netra Pass, auditor Fail</th><th class="num">Netra Not clear, auditor decided</th></tr></thead>
      <tbody>${chkRows || '<tr><td colspan="6" class="muted">Nothing to compare yet.</td></tr>'}</tbody></table></div></div>`;
  }
  // Earlier days' first reviews as audit rows for calStats (the loaded day already has its own).
  function histFrom(data) {
    const here = new Set(D.audits.map((a) => a.id)), out = [];
    for (const d of data.days) for (const [id, r] of Object.entries(d.reviews)) {
      if (here.has(id)) continue;
      const sid = id.split('-s').pop(), raw = d.ai[sid];
      out.push({ id, date: d.date, specialistId: 's' + sid, empId: r.who?.empId, city: r.who?.city || '', category: r.who?.category || 'UNK',
        ai: raw && window.NETRA_AIFOR ? window.NETRA_AIFOR(raw, 'U') : {}, review: r });
    }
    return out;
  }
  function exportDisagree() {
    download(`netra-disagreements-${S.f.dashboard.from}-to-${S.f.dashboard.to}.csv`, [['Case ID', 'Date', 'FieldSpecialist', 'Emp ID', 'City', 'Auditor', 'Check', 'Netra said', 'Netra reason', 'Auditor said', 'Auditor reasons', 'Auditor note'],
      ...(S.calDiffs || []).map(({ c, pid, nv, hv }) => [c.id, c.date, c.who.name, c.who.empId, c.who.city, c.rv.by, paramById(pid)?.label || pid, VL[nv], c.ai[pid]?.reason, VL[hv.v], (hv.reasons || []).join('; '), c.rv.comment])]);
  }
  // For Mohan's prompt tests (netra/eval): IDs and calls only. Photos stay on the server.
  function exportLabels() {
    const out = { source: 'review-v2', exported_at: new Date().toISOString(), from: S.f.dashboard.from, to: S.f.dashboard.to,
      note: 'Auditor calls per review row. Each row covers the rubric checks in "rows". No photos: fetch them on the server by date + sched_id.',
      rows: window.NETRA_ROWS || {},
      cases: (S.calCases || []).map((c) => ({ audit_id: c.id, date: c.date, sched_id: c.sid, emp_id: c.who.empId || null, reviewer: c.rv.by, calibration_sample: c.sample,
        rows: Object.fromEntries(Object.entries(c.rv.verdicts).map(([pid, x]) => [pid, { auditor: x.v, reasons: x.reasons || [], netra: c.ai[pid]?.v || null }])) })) };
    const a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob([JSON.stringify(out, null, 1)], { type: 'application/json' }));
    a.download = `netra-labelled-cases-${out.from}-to-${out.to}.json`; a.click();
  }

  // ---------- TAB 2: calibration dashboard ----------
  function lineChart(points, target) {
    const W = 1100, H = 260, L = 44, R = 16, T = 14, B = 30;
    const ys = points.map((p) => p.y).filter((y) => y != null);
    const lo = Math.min(90, Math.floor(Math.min(...ys, target) - 1)), hi = 100;
    const x = (i) => L + (i * (W - L - R)) / Math.max(points.length - 1, 1);
    const y = (v) => T + ((hi - v) * (H - T - B)) / (hi - lo);
    let d = '', started = false;
    points.forEach((p, i) => { if (p.y == null) { started = false; return; } d += `${started ? 'L' : 'M'}${x(i).toFixed(1)},${y(p.y).toFixed(1)}`; started = true; });
    const grid = [lo, Math.round((lo + hi) / 2), hi].map((v) => `<line x1="${L}" x2="${W - R}" y1="${y(v)}" y2="${y(v)}" class="grid"/><text x="${L - 6}" y="${y(v) + 4}" class="axis" text-anchor="end">${v}%</text>`).join('');
    const labels = points.map((p, i) => (i % Math.ceil(points.length / 8) === 0 || i === points.length - 1 ? `<text x="${x(i)}" y="${H - 8}" class="axis" text-anchor="${i === points.length - 1 ? 'end' : i === 0 ? 'start' : 'middle'}">${nice(p.x)}</text>` : '')).join('');
    const dots = points.map((p, i) => (p.y == null ? '' : `<circle cx="${x(i)}" cy="${y(p.y)}" r="3" class="${p.y >= target ? 'dot-ok' : 'dot'}"><title>${nice(p.x)}: ${p.y.toFixed(1)}% (${p.n} calls)</title></circle>`)).join('');
    return `<svg viewBox="0 0 ${W} ${H}" class="chart" role="img" aria-label="Daily agreement">${grid}
      <line x1="${L}" x2="${W - R}" y1="${y(target)}" y2="${y(target)}" class="target"/><text x="${W - R}" y="${y(target) - 5}" class="axis tgt" text-anchor="end">target ${target}%</text>
      <path d="${d}" class="line"/>${dots}${labels}</svg>`;
  }

  // Isometric 3D bar: front face, side face, top cap. tone: ok (>= gate) / mid (below) / low (under 90%).
  const TONE = { ok: ['#2FD196', '#1E9A6C', '#7BEBC2'], mid: ['#F7941D', '#B8650A', '#FFC27A'], low: ['#FF6B81', '#B03248', '#FFA3B1'] };
  const toneOf = (p) => (p >= CFG.calibration.gatePct ? 'ok' : p >= 90 ? 'mid' : 'low');
  const iso = (hgt, tone, w = 44, d = 18) => { const [f, s, t] = TONE[tone]; return `<div class="iso" style="width:${w + d}px;height:${hgt + d}px">
    <i style="width:${w}px;height:${hgt}px;background:${f}"></i><i class="sd" style="left:${w}px;width:${d}px;height:${hgt}px;background:${s}"></i><i class="cap" style="bottom:${hgt}px;width:${w}px;height:${d}px;background:${t}"></i></div>`; };

  function gateGauge(p) {
    const v = p == null ? 0 : Math.max(0, Math.min(100, p));
    const layers = ['#6E3C08', '#8A4E0C', '#A55E0E', '#C46F12', '#E08318', '#F7941D'];
    const rest = ['#121826', '#161E2F', '#1A2336', '#1E2740', '#222B46', '#26304A'];
    return `<div class="gauge"><div class="tilt">
      <div class="glow"></div>
      ${layers.map((c, k) => `<div class="ring" style="background:conic-gradient(${c} 0 ${v}%, ${rest[k]} ${v}% 100%);transform:translateZ(${k * 4}px)"></div>`).join('')}
      <div class="needle" style="transform:rotate(${(v * 3.6).toFixed(1)}deg) translateZ(22px)"><i></i></div></div>
      <div class="gnum"><b>${fmtPct(p)}</b><span>agree · gate is ${CFG.calibration.gatePct}%</span></div></div>`;
  }

  // Calibration: click a parameter to see every selfie that failed it on one day, with both photos.
  // The day on screen comes from what is loaded; another day is fetched once (roster, photos, AI, locks).
  function galCases(day) {
    if (S.galDays[day]) return S.galDays[day];
    if (!LIVE || day === TODAY) {
      return (S.galDays[day] = { cases: D.audits.filter((a) => a.date === day && a.upload.photos.length).map((a) => {
        const e = EM[a.specialistId];
        return { id: a.id, date: day, specialistId: a.specialistId, name: e.name, empId: e.empId, city: a.city, photos: a.upload.photos, ai: a.ai, review: a.review };
      }) });
    }
    S.galDays[day] = { loading: true };
    fetch(api('/api/day?date=' + day)).then((r) => r.json()).then((res) => {
      if (!res.people) throw new Error(res.error === 'token_expired' ? 'The Scheduler token has expired.' : res.error || 'Could not load this day.');
      const rv = res.reviews || {};
      S.galDays[day] = { cases: res.people.filter((p) => (p.photos || []).length).map((p) => ({
        id: `${day}-s${p.schedId}`, date: day, specialistId: 's' + p.schedId, name: p.name || `Scheduler #${p.schedId}`, empId: p.empId || p.schedId, city: p.city,
        photos: p.photos, ai: p.ai && window.NETRA_AIFOR ? window.NETRA_AIFOR(p.ai, 'U') : {}, review: rv[`${day}-s${p.schedId}`] || null })) };
    }).catch((e) => { S.galDays[day] = { err: e.message || String(e) }; }).then(render);
    return S.galDays[day];
  }
  function galPanel(f) {
    const g = S.gal;
    if (!g) return '';
    const label = paramById(g.pid)?.label || g.pid;
    const days = [];
    for (let d = f.to > TODAY ? TODAY : f.to; d >= f.from && days.length < 31; d = addDays(d, -1)) days.push(d);
    if (!days.includes(g.day)) days.unshift(g.day);
    const head = `<div class="cardhead"><h3>${h(label)} · selfies that failed on ${nice(g.day)}</h3><div class="galctl">
      <select data-act="galDay" aria-label="Day">${days.map((d) => `<option value="${d}" ${d === g.day ? 'selected' : ''}>${nice(d)}</option>`).join('')}</select>
      <button class="ghost sm" data-act="galClose">Close</button></div></div>`;
    const data = galCases(g.day);
    if (data.loading) return `<section class="card gal" id="gal">${head}<p class="muted">Loading ${nice(g.day)}…</p></section>`;
    if (data.err) return `<section class="card gal" id="gal">${head}<div class="errors">${h(data.err)}</div></section>`;
    const rows = data.cases.filter((c) => !activeException(c.specialistId, g.pid, c.date, c.empId)).map((c) => {
      const hv = [c.review, c.review?.second].filter((r) => r?.locked && r.verdicts?.[g.pid]).map((r) => ({ by: r.by, x: r.verdicts[g.pid] }));
      return { c, hv, af: hv.some((r) => r.x.v === 'fail'), nf: c.ai[g.pid]?.v === 'fail' };
    }).filter((r) => r.af || r.nf);
    const groups = [['all', 'All fails', rows], ['auditor', 'Auditor failed', rows.filter((r) => r.af)], ['netra', 'Netra failed', rows.filter((r) => r.nf)],
      ['both', 'Both failed', rows.filter((r) => r.af && r.nf)], ['disagree', 'Only one failed', rows.filter((r) => r.af !== r.nf)]];
    const cur = groups.find(([k]) => k === g.show) || groups[0];
    const chips = groups.map(([k, l, list]) => `<button class="chip ${k === cur[0] ? 'on' : ''}" data-act="galShow" data-v="${k}">${l} · ${list.length}</button>`).join('');
    const MAX = 120;
    const cards = cur[2].slice(0, MAX).map(({ c, hv, nf }) => {
      const ai = c.ai[g.pid];
      const photos = c.photos.map((ph) => ph.url
        ? `<button class="gthumb" data-act="zoom" data-src="${h(ph.url)}" aria-label="Open ${h(ph.kind)} photo of ${h(c.name)}"><img src="${h(ph.url)}" alt="" loading="lazy"><span>${h(ph.kind)}</span></button>`
        : `<div class="gthumb none"><span>${h(ph.kind)} · no image in demo</span></div>`).join('');
      const human = hv.length ? hv.map((r) => `<div>${verdictPill(r.x.v)} <b>${h(r.by)}</b>${r.x.v === 'fail' && (r.x.reasons || []).length ? ` · ${h(r.x.reasons.join(', '))}` : ''}</div>`).join('')
        : '<div class="muted">Not locked by an auditor</div>';
      return `<div class="gcard ${nf ? 'nf' : ''}"><div class="gph">${photos}</div>
        <div class="gwho"><b>${h(c.name)}</b><span class="muted">${h(c.empId)} · ${h(c.city)}</span></div>
        <div class="gv">${human}<div>${verdictPill(ai?.v)} <b>Netra</b>${ai?.v === 'fail' && ai.reason ? ` · ${h(ai.reason)}` : ''}</div></div></div>`;
    }).join('');
    return `<section class="card gal" id="gal">${head}<div class="chips">${chips}</div>
      ${cards ? `<div class="ggrid">${cards}</div>` : `<p class="muted">No selfie failed ${h(label)} on ${nice(g.day)}${cur[0] === 'all' ? '' : ' in this group'}.</p>`}
      ${cur[2].length > MAX ? `<p class="muted">Showing the first ${MAX} of ${cur[2].length}.</p>` : ''}
      <p class="muted">Click a photo for full size. FieldSpecialist with an approved exception for ${h(label)} are left out.</p></section>`;
  }

  function tabDashboard() {
    const f = S.f.dashboard;
    const audits = D.audits.filter((a) => inFilter(a, f));
    const hist = LIVE && ME.admin && S.cal?.data ? histFrom(S.cal.data).filter((a) => inFilter(a, f)) : [];
    const s = calStats(audits.concat(hist));
    const days = [];
    for (let d = f.from; d <= f.to; d = addDays(d, 1)) days.push(d);
    const pts = days.map((d) => ({ x: d, y: s.byDate[d] ? pct(s.byDate[d].a, s.byDate[d].n) : null, n: s.byDate[d]?.n || 0 }));
    const uploaded = audits.filter((a) => !uploadMissed(a));
    const aiCalls = uploaded.reduce((t, a) => t + Object.keys(a.ai).length, 0);
    const aiCant = uploaded.reduce((t, a) => t + Object.values(a.ai).filter((x) => x.v === 'cant').length, 0);
    const queue = audits.filter(inQueue);
    const locked = queue.filter((a) => a.review?.locked);
    const toGo = GATE.pct == null ? null : CFG.calibration.gatePct - GATE.pct;

    const paramRows = Object.entries(s.byParam).map(([pid, v]) => ({ pid, p: paramById(pid)?.label || pid, n: v.n, pc: pct(v.a, v.n) })).sort((a, b) => a.pc - b.pc)
      .map((r) => `<tr class="click" data-act="pgal" data-p="${r.pid}" title="See the selfies that failed ${h(r.p)}"><td>${h(r.p)}</td><td class="num">${r.n.toLocaleString('en-IN')}</td><td class="num"><div class="bar"><span style="width:${Math.max(0, (r.pc - 80) * 5)}%" class="${r.pc >= CFG.calibration.gatePct ? 'ok' : ''}"></span></div>${fmtPct(r.pc)}</td></tr>`).join('');

    const audRows = [...new Set([...AUDITORS, ...D.audits.filter((x) => x.review).map((x) => x.review.by)])].map((name) => {
      const mine = locked.filter((a) => a.review.by === name);
      const todayN = mine.filter((a) => a.date === TODAY).length;
      const al = s.byAud[name];
      const nd = new Set(mine.map((a) => a.date)).size;
      return `<tr><td>${h(name)}</td><td class="num">${mine.length}</td><td class="num">${todayN}</td><td class="num">${nd ? (mine.length / nd).toFixed(1) : '—'}</td><td class="num">${fmtPct(al ? pct(al.a, al.n) : null)}</td></tr>`;
    }).join('');

    const C = s.conf;
    const cell = (a, b) => `<td class="num ${a === b ? 'diag' : ''}">${C[a][b].toLocaleString('en-IN')}</td>`;
    const comments = audits.filter((a) => a.review?.comment).map((a) => ({ a, e: EM[a.specialistId] }));

    // Gate visuals (rolling window) + per-parameter + daily 3D bars (filter window).
    const gateTxt = GATE.met ? 'Gate met' : 'Not live yet';
    const need = CFG.calibration.minParamsInWindow, got = Math.min(GATE.n, need);
    const H = (p) => Math.round((Math.max(80, Math.min(100, p)) - 80) * 13);
    const params = Object.entries(s.byParam).map(([pid, v]) => ({ pid, p: paramById(pid)?.label || pid, n: v.n, pc: pct(v.a, v.n) })).sort((x, y) => y.n - x.n);
    const pbars = params.map((r) => `<div class="pcol click ${S.gal?.pid === r.pid ? 'on' : ''}" data-act="pgal" data-p="${r.pid}" role="button" tabindex="0" title="See the selfies that failed ${h(r.p)}"><b class="${toneOf(r.pc) === 'low' ? 'lowt' : ''}">${fmtPct(r.pc)}</b>${iso(H(r.pc), toneOf(r.pc))}<span>${h(r.p)}</span><em>${r.n.toLocaleString('en-IN')} calls</em></div>`).join('');
    const last = days.slice(-14);
    const DH = (p) => Math.round((Math.max(88, Math.min(100, p)) - 88) * 11);
    const dbars = last.map((d) => { const v = s.byDate[d]; const p = v ? pct(v.a, v.n) : null;
      return `<div class="dcol" title="${nice(d)}: ${p == null ? 'no calls' : fmtPct(p) + ' on ' + v.n + ' calls'}">${p == null ? '<div class="iso empty"></div>' : iso(DH(p), p >= CFG.calibration.gatePct ? 'ok' : 'mid', 26, 10)}<span class="${d === TODAY ? 'today' : ''}">${new Date(d + 'T00:00:00').getDate()}</span></div>`; }).join('');
    const beard = s.byParam.facial_hair ? pct(s.byParam.facial_hair.a, s.byParam.facial_hair.n) : null;

    return `${filterBar('dashboard')}
      ${galPanel(f)}
      ${LIVE && ME.admin ? reviewerPanel(f) : ''}
      <div class="gategrid">
        <section class="dpanel">
          <div class="dph"><h2>Does Netra see what we see?</h2><span class="badge ${GATE.met ? 'ok' : 'demo'}">${gateTxt}</span></div>
          ${gateGauge(GATE.pct)}
          <div class="calls"><div class="cl"><b>Compared calls</b><span><strong>${GATE.n.toLocaleString('en-IN')}</strong> of ${need.toLocaleString('en-IN')} needed</span></div>
            <div class="bar3d"><i class="track"></i><i class="tracktop"></i><i class="fill" style="width:calc((100% - 14px) * ${(got / need).toFixed(3)})"></i><i class="filltop" style="width:calc((100% - 14px) * ${(got / need).toFixed(3)})"></i></div></div>
          <p class="dnote">${GATE.met ? 'Gate met — Netra results now go out directly. People only check Not clear selfies and the daily sample.' : `Until Netra passes the gate, a person checks every Netra Fail, every Not clear, and 1 in ${Math.round(100 / CFG.calibration.samplePct)} Passes.`}</p>
        </section>
        <section class="dpanel wide">
          <div class="dph"><h2>Agreement by parameter</h2><div class="legend3"><span><i class="ok"></i>At or above gate</span><span><i class="mid"></i>Below</span><span><i class="low"></i>Under 90%</span></div></div>
          ${params.length ? `<div class="xscroll"><div class="pbars"><div class="gline" style="bottom:${70 + H(CFG.calibration.gatePct)}px"><span>${CFG.calibration.gatePct}% gate</span></div>${pbars}</div></div>` : `<div class="empty">${LIVE && ME.admin && S.cal?.loading ? 'Loading locked reviews for these dates…' : LIVE && !ME.admin ? `Only ${nice(TODAY)} is loaded. Pick another day at the top right.` : 'No selfie in these dates has both a Netra answer and a locked review yet.'}</div>`}
          ${beard != null && beard < CFG.calibration.gatePct ? `<div class="warnbox"><svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M12 7v6M12 16.5v.5"/></svg><span>Beard / moustache agreement is ${fmtPct(beard)}, below the ${CFG.calibration.gatePct}% gate. The new beard rule (a trimmed, well-kept beard passes) is in the AI-accuracy update.</span></div>` : ''}
        </section>
        <section class="dpanel full">
          <h2>Daily agreement · last ${last.length} days</h2>
          <div class="xscroll"><div class="dbars"><div class="gline" style="bottom:${28 + DH(CFG.calibration.gatePct)}px"></div>${dbars}</div></div>
        </section>
      </div>
      <div class="kpis">
        ${kpi(`Rolling ${CFG.calibration.windowDays}-day agreement`, fmtPct(GATE.pct), GATE.met ? 'Gate met — human audit can stop' : `${toGo != null && toGo > 0 ? toGo.toFixed(1) + ' pts' : 'sample'} to go to ${CFG.calibration.gatePct}% · ${GATE.n.toLocaleString('en-IN')}/${CFG.calibration.minParamsInWindow.toLocaleString('en-IN')} calls`, GATE.met ? 'good' : 'warn')}
        ${kpi('Agreement in filter', fmtPct(s.pct), `${s.agree.toLocaleString('en-IN')} of ${s.n.toLocaleString('en-IN')} parameter calls match`)}
        ${kpi('Reviews locked', `${locked.length}/${queue.length}`, 'in the human queue for this filter')}
        ${kpi('Netra not-clear rate', fmtPct(pct(aiCant, aiCalls)), `${aiCant.toLocaleString('en-IN')} of ${aiCalls.toLocaleString('en-IN')} calls sent to humans`)}
      </div>
      <div class="grid2">
        <div class="card"><h3>Auditor productivity and alignment</h3><p class="muted">If one auditor sits far below the others, coach the auditor before blaming Netra.</p>
          <table class="tbl"><thead><tr><th>Auditor</th><th class="num">Locked</th><th class="num">Today</th><th class="num">Per day</th><th class="num">Agrees with Netra</th></tr></thead>
          <tbody>${audRows}<tr class="total"><td>Total</td><td class="num">${locked.length}</td><td class="num">${locked.filter((a) => a.date === TODAY).length}</td><td></td><td class="num">${fmtPct(s.pct)}</td></tr></tbody></table>
          <h3 class="mt">Netra (rows) vs auditor (columns)</h3>
          <table class="tbl conf"><thead><tr><th></th><th class="num">Pass</th><th class="num">Fail</th><th class="num">Not clear</th></tr></thead><tbody>
            <tr><th>Pass</th>${cell('pass', 'pass')}${cell('pass', 'fail')}${cell('pass', 'cant')}</tr>
            <tr><th>Fail</th>${cell('fail', 'pass')}${cell('fail', 'fail')}${cell('fail', 'cant')}</tr>
            <tr><th>Not clear</th>${cell('cant', 'pass')}${cell('cant', 'fail')}${cell('cant', 'cant')}</tr></tbody></table></div>
        <div class="card"><h3>Where Netra and auditors differ most</h3><p class="muted">Weakest parameter first. These need prompt tuning before the gate.</p>
          <table class="tbl"><thead><tr><th>Parameter</th><th class="num">Calls</th><th class="num">Agreement</th></tr></thead><tbody>${paramRows || '<tr><td colspan="3" class="muted">No locked reviews in this filter.</td></tr>'}</tbody></table></div>
      </div>
      <div class="card"><div class="cardhead"><h3>Auditor comments and bug notes (${comments.length})</h3><button data-act="exportComments">Export CSV</button></div>
        ${comments.length ? `<table class="tbl"><thead><tr><th>Date</th><th>FieldSpecialist</th><th>By</th><th>Time</th><th>Comment</th></tr></thead><tbody>${comments.map(({ a, e }) => `<tr><td>${nice(a.date)}</td><td>${h(e.name)} · ${h(e.empId)}</td><td>${h(a.review.by)}</td><td>${h(a.review.at.slice(11, 16))}</td><td>${h(a.review.comment)}</td></tr>`).join('')}</tbody></table>` : '<div class="muted">No comments in this filter yet.</div>'}</div>`;
  }

  // ---------- TAB 3: upload compliance ----------
  function missedRows(f) {
    return D.audits.filter((a) => inFilter(a, f) && (uploadMissed(a) || a.upload.status === 'one')).map((a) => ({ a, e: EM[a.specialistId] }))
      .sort((x, y) => (x.a.city + x.a.status).localeCompare(y.a.city + y.a.status) || x.e.name.localeCompare(y.e.name));
  }
  const statusText = (a) => a.upload.status === 'none' ? 'Not uploaded' : a.upload.status === 'late' ? `Late — uploaded ${a.upload.photos[0].at}` : `Only 1 of 2 photos (${a.upload.photos[0].at})`;

  function emailText(rows, f) {
    const cities = [...new Set(rows.map((r) => r.a.city))];
    const range = f.from === f.to ? nice(f.from) : `${nice(f.from)} – ${nice(f.to)}`;
    let t = `To: ${cities.map((c) => CFG.reportRecipients.cityHeads[c] || c).join('; ')}\nCc: ${CFG.reportRecipients.director}\nSubject: Grooming selfie — not uploaded / late — ${range}\n\nHi,\n\nThese FieldSpecialist were on the Scheduler roster but did not upload their grooming selfie in time. A selfie after the cut-off counts as not uploaded (S1 cut-off ${CFG.shifts.S1.deadline}; other shifts: before shift start).\n`;
    for (const c of cities) {
      const cr = rows.filter((r) => r.a.city === c && uploadMissed(r.a));
      if (!cr.length) continue;
      const none = cr.filter((r) => r.a.upload.status === 'none'), late = cr.filter((r) => r.a.upload.status === 'late');
      t += `\n${c.toUpperCase()} — ${none.length} not uploaded, ${late.length} late\n`;
      for (const r of [...none, ...late]) t += `  • ${r.e.name} (${r.e.empId}) · ${catLabel(r.a.category)} · ${shiftText(r.a)}${f.from !== f.to ? ' · ' + nice(r.a.date) : ''} · ${statusText(r.a)}\n`;
    }
    t += `\nPlease follow up with these FieldSpecialist.\n\nNetra grooming audit`;
    return t;
  }

  function tabUploads() {
    const f = S.f.uploads;
    const rows = missedRows(f);
    const rostered = D.audits.filter((a) => inFilter(a, f));
    const none = rows.filter((r) => r.a.upload.status === 'none').length;
    const late = rows.filter((r) => r.a.upload.status === 'late').length;
    const one = rows.filter((r) => r.a.upload.status === 'one').length;
    const byCity = CFG.cities.map((c) => {
      const ros = rostered.filter((a) => a.city === c).length;
      const cr = rows.filter((r) => r.a.city === c);
      return { c, ros, none: cr.filter((r) => r.a.upload.status === 'none').length, late: cr.filter((r) => r.a.upload.status === 'late').length, one: cr.filter((r) => r.a.upload.status === 'one').length };
    }).filter((x) => x.ros);

    return `${filterBar('uploads')}
      <div class="kpis">
        ${kpi('On roster', rostered.length.toLocaleString('en-IN'), 'FieldSpecialist shifts active on Scheduler')}
        ${kpi('Not uploaded', none, 'no selfie at all', none ? 'warn' : '')}
        ${kpi('Uploaded late', late, 'after cut-off — counted as not uploaded', late ? 'warn' : '')}
        ${kpi('1 of 2 photos', one, 'goes to auditors as not clear')}
      </div>
      <div class="grid2">
        <div class="card"><h3>By city</h3><table class="tbl"><thead><tr><th>City</th><th class="num">On roster</th><th class="num">Not uploaded</th><th class="num">Late</th><th class="num">1 of 2</th></tr></thead>
          <tbody>${byCity.map((x) => `<tr><td>${x.c}</td><td class="num">${x.ros}</td><td class="num">${x.none}</td><td class="num">${x.late}</td><td class="num">${x.one}</td></tr>`).join('')}</tbody></table>
          <h3 class="mt">Auto-report schedule</h3>
          <p class="muted">S1: sent daily at ${CFG.shifts.S1.deadline} + 15 min. Other shifts: 15 min after each shift start. One mail per city to its City Logistics Head, with the ${h(CFG.reportRecipients.director)} copied.</p></div>
        <div class="card"><div class="cardhead"><h3>Report preview</h3><div><button data-act="copyEmail">Copy email</button> <button data-act="exportMissed">Download CSV</button></div></div>
          <pre class="email">${h(emailText(rows, f))}</pre></div>
      </div>
      <div class="card"><h3>FieldSpecialist list (${rows.length})</h3><table class="tbl"><thead><tr><th>Date</th><th>FieldSpecialist</th><th>Emp ID</th><th>City</th><th>Category</th><th>Shift</th><th>Cut-off</th><th>Status</th></tr></thead>
        <tbody>${rows.map(({ a, e }) => `<tr><td>${nice(a.date)}</td><td>${h(e.name)}</td><td>${h(e.empId)}</td><td>${h(a.city)}</td><td>${catLabel(a.category)}</td><td>${h(shiftText(a))}</td><td>${cutoff(a)}</td><td><span class="tag ${a.upload.status === 'one' ? '' : 'bad'}">${h(statusText(a))}</span></td></tr>`).join('') || '<tr><td colspan="8" class="muted">Everyone on the roster uploaded on time.</td></tr>'}</tbody></table></div>`;
  }

  // ---------- TAB 4: grooming scores ----------
  function tabScores() {
    const f = S.f.scores;
    const bucketOf = f.period === 'week' ? weekStart : (iso) => iso.slice(0, 7);
    const bucketName = (b) => f.period === 'week' ? `Wk of ${nice(b)}` : new Date(b + '-01T00:00:00').toLocaleDateString('en-IN', { month: 'short', year: 'numeric' });
    const scoped = D.audits.filter((a) => (f.category === 'ALL' || a.category === f.category) && (f.city === 'ALL' || a.city === f.city) && inShifts(a, f) && matchesQ(a, f.q));
    const buckets = [...new Set(scoped.map((a) => bucketOf(a.date)))].sort().slice(f.period === 'week' ? -6 : -3);
    const cur = f.bucket && buckets.includes(f.bucket) ? f.bucket : buckets[buckets.length - 1];
    const memo = new Map();
    const oc = (a) => { if (!memo.has(a.id)) memo.set(a.id, outcome(a)); return memo.get(a.id); };
    const score = (list) => { let pass = 0, den = 0; for (const a of list) { const o = oc(a); if (o === 'pass') { pass++; den++; } else if (o === 'fail' || o === 'missed') den++; } return { s: pct(pass, den), den }; };

    const cityRows = ['__ALL__', ...CFG.cities].map((c) => {
      const cells = buckets.map((b) => { const r = score(scoped.filter((a) => bucketOf(a.date) === b && (c === '__ALL__' || a.city === c))); return `<td class="num ${r.s == null ? '' : r.s >= 90 ? 'g' : r.s >= 80 ? 'a' : 'r'}">${fmtPct(r.s)}</td>`; }).join('');
      return `<tr class="${c === '__ALL__' ? 'total' : ''}"><td>${c === '__ALL__' ? 'Overall' : c}</td>${cells}</tr>`;
    }).join('');

    const inCur = scoped.filter((a) => bucketOf(a.date) === cur);
    // ServiceHub, eClinic and At-home side by side for each city (the Category filter above still narrows it).
    const cats = CFG.categories.filter((c) => inCur.some((a) => a.category === c.id));
    const cell = (list) => { const r = score(list); return `<td class="num ${r.s == null ? '' : r.s >= 90 ? 'g' : r.s >= 80 ? 'a' : 'r'}">${fmtPct(r.s)}${r.den ? `<div class="muted">${r.den}</div>` : ''}</td>`; };
    const catRows = ['__ALL__', ...CFG.cities].map((c) => {
      const inCity = inCur.filter((a) => c === '__ALL__' || a.city === c);
      return `<tr class="${c === '__ALL__' ? 'total' : ''}"><td>${c === '__ALL__' ? 'Overall' : c}</td>${cats.map((k) => cell(inCity.filter((a) => a.category === k.id))).join('')}${cell(inCity)}</tr>`;
    }).join('');
    const paramFails = {};
    const per = {};
    for (const a of inCur) {
      const o = oc(a);
      const p = (per[a.specialistId] = per[a.specialistId] || { failDays: 0, missed: 0, params: {} });
      if (o === 'missed') { p.missed++; p.failDays++; continue; }
      if (o !== 'fail') continue;
      p.failDays++;
      for (const prm of paramsFor(genderOf(EM[a.specialistId]))) {
        if (activeException(a.specialistId, prm.id, a.date)) continue;
        const v = a.review?.locked ? a.review.verdicts[prm.id]?.v : a.ai[prm.id]?.v;
        if (v === 'fail') { paramFails[prm.label] = (paramFails[prm.label] || 0) + 1; p.params[prm.label] = (p.params[prm.label] || 0) + 1; }
      }
    }
    const thr = CFG.repeatOffender[f.period];
    const offenders = Object.entries(per).filter(([, v]) => v.failDays >= thr).map(([id, v]) => ({ e: EM[id], ...v })).sort((a, b) => b.failDays - a.failDays);
    const pf = Object.entries(paramFails).sort((a, b) => b[1] - a[1]);
    const maxPf = pf[0]?.[1] || 1;
    S._offenders = offenders;
    const cs = score(inCur);

    const extra = `<label>Period<select data-act="filter" data-k="scores" data-f="period"><option value="week" ${f.period === 'week' ? 'selected' : ''}>Weekly</option><option value="month" ${f.period === 'month' ? 'selected' : ''}>Monthly</option></select></label>
      <label>Showing<select data-act="filter" data-k="scores" data-f="bucket">${buckets.map((b) => `<option value="${b}" ${b === cur ? 'selected' : ''}>${bucketName(b)}</option>`).join('')}</select></label>`;

    return `${filterBar('scores', { noDates: true, extra })}
      <div class="kpis">
        ${kpi(`Grooming score · ${bucketName(cur)}`, fmtPct(cs.s), `${cs.den.toLocaleString('en-IN')} selfies counted`, cs.s >= 90 ? 'good' : 'warn')}
        ${kpi('Repeat offenders', offenders.length, `${thr}+ failing days in the ${f.period}`, offenders.length ? 'warn' : '')}
        ${kpi('Most-missed parameter', pf[0] ? h(pf[0][0]) : '—', pf[0] ? `${pf[0][1]} fails` : '')}
      </div>
      <div class="card"><h3>Grooming score by city</h3><p class="muted">Score = selfies that were on time and passed every parameter ÷ all selfies due. Late or missing selfies count as a fail. Exempt parameters and "not clear" selfies are left out.</p>
        <table class="tbl"><thead><tr><th>City</th>${buckets.map((b) => `<th class="num">${bucketName(b)}</th>`).join('')}</tr></thead><tbody>${cityRows}</tbody></table></div>
      <div class="card"><h3>Grooming score by city and work type · ${bucketName(cur)}</h3><p class="muted">Work type comes from the FieldSpecialist's TrainingAcademy department. The small number is selfies counted.</p>
        <table class="tbl"><thead><tr><th>City</th>${cats.map((k) => `<th class="num">${h(k.label)}</th>`).join('')}<th class="num">All</th></tr></thead><tbody>${catRows}</tbody></table></div>
      <div class="grid2">
        <div class="card"><h3>Fails by parameter · ${bucketName(cur)}</h3>${pf.map(([k, v]) => `<div class="hbar"><span class="hl">${h(k)}</span><span class="hb"><i style="width:${(100 * v) / maxPf}%"></i></span><span class="hv">${v}</span></div>`).join('') || '<div class="muted">No fails.</div>'}</div>
        <div class="card"><div class="cardhead"><h3>Repeat offenders · ${bucketName(cur)}</h3><button data-act="exportOffenders">Download CSV</button></div>
          <table class="tbl"><thead><tr><th>FieldSpecialist</th><th>City</th><th>Category</th><th class="num">Failing days</th><th class="num">Not uploaded / late</th><th>Most failed</th></tr></thead>
          <tbody>${offenders.map((o) => `<tr><td>${h(o.e.name)}<div class="muted">${h(o.e.empId)}</div></td><td>${h(o.e.city)}</td><td>${catLabel(o.e.category)}</td><td class="num">${o.failDays}</td><td class="num">${o.missed}</td><td>${h(Object.entries(o.params).sort((a, b) => b[1] - a[1]).slice(0, 2).map(([k, v]) => `${k} (${v})`).join(', ') || '—')}</td></tr>`).join('') || '<tr><td colspan="6" class="muted">No repeat offenders.</td></tr>'}</tbody></table></div>
      </div>`;
  }

  // ---------- TAB 5: results ----------
  function tabResults() {
    const f = S.f.results;
    const list = D.audits.filter((a) => inFilter(a, f)).map(resultFor).filter(Boolean).sort((a, b) => (a.date < b.date ? 1 : -1));
    S._results = list;
    const count = (...rs) => list.filter((r) => rs.includes(r.result)).length;
    return `${filterBar('results')}
      <div class="kpis">${kpi('Pass', count('pass'), 'every parameter passed')}${kpi('Fail', count('fail'), 'one or more parameters failed')}
        ${kpi('Not clear', count('cant'), 'photo could not be judged')}${kpi('Not uploaded / late', count('none', 'late'), 'missed the cut-off')}</div>
      <div class="card"><div class="cardhead"><h3>Result log</h3><button data-act="exportResults">Download CSV</button></div>
        <p class="muted">One row per selfie. Selfies still waiting for a person are not shown until they are locked.</p>
        <table class="tbl"><thead><tr><th>Date</th><th>FieldSpecialist</th><th>City</th><th>Shift</th><th>Result</th><th>Details</th><th>Decided by</th></tr></thead>
        <tbody>${list.slice(0, 500).map((r) => `<tr><td class="nw">${nice(r.date)}</td><td class="nw">${h(r.name)}<div class="muted">${h(r.empId)}</div></td><td class="nw">${h(r.city)}</td><td>${r.shift}</td><td><span class="pill ${r.result}">${resultLabel[r.result]}</span></td><td>${h(r.details)}</td><td>${h(r.source)}</td></tr>`).join('') || '<tr><td colspan="7" class="muted">No results.</td></tr>'}</tbody></table></div>`;
  }

  // ---------- TAB 6: exceptions ----------
  function tabExceptions() {
    const x = S.exForm;
    const editing = x.editId ? store.exceptions.find((q) => q.id === x.editId) : null;
    const e = EM[x.specialistId] || (editing && D.specialist.find((m) => String(m.empId) === String(editing.empId)));
    const params = e ? paramsFor(genderOf(e)) : CFG.parameters;
    const to = addDays(x.from, Math.max(1, Number(x.days) || 1) - 1);
    const status = (ex) => ex.to < TODAY ? ['Ended', ''] : ex.from > TODAY ? ['Upcoming', 'warn'] : ['Active', 'ok'];
    // One search box finds an FieldSpecialist to add, and narrows the list below (name, any part, or Emp ID).
    const found = findEm(x.find);
    if (!editing && x.find && found.length === 1 && x.specialistId !== found[0].id) { x.specialistId = found[0].id; x.paramId = ''; }
    const fq = (x.find || '').trim().toLowerCase();
    const shown = store.exceptions.filter((ex) => !fq || (ex.name || '').toLowerCase().includes(fq) || String(ex.empId || '').toLowerCase().includes(fq));
    const rows = [...shown].sort((a, b) => (a.to < b.to ? 1 : -1)).map((ex) => {
      const [st, cls] = status(ex);
      return `<tr><td>${h(ex.name)}</td><td>${h(ex.empId)}</td><td>${h(ex.city)}</td><td>${h(paramById(ex.paramId)?.label || ex.paramId)}</td><td>${h(ex.type)}${ex.note ? `<div class="muted">${h(ex.note)}</div>` : ''}</td>
        <td>${nice(ex.from)} – ${nice(ex.to)}</td><td>${h(ex.approvedBy)}</td><td><span class="tag ${cls}">${st}</span></td>
        <td class="exacts">${!ME.admin ? '' : S.exDel === ex.id
          ? `<span class="muted">Delete this exception?</span> <button class="danger" data-act="delExYes" data-id="${ex.id}">Delete</button> <button data-act="delExNo">Keep</button>`
          : `<button data-act="editEx" data-id="${ex.id}">Edit</button>${st === 'Active' ? ` <button data-act="endEx" data-id="${ex.id}">End today</button>` : ''} <button data-act="delEx" data-id="${ex.id}">Delete</button>`}
          ${ex.editedBy ? `<div class="muted">Edited by ${h(ex.editedBy.split('@')[0])}</div>` : ''}</td></tr>`;
    }).join('');
    return `<div class="grid2">
      <div class="card"><h3>${editing ? `Edit exception · ${h(editing.name || editing.empId)}` : 'Add exception'}</h3><p class="muted">For religious, ritual or medical reasons. During the dates, Netra and auditors skip this parameter for this FieldSpecialist: it is not marked. Marking starts again by itself the day after it ends.</p>
        <div class="form">
          ${editing ? `<label>FieldSpecialist<input value="${h(editing.name || '')}" disabled></label>` : `<label>Find FieldSpecialist<input type="search" autocomplete="off" spellcheck="false" data-act="exFind" value="${h(x.find || '')}" placeholder="Name or Emp ID"></label>
          <label>FieldSpecialist${x.find ? ` <span class="muted">(${found.length} found)</span>` : ''}<select data-act="ex" data-f="specialistId"><option value="">${found.length ? 'Choose FieldSpecialist…' : 'No FieldSpecialist matches'}</option>${found.slice(0, 300).map((m) => `<option value="${m.id}" ${x.specialistId === m.id ? 'selected' : ''}>${h(m.name)} · ${h(m.empId)} · ${h(m.city)}</option>`).join('')}</select></label>`}
          <div class="row2"><label>Employee ID<input value="${h(editing?.empId || e?.empId || '')}" disabled></label><label>City<input value="${h(editing?.city || e?.city || '')}" disabled></label></div>
          <label>Exception for (parameter)<select data-act="ex" data-f="paramId"><option value="">Choose parameter…</option>${params.map((p) => `<option value="${p.id}" ${x.paramId === p.id ? 'selected' : ''}>${h(p.label)}</option>`).join('')}</select></label>
          <div class="row2"><label>Reason type<select data-act="ex" data-f="type">${CFG.exceptionTypes.map((t) => `<option ${x.type === t ? 'selected' : ''}>${t}</option>`).join('')}</select></label>
            <label>Details<input data-act="exText" data-f="note" value="${h(x.note)}" placeholder="E.g. vow, festival, skin condition"></label></div>
          <div class="row2"><label>Start date<input type="date" data-act="ex" data-f="from" value="${x.from}"></label><label>Duration (days)<input type="number" min="1" data-act="ex" data-f="days" value="${x.days}"></label></div>
          <div class="muted">Ends on ${nice(to)}.</div>
          <label>Approved by<input data-act="exText" data-f="approvedBy" value="${h(x.approvedBy)}" placeholder="Name and role of approver"></label>
          ${S.exError ? `<div class="errors">${h(S.exError)}</div>` : ''}
          ${editing ? '<div class="row2"><button class="primary" data-act="addEx">Save changes</button><button data-act="exCancel">Cancel</button></div>' : '<button class="primary" data-act="addEx">Save exception</button>'}
        </div></div>
      <div class="card"><h3>How exceptions are applied</h3><ul class="plain">
        <li>The parameter shows as <span class="pill exempt">Exempt</span> in the review screen, with who approved it and the end date.</li>
        <li>It is left out of the grooming score, the calibration numbers and the result log.</li>
        <li>Other parameters for the same FieldSpecialist are still marked as usual.</li>
        <li>"End today" closes an exception early, for example when a medical issue clears. "Edit" changes the parameter, reason, dates or approver; "Delete" removes it. Both are recorded with who did it.</li>
        ${LIVE ? '<li>Saved for everyone: auditors see it at once, and Netra does not fail or flag this parameter for the FieldSpecialist on these dates.</li>' : ''}</ul></div>
    </div>
    <div class="card"><h3>${fq ? `Exceptions matching “${h(x.find.trim())}” (${shown.length} of ${store.exceptions.length})` : `All exceptions (${store.exceptions.length})`}</h3><table class="tbl"><thead><tr><th>FieldSpecialist</th><th>Emp ID</th><th>City</th><th>Parameter</th><th>Reason</th><th>Dates</th><th>Approved by</th><th>Status</th><th></th></tr></thead><tbody>${rows}</tbody></table></div>`;
  }

  // ---------- TAB 7: settings ----------
  function tabSettings() {
    const ed = ME.admin;                                 // only admins see add / remove / edit controls
    const params = CFG.parameters.map((p) => `<div class="setp"><div class="setp-h"><b>${h(p.label)}</b>${p.paused ? ' <span class="tag">Paused</span>' : ''} <span class="muted">${p.gender === 'all' ? 'All' : p.gender === 'M' ? 'Male only' : 'Female only'}</span></div>
      <ul class="plain">${p.failReasons.map((fr, i) => `<li>${h(fr.label)} ${ed ? `<button class="x" data-act="delReason" data-p="${p.id}" data-i="${i}" title="Remove">×</button>` : ''}</li>`).join('')}</ul>
      ${ed ? `<div class="addrow"><input placeholder="New fail reason" id="nr-${p.id}"><button data-act="addReason" data-p="${p.id}">Add</button></div>` : ''}</div>`).join('');
    const lockNote = ed ? '' : `<div class="note">View only. Only admins (${h(ME.adminNames?.join(', ') || 'QualityLead, OperationsLead, TrainingLead')}) can change settings.</div>`;
    return `${lockNote}<div class="grid2 ${ed ? '' : 'ro'}">
      <div class="card"><h3>Fail reasons per parameter</h3><p class="muted">These are the dropdowns auditors see.${ed ? ' Add or remove here; changes reach every auditor.' : ''}</p>${params}</div>
      <div>
        <div class="card"><h3>"Not clear" reasons</h3><ul class="plain">${CFG.cantTellReasons.map((r, i) => `<li>${h(r)} ${r === 'Other' || !ed ? '' : `<button class="x" data-act="delCant" data-i="${i}">×</button>`}</li>`).join('')}</ul>
          ${ed ? '<div class="addrow"><input placeholder="New reason" id="nc"><button data-act="addCant">Add</button></div>' : ''}</div>
        <div class="card"><h3>Upload cut-off by shift</h3><p class="muted">A selfie after the cut-off counts as not uploaded.</p>
          <table class="tbl">${Object.entries(CFG.shifts).map(([k, v]) => `<tr><td>${k}</td><td><input type="time" ${ed ? '' : 'disabled'} data-act="shiftTime" data-s="${k}" value="${v.deadline}"></td></tr>`).join('')}${Object.entries(CFG.shiftsByCategory || {}).flatMap(([c, m]) => Object.entries(m).map(([k, v]) => `<tr><td>${h(catLabel(c))} ${k}</td><td>${h(v.deadline)} <span class="muted">(ServiceHub timing)</span></td></tr>`)).join('')}</table></div>
        <div class="card"><h3>Calibration gate</h3><div class="form">
          <label>Target agreement %<input type="number" step="0.1" ${ed ? '' : 'disabled'} data-act="cal" data-f="gatePct" value="${CFG.calibration.gatePct}"></label>
          <label>Held over (days)<input type="number" ${ed ? '' : 'disabled'} data-act="cal" data-f="windowDays" value="${CFG.calibration.windowDays}"></label>
          <label>Minimum compared calls in window<input type="number" ${ed ? '' : 'disabled'} data-act="cal" data-f="minParamsInWindow" value="${CFG.calibration.minParamsInWindow}"></label>
          <label>Daily random sample of Netra passes (%)<input type="number" ${ed ? '' : 'disabled'} data-act="cal" data-f="samplePct" value="${CFG.calibration.samplePct}"></label></div></div>
        <div class="card"><h3>Report recipients</h3><div class="form">
          <label>Director<input ${ed ? '' : 'disabled'} data-act="recip" data-f="director" value="${h(CFG.reportRecipients.director)}"></label>
          ${CFG.cities.map((c) => `<label>${c}<input ${ed ? '' : 'disabled'} data-act="recip" data-c="${h(c)}" value="${h(CFG.reportRecipients.cityHeads[c] || '')}"></label>`).join('')}</div></div>
        ${LIVE ? '' : '<div class="card"><h3>Demo data</h3><p class="muted">Clears reviews, exceptions and settings saved in this browser.</p><button data-act="reset">Reset demo</button></div>'}
      </div></div>`;
  }

  // ---------- render ----------
  const TABS = [
    ['calibrate', 'Review'], ['dashboard', 'Calibration'], ['uploads', 'Uploads'],
    ['scores', 'Cities'], ['results', 'Results'], ['exceptions', 'Exceptions'], ['settings', 'Settings'],
  ];
  const PAGE = {
    calibrate: ['Calibration review', 'Mark each selfie blind, then compare with Netra.'],
    dashboard: ['Calibration dashboard', 'How often Netra agrees with the auditors, against the 97% target.'],
    uploads: ['Upload compliance', 'Who did not upload a selfie, or uploaded after the cut-off.'],
    scores: ['Grooming scores', 'Weekly and monthly scores by city, and repeat offenders.'],
    results: ['Results', 'Pass, Fail or Not clear for every selfie.'],
    exceptions: ['Exceptions', 'Approved religious, ritual or medical exceptions, with end dates.'],
    settings: ['Settings', 'Fail reasons, cut-off times, the gate and report recipients.'],
  };
  const ic = (d) => `<svg viewBox="0 0 24 24" aria-hidden="true">${d}</svg>`;
  const ICON = {
    calibrate: ic('<rect x="3" y="4" width="18" height="16" rx="3"/><path d="M8 12l3 3 5-6"/>'),
    dashboard: ic('<path d="M4 19V9M10 19V5M16 19v-7M22 19H2"/>'),
    uploads: ic('<path d="M12 16V4M7 9l5-5 5 5M4 20h16"/>'),
    scores: ic('<path d="M12 3l2.6 5.6 6 .7-4.5 4.1 1.2 6L12 16.5 6.7 19.4l1.2-6L3.4 9.3l6-.7z"/>'),
    results: ic('<path d="M8 6h12M8 12h12M8 18h12"/><circle cx="4" cy="6" r="1"/><circle cx="4" cy="12" r="1"/><circle cx="4" cy="18" r="1"/>'),
    exceptions: ic('<path d="M12 3l8 3v6c0 4.5-3.4 8-8 9-4.6-1-8-4.5-8-9V6z"/>'),
    settings: ic('<circle cx="12" cy="12" r="3"/><path d="M12 2v3M12 19v3M2 12h3M19 12h3M4.9 4.9 7 7M17 17l2.1 2.1M4.9 19.1 7 17M17 7l2.1-2.1"/>'),
  };
  const QCOUNT = () => D.audits.filter((a) => inQueue(a) && !a.review?.locked && a.date === TODAY).length;
  const VIEWS = { calibrate: tabCalibrate, dashboard: tabDashboard, uploads: tabUploads, scores: tabScores, results: tabResults, exceptions: tabExceptions, settings: tabSettings };

  function render() {
    const y = window.scrollY;
    const qs = document.querySelector('.queue')?.scrollTop;
    const [title, desc] = PAGE[S.tab];
    const entering = S.renderedTab !== S.tab;           // entrance animations only when a page opens
    const panelEnter = S.renderedSel !== S.selected;     // and when a different selfie is opened
    S._panelEnter = panelEnter && !entering;
    if (panelEnter) S._openT = Date.now();              // clock for "usual time each"
    const qAll = D.audits.filter((a) => inQueue(a) && a.date === TODAY).length;
    const qDone = qAll - QCOUNT();
    document.getElementById('app').innerHTML = `
      <div class="app">
        <header class="top">
          <div class="brand"><span class="logo"><img src="assets/illo/01-mark-netra.jpg" alt="Netra"></span>
            <div><div class="title">Netra</div><div class="sub">Grooming audit</div></div></div>
          <nav aria-label="Sections">${TABS.map(([k, l]) => `<button class="tab ${S.tab === k ? 'on' : ''}" data-act="tab" data-v="${k}">${l}${k === 'calibrate' && QCOUNT() ? `<em>${QCOUNT()}</em>` : ''}</button>`).join('')}</nav>
          <div class="tright">
            <span class="chipdate">${new Date(TODAY + 'T00:00:00').toLocaleDateString('en-IN', { weekday: 'short', day: 'numeric', month: 'short' })}</span>
            ${liveTokenBadge()}
            ${LIVE ? `<input class="dayin" type="date" data-act="day" value="${TODAY}" aria-label="Load another day">` : ''}
            <span class="whoami" title="${h(ME.email || 'Demo: no sign-in')}"><i>${[ME.auditor && 'Auditor', ME.superAdmin ? 'Super admin' : ME.admin && 'Admin'].filter(Boolean).join(' · ') || 'View only'}${ME.demo ? ' · demo' : ''}</i><b>${h(ME.name)}</b></span>
          </div>
          <div class="dayline" title="${qDone} of ${qAll} selfies in today's queue locked"><i style="width:${qAll ? (100 * qDone) / qAll : 0}%"></i></div>
        </header>
        ${S.connectOpen ? connectBox() : ''}
        ${S.tab === 'calibrate' ? '' : `<div class="pagehead ${entering ? 'enter' : ''}"><h1>${title}</h1><p>${desc}</p></div>`}
        <main class="${entering ? 'enter' : ''} ${S.tab === 'calibrate' ? 'wide' : ''}">${VIEWS[S.tab]()}</main>
      </div>
      ${S.toast ? `<div class="toast">${h(S.toast)}</div>` : ''}
      ${S.zoom ? `<div class="lightbox" data-act="unzoom"><img src="${h(S.zoom)}" alt="Selfie, full size"><span class="lb-x">Esc to close</span></div>` : ''}`;
    S.renderedTab = S.tab; S.renderedSel = S.selected;
    S.just = null; S.celebrate = null;                    // one-shot animation flags
    if (entering) countUp();
    if (entering || S._panelEnter) setTimeout(() => document.querySelectorAll('.enter, .swap').forEach((el) => el.classList.remove('enter', 'swap')), 1700);
    window.scrollTo(0, y);
    const q = document.querySelector('.queue'); if (q && qs != null) q.scrollTop = qs;
    bindBookmarkDrag();
  }
  // Shared Scheduler JWT (one for every reviewer). Zest-style bookmark reads AUTH_TOKEN on
  // scheduler.ops.example.org and posts it back here; POST /api/token saves it for everyone.
  const SCHED_ORIGIN = 'https://scheduler.ops.example.org';
  const SCHED_LOGIN = SCHED_ORIGIN + '/login?ref=%2F';
  const BOOKMARK_SEEN = 'netra.sched.bookmark';
  function bookmarkletHref() {
    // Must surface the JWT in a prompt: clipboard from javascript: bookmarks is unreliable
    // and often leaves the wrong text (bookmark title / page URL) on the clipboard.
    const src = `(()=>{let t='';try{t=localStorage.getItem('AUTH_TOKEN')||''}catch(e){}`
      + `t=(t||'').trim();if(t.length>1&&t[0]===t[t.length-1]&&(t[0]==='"'||t[0]==="'"))t=t.slice(1,-1);`
      + `if(!t.startsWith('eyJ')){const re=/eyJ[\\w-]+\\.[\\w-]+\\.[\\w-]+/;try{for(const s of [localStorage,sessionStorage]){for(let i=0;i<s.length&&!t.startsWith('eyJ');i++){const k=s.key(i)||'';if(/refresh/i.test(k))continue;const m=(s.getItem(k)||'').match(re);if(m)t=m[0]}}}catch(e){}}`
      + `if(!t.startsWith('eyJ')){alert('Netra: no Scheduler AUTH_TOKEN here. Sign in on scheduler.ops.example.org first, then click Netra token again.');return}`
      + `try{navigator.clipboard.writeText(t)}catch(e){}`
      + `prompt('TOKEN — select all (Cmd/Ctrl+A), copy (Cmd/Ctrl+C), then paste in Netra:',t)})()`;
    return 'javascript:' + encodeURIComponent(src);
  }
  function bindBookmarkDrag() {
    const a = document.getElementById('netra-tok-bm');
    if (!a) return;
    // Set before drag: if href stays "#", the bookmark stores junk and copy is not a token.
    a.setAttribute('href', bookmarkletHref());
    a.onclick = (ev) => { ev.preventDefault(); };
  }
  // Admins and token refreshers (ME.token) see Live · till … + Token (opens paste panel). Other auditors see plain Live only.
  function liveTokenBadge() {
    if (SRC.reason === 'file') return `<span class="badge demo">Demo data</span>`;
    if (!LIVE) {
      const connect = ME.token ? `<button class="ghost sm" data-act="connect">Connect</button>` : '';
      return `<span class="badge demo">Demo data</span>${connect}`;
    }
    const ok = !!SRC.connected;
    const hrs = Number(SRC.hours_left || 0);
    const tip = ok
      ? `Shared Scheduler token${ME.token && SRC.set_by ? ' · last set by ' + SRC.set_by : ''} · valid till ${SRC.until || ''}`
      : 'Shared Scheduler token missing or expired';
    if (!ME.token) return `<span class="badge live" title="${h(tip)}"><i></i>Live</span>`;
    const warn = !ok || hrs <= 2;
    const label = !ok ? 'Token expired' : (hrs <= 2 ? `Live · ${hrs}h left` : `Live · till ${SRC.until || '?'}`);
    return `<span class="badge ${warn ? 'tok-warn' : 'live'}" title="${h(tip)}"><i></i>${h(label)}</span>`
      + `<button class="ghost sm" data-act="connect" title="Paste a new shared Scheduler token">${ok ? 'Token' : 'Connect'}</button>`;
  }
  function connectBox() {
    const setup = !localStorage.getItem(BOOKMARK_SEEN);
    return `<div class="connect"><div class="connect-in">
      <h3>Shared Scheduler token</h3>
      <p>One token for every reviewer. The bookmark must show a box with text starting <code>eyJ</code> — copy that, then paste here.</p>
      <ol>
        <li>${setup
          ? `<b>One-time:</b> drag <a id="netra-tok-bm" class="tokbm" draggable="true" href="#">Netra token</a> to your bookmarks bar (⌘⇧B / Ctrl+Shift+B). Delete any old Netra token bookmark first.`
          : `Drag <a id="netra-tok-bm" class="tokbm" draggable="true" href="#">Netra token</a> to the bookmarks bar again (replace the old one).`}</li>
        <li><button class="ghost sm" data-act="schedLogin">Open Scheduler</button> and sign in.</li>
        <li>Click the <b>Netra token</b> bookmark → a box opens with the token → Cmd/Ctrl+A, Cmd/Ctrl+C.</li>
        <li>Paste below and save. The pasted text must start with <code>eyJ</code>.</li>
      </ol>
      <div class="addrow">
        <input type="password" id="tok" placeholder="Paste token here (eyJ…)" autocomplete="off">
        <button class="primary" data-act="saveToken">Save for everyone</button>
        <button data-act="connect">Cancel</button>
      </div>
      ${S.tokErr ? `<div class="errors">${h(S.tokErr)}</div>` : ''}
      <p class="muted">Saved once for the whole team. Only sent to Scheduler for attendance and photos.</p></div></div>`;
  }
  function applySharedToken(tok) {
    S.tokErr = '';
    fetch(api('/api/token'), {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ token: tok, set_by: ME.email || ME.name || 'unknown' }),
    }).then((r) => r.json()).then((j) => {
      if (j.ok) {
        try { localStorage.setItem(BOOKMARK_SEEN, '1'); } catch (e) { /* private mode */ }
        location.reload();
      } else { S.tokErr = j.error || 'Could not save token.'; render(); }
    }).catch(() => { S.tokErr = 'Could not reach the server to save the shared token.'; render(); });
  }
  // Admins see when another admin refreshed the shared token (auditors have no chip).
  if (ME.token && SRC.reason !== 'file') setInterval(() => {
    fetch(api('/api/status')).then((r) => r.json()).then((st) => {
      if (!st || typeof st.connected !== 'boolean') return;
      const changed = st.connected !== !!SRC.connected || st.until !== (SRC.until || '') || st.set_by !== (SRC.set_by || '');
      if (!changed) return;
      Object.assign(SRC, st);
      if (S.connectOpen || ME.token) render();
    }).catch(() => {});
  }, 60000);
  // While Netra AI runs on the server, poll its progress; reload when done so the queue rebuilds.
  function pollAi() {
    const tick = () => fetch(api('/api/ai/status?date=' + TODAY)).then((r) => r.json()).then((st) => {
      S.aiRun = { ...(S.aiRun || {}), ...st };
      if (st.running) { if (S.tab === 'calibrate') render(); setTimeout(tick, 3000); } else location.reload();
    }).catch(() => setTimeout(tick, 5000));
    setTimeout(tick, 2000);
  }
  if (LIVE && D.live.ai?.running) pollAi();
  if (LIVE && ME.admin) {
    const w = Math.min(31, CFG.calibration.windowDays);
    fetch(api(`/api/calibration?from=${addDays(TODAY, -(w - 1))}&to=${TODAY}`)).then((r) => r.json())
      .then((j) => { if (j.ok) { GATE_HIST = histFrom(j); GATE = gateStatus(); render(); } }).catch(() => {});
  }

  // Count numbers up from 0 when a page opens (KPIs, AI split). Keeps the final text exactly as rendered.
  function countUp() {
    if (window.matchMedia?.('(prefers-reduced-motion: reduce)').matches) return;
    document.querySelectorAll('.kpi-v, .ai-split b').forEach((el) => {
      const txt = el.textContent.trim();
      const m = txt.match(/^([\d,]+(?:\.\d+)?)(%?)(\/[\d,]+)?$/);
      if (!m) return;
      const end = parseFloat(m[1].replace(/,/g, '')), dp = (m[1].split('.')[1] || '').length;
      const t0 = performance.now(), dur = 700;
      const step = (t) => {
        const k = Math.min(1, (t - t0) / dur), e = 1 - Math.pow(1 - k, 3);
        el.textContent = k < 1 ? (end * e).toLocaleString('en-IN', { minimumFractionDigits: dp, maximumFractionDigits: dp }) + m[2] + (m[3] || '') : txt;
        if (k < 1 && el.isConnected) requestAnimationFrame(step);
      };
      requestAnimationFrame(step);
      setTimeout(() => { if (el.isConnected) el.textContent = txt; }, dur + 150); // never leave a half-counted number
    });
  }
  const toast = (m) => { S.toast = m; render(); setTimeout(() => { S.toast = ''; render(); }, 2200); };
  const saveCfg = () => {
    if (!ME.admin) return;
    GATE = gateStatus();
    if (!SERVER_CFG) { store.config = CFG; save(); return; }
    fetch(api('/api/settings'), { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(CFG) })
      .then((r) => r.json()).then((j) => { if (!j.ok) toast(j.error || 'Settings not saved.'); }, () => toast('Settings not saved: server not reachable.'));
  };

  // ---------- events ----------
  const app = document.getElementById('app');
  const AUDITOR_ACTS = new Set(['verdict', 'reason', 'restPass', 'bulk', 'lock', 'setGender', 'cantReason', 'gender']);
  const ADMIN_ACTS = new Set(['release', 'calLoad', 'exportDisagree', 'exportLabels', 'addReason', 'delReason', 'addCant', 'delCant', 'shiftTime', 'cal', 'recip', 'addEx', 'endEx', 'delEx', 'delExYes', 'editEx']);
  const TOKEN_ACTS = new Set(['connect', 'saveToken', 'schedLogin']); // shared Scheduler token: admins + tokenRefreshers
  const SUPER_ACTS = new Set(['ntRun', 'saveAiKey', 'runAi', 'rule', 'rulesPreview', 'rulesSave', 'rulesUndo', 'rulesDefault']); // paid AI runs + AI rules
  app.addEventListener('click', (ev) => {
    const t = ev.target.closest('[data-act]');
    if (!t || t.tagName === 'SELECT' || t.tagName === 'INPUT' && t.type !== 'checkbox' || t.tagName === 'TEXTAREA') return;
    const { act, id } = t.dataset;
    if (AUDITOR_ACTS.has(act) && !S.me) return toast(`View only. ${AUDITORS.join(' or ')} mark selfies.`);
    if (ADMIN_ACTS.has(act) && !ME.admin) return toast('Only admins can change this.');
    if (TOKEN_ACTS.has(act) && !ME.token) return toast('Ask an admin to refresh the Scheduler token.');
    if (SUPER_ACTS.has(act) && !ME.superAdmin) return toast('Only super admins can do this.');
    const dr = id ? (S.drafts[id] = S.drafts[id] || { verdicts: {}, comment: '' }) : null;
    switch (act) {
      case 'tab': S.tab = t.dataset.v; history.replaceState(null, '', '#' + S.tab); break;
      case 'select': S.selected = id; S.justLocked = null; break;
      case 'zoom': if (!t.dataset.src) return; S.zoom = t.dataset.src; break;
      case 'unzoom': S.zoom = null; break;
      case 'saveAiKey': {
        fetch(api('/api/ai/key'), { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ key: document.getElementById('aikey').value }) })
          .then((r) => r.json()).then((j) => { if (j.ok) { S.aiErr = ''; S.aiRun = { ...(S.aiRun || D.live.ai), has_key: true }; render(); } else { S.aiErr = j.error; render(); } });
        return;
      }
      case 'fold': if (ev.target.closest('summary')) S[t.dataset.k] = !t.open; return; // remember open folds across re-renders
      case 'rulesUndo': S.rd = null; S.rprev = null; break;
      case 'rulesDefault': { const R = (S.aiRun || D.live.ai).rules; S.rd = clone(R.defaults); S.rprev = null; break; }
      case 'rulesPreview':
        fetch(api('/api/ai/rules/preview'), { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ date: TODAY, rules: normRules(S.rd) }) })
          .then((r) => r.json()).then((j) => { S.rprev = j.ok ? j : { error: j.error || 'Preview failed.' }; render(); }, () => { S.rprev = { error: 'Server not reachable.' }; render(); });
        return;
      case 'rulesSave':
        fetch(api('/api/ai/rules'), { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ rules: normRules(S.rd), note: S.rnote || '' }) })
          .then((r) => r.json()).then((j) => { if (j.ok) location.reload(); else { S.rprev = { error: j.error || 'Not saved.' }; render(); } },
            () => { S.rprev = { error: 'Not saved: server not reachable.' }; render(); });
        return;
      case 'runAi': {
        fetch(api('/api/ai/run'), { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ date: TODAY }) })
          .then((r) => r.json()).then((j) => {
            if (!j.ok) { S.aiRun = { ...(S.aiRun || D.live.ai), error: j.error === 'token_expired' ? 'Scheduler token expired — reconnect' : j.error }; return render(); }
            S.aiRun = { ...(S.aiRun || D.live.ai), running: true, done: 0, total: j.total }; render(); pollAi();
          });
        return;
      }
      case 'connect': S.connectOpen = !S.connectOpen; S.tokErr = ''; break;
      case 'schedLogin': {
        window.open(SCHED_LOGIN, '_blank');
        return;
      }
      case 'saveToken': {
        const v = document.getElementById('tok').value;
        applySharedToken(v);
        return;
      }
      case 'next': S.justLocked = null; S.selected = null; break;
      case 'release':
        post('/api/claim/release', { id }).then((r) => { if (!r.ok) return toast(r.error || 'Not released.'); if (r.claim) CLAIMS[id] = r.claim; else delete CLAIMS[id]; toast('Released. The next auditor to open it takes it.'); });
        return;
      case 'calLoad': S.cal = null; break;
      case 'ntLoad': if (S.nt) { S.nt.data = null; S.nt.err = ''; } break;
      case 'ntRun':
        post('/api/ai/nails-trial', { from: S.nt.from, to: S.nt.to, limit: Number(S.nt.limit) || 1 }).then((j) => {
          if (!j.ok) return toast(j.error || 'Could not start.');
          S.nt.data = null; S.nt.err = ''; render();
        });
        return;
      case 'pgal': {
        const f = S.f.dashboard;
        S.gal = { pid: t.dataset.p, day: t.dataset.d || S.gal?.day || (f.to > TODAY ? TODAY : f.to), show: t.dataset.v || 'all' };
        setTimeout(() => { const g = document.getElementById('gal'); if (g) window.scrollTo({ top: g.getBoundingClientRect().top + window.scrollY - 90, behavior: 'smooth' }); }, 50);
        break;
      }
      case 'galShow': S.gal.show = t.dataset.v; break;
      case 'galClose': S.gal = null; break;
      case 'exportDisagree': return exportDisagree();
      case 'exportLabels': return exportLabels();
      case 'shift': {
        const f = S.f[t.dataset.k]; const v = t.dataset.v;
        f.shifts = v === 'ALL' ? [] : f.shifts.includes(v) ? f.shifts.filter((s) => s !== v) : [...f.shifts, v];
        break;
      }
      case 'verdict': {
        const p = t.dataset.p, v = t.dataset.v;
        S.just = id + p;
        dr.verdicts[p] = dr.verdicts[p]?.v === v ? dr.verdicts[p] : { v, reasons: [], cantReason: v === 'cant' && D.audits.find((a) => a.id === id).upload.status === 'one' && paramById(p).closeUp ? 'One of the images not uploaded' : '' };
        break;
      }
      case 'reason': {
        const x = dr.verdicts[t.dataset.p];
        x.reasons = t.checked ? [...new Set([...(x.reasons || []), t.value])] : (x.reasons || []).filter((r) => r !== t.value);
        break;
      }
      case 'restPass': {
        const a = D.audits.find((q) => q.id === id);
        for (const p of paramsFor(genderOf(EM[a.specialistId]))) {
          if (activeException(a.specialistId, p.id, a.date) || dr.verdicts[p.id]?.v) continue;
          dr.verdicts[p.id] = { v: 'pass', reasons: [], cantReason: '' };
        }
        break;
      }
      case 'setGender': store.genderOverride[t.dataset.e] = t.dataset.v; save(); GATE = gateStatus(); break;
      case 'bulk': {
        const a = D.audits.find((q) => q.id === id);
        for (const p of paramsFor(genderOf(EM[a.specialistId]))) {
          if (activeException(a.specialistId, p.id, a.date)) continue;
          dr.verdicts[p.id] = { v: t.dataset.v, reasons: [], cantReason: t.dataset.v === 'cant' ? S.bulkCant : '' };
        }
        break;
      }
      case 'lock': {
        const a = D.audits.find((q) => q.id === id);
        const errs = validate(a);
        S.errors[id] = errs;
        if (errs.length) break;
        const params = paramsFor(genderOf(EM[a.specialistId]));
        const verdicts = {};
        for (const p of params) if (dr.verdicts[p.id]) verdicts[p.id] = dr.verdicts[p.id];
        const now = new Date();
        const e = EM[a.specialistId];
        const rev = { by: S.me, at: `${fmtISO(now)}T${now.toTimeString().slice(0, 5)}`, verdicts, comment: dr.comment || '', locked: true,
          who: { name: e.name, empId: e.empId, city: a.city, category: a.category } };
        if (a.queue === 'sample' && a.review?.locked && a.review.by !== S.me) a.review.second = rev; // the second, blind review
        else a.review = rev;
        store.reviews[a.id] = a.review; save(); GATE = gateStatus();
        if (LIVE) postReview(a, rev).then((r) => { if (!r.ok) toast(r.error === 'offline' ? 'Saved on this laptop only. It will upload when you reload.' : `Not saved on the server: ${r.error}`); });
        delete S.drafts[id];
        S.justLocked = id; S.celebrate = id;
        S.session.durs.push(Math.min(600, Math.round((Date.now() - (S._openT || Date.now())) / 1000)));
        const n = S.session.durs.length;
        return toast([10, 25, 50, 100, 200, 300].includes(n) ? `${n} selfies locked this session.` : `Locked. Result: ${resultLabel[resultFor(a).result]}. Enter for next.`);
      }
      case 'exportComments': {
        const f = S.f.dashboard;
        download('netra-comments.csv', [['Review ID', 'Date', 'FieldSpecialist', 'Emp ID', 'City', 'By', 'Time', 'Comment'],
          ...D.audits.filter((a) => inFilter(a, f) && a.review?.comment).map((a) => [a.id, a.date, EM[a.specialistId].name, EM[a.specialistId].empId, a.city, a.review.by, a.review.at, a.review.comment])]);
        return;
      }
      case 'exportMissed':
        download('netra-not-uploaded.csv', [['Date', 'FieldSpecialist', 'Emp ID', 'City', 'Category', 'Shift', 'Cut-off', 'Status'],
          ...missedRows(S.f.uploads).map(({ a, e }) => [a.date, e.name, e.empId, a.city, catLabel(a.category), shiftText(a), cutoff(a), statusText(a)])]);
        return;
      case 'copyEmail':
        navigator.clipboard?.writeText(emailText(missedRows(S.f.uploads), S.f.uploads)).then(() => toast('Email copied.'), () => toast('Copy blocked by browser.'));
        return;
      case 'exportOffenders':
        download('netra-repeat-offenders.csv', [['FieldSpecialist', 'Emp ID', 'City', 'Category', 'Failing days', 'Not uploaded / late', 'Failed parameters'],
          ...(S._offenders || []).map((o) => [o.e.name, o.e.empId, o.e.city, catLabel(o.e.category), o.failDays, o.missed, Object.entries(o.params).map(([k, v]) => `${k} (${v})`).join('; ')])]);
        return;
      case 'exportResults':
        download('netra-results.csv', [['Date', 'FieldSpecialist', 'Emp ID', 'City', 'Category', 'Shift', 'Result', 'Details', 'Decided by'],
          ...(S._results || []).map((r) => [r.date, r.name, r.empId, r.city, catLabel(r.category), r.shift, resultLabel[r.result], r.details, r.source])]);
        return;
      case 'editEx': {
        const ex = store.exceptions.find((q) => q.id === id);
        const days = Math.round((new Date(ex.to + 'T00:00:00') - new Date(ex.from + 'T00:00:00')) / 864e5) + 1;
        S.exForm = { editId: ex.id, specialistId: ex.specialistId || '', paramId: ex.paramId, type: ex.type, note: ex.note || '', from: ex.from, days, approvedBy: ex.approvedBy || '' };
        S.exError = ''; S.exDel = null; window.scrollTo({ top: 0, behavior: 'smooth' });
        break;
      }
      case 'exCancel': S.exForm = { specialistId: '', paramId: '', type: 'Religious', note: '', from: TODAY, days: 30, approvedBy: '' }; S.exError = ''; break;
      case 'delEx': S.exDel = id; break;
      case 'delExNo': S.exDel = null; break;
      case 'addEx': {
        const x = S.exForm; const e = EM[x.specialistId];
        if (x.editId) {
          if (!x.paramId || !x.approvedBy.trim() || !(Number(x.days) >= 1)) { S.exError = 'Fill parameter, duration and approved by.'; break; }
          const old = store.exceptions.find((q) => q.id === x.editId);
          const upd = { ...old, paramId: x.paramId, type: x.type, note: x.note, from: x.from, to: addDays(x.from, Number(x.days) - 1), approvedBy: x.approvedBy.trim() };
          const done = (saved) => {
            store.exceptions = store.exceptions.map((q) => (q.id === x.editId ? { ...q, ...saved } : q)); save(); GATE = gateStatus();
            S.exForm = { specialistId: '', paramId: '', type: 'Religious', note: '', from: TODAY, days: 30, approvedBy: '' }; S.exError = ''; render(); toast('Exception updated.');
          };
          if (!LIVE) return done(upd);
          post('/api/exceptions', { action: 'edit', id: x.editId, exception: upd }).then((r) => (r.ok ? done(r.exception) : (S.exError = r.error || 'Not saved.', render())));
          return;
        }
        if (!e || !x.paramId || !x.approvedBy.trim() || !(Number(x.days) >= 1)) { S.exError = 'Fill FieldSpecialist, parameter, duration and approved by.'; break; }
        S.exError = '';
        const ex = { id: 'ex' + Date.now(), specialistId: e.id, name: e.name, empId: e.empId, city: e.city, paramId: x.paramId, type: x.type, note: x.note, from: x.from, to: addDays(x.from, Number(x.days) - 1), approvedBy: x.approvedBy.trim() };
        const done = (saved) => {
          store.exceptions.push(saved); save(); GATE = gateStatus();
          S.exForm = { specialistId: '', paramId: '', type: 'Religious', note: '', from: TODAY, days: 30, approvedBy: '' };
          render(); toast(LIVE ? 'Exception saved. Auditors see it now; Netra stops failing it from the next page load.' : 'Exception saved.');
        };
        if (!LIVE) return done(ex);
        post('/api/exceptions', { action: 'add', exception: ex }).then((r) => (r.ok ? done({ ...r.exception, specialistId: e.id }) : (S.exError = r.error || 'Not saved.', render())));
        return;
      }
      case 'endEx': case 'delExYes': {
        const apply = (saved) => {
          S.exDel = null;
          if (act === 'delExYes' && S.exForm.editId === id) S.exForm = { specialistId: '', paramId: '', type: 'Religious', note: '', from: TODAY, days: 30, approvedBy: '' };
          store.exceptions = act === 'delExYes' ? store.exceptions.filter((q) => q.id !== id)
            : store.exceptions.map((q) => (q.id === id ? { ...q, ...saved } : q));
          save(); GATE = gateStatus(); render();
        };
        if (!LIVE) {
          const ex = store.exceptions.find((q) => q.id === id);
          return apply({ to: addDays(TODAY, -1) < ex.from ? ex.from : addDays(TODAY, -1) });
        }
        post('/api/exceptions', { action: act === 'delExYes' ? 'remove' : 'end', id }).then((r) => (r.ok ? apply(r.exception || {}) : toast(r.error || 'Not saved.')));
        return;
      }
      case 'addReason': {
        const label = document.getElementById('nr-' + t.dataset.p).value.trim();
        if (label) { paramById(t.dataset.p).failReasons.push({ label }); saveCfg(); }
        break;
      }
      case 'delReason': { const p = paramById(t.dataset.p); if (p.failReasons.length > 1) { p.failReasons.splice(Number(t.dataset.i), 1); saveCfg(); } break; }
      case 'addCant': { const v = document.getElementById('nc').value.trim(); if (v) { CFG.cantTellReasons.splice(CFG.cantTellReasons.length - 1, 0, v); saveCfg(); } break; }
      case 'delCant': CFG.cantTellReasons.splice(Number(t.dataset.i), 1); saveCfg(); break;
      case 'reset': try { localStorage.removeItem(KEY); } catch (e) { /* ignore */ } location.reload(); return;
      default: return;
    }
    render();
  });

  app.addEventListener('change', (ev) => {
    const t = ev.target; const { act, id } = t.dataset;
    if (!act) return;
    if ((AUDITOR_ACTS.has(act) && !S.me) || (ADMIN_ACTS.has(act) && !ME.admin) || (TOKEN_ACTS.has(act) && !ME.token) || (SUPER_ACTS.has(act) && !ME.superAdmin)) return render();
    switch (act) {
      case 'filter': {
        const f = S.f[t.dataset.k]; f[t.dataset.f] = t.value;
        if (f.from > f.to) { if (t.dataset.f === 'from') f.to = f.from; else f.from = f.to; }
        if (t.dataset.f === 'period') f.bucket = '';
        break;
      }
      case 'galDay': S.gal.day = t.value; break;
      case 'ntf': S.nt[t.dataset.f] = t.value; if (t.dataset.f !== 'limit') { S.nt.data = null; S.nt.err = ''; } break;
      case 'day': { const q = new URLSearchParams(location.search); q.set('day', t.value); location.search = q.toString(); return; }
      case 'gender': store.genderOverride[t.dataset.e] = t.value; save(); GATE = gateStatus(); break;
      case 'cantReason': S.drafts[id].verdicts[t.dataset.p].cantReason = t.value; break;
      case 'bulkCant': S.bulkCant = t.value; return;
      case 'ex': S.exForm[t.dataset.f] = t.value; if (t.dataset.f === 'specialistId') S.exForm.paramId = ''; break;
      case 'shiftTime': CFG.shifts[t.dataset.s].deadline = t.value; saveCfg(); break;
      case 'cal': CFG.calibration[t.dataset.f] = Number(t.value); saveCfg(); break;
      case 'rule': {
        const f = t.dataset.f;
        if (f === 'note') { S.rnote = t.value; return; }
        if (f === 'check') S.rd.checks[t.dataset.c] = t.value;
        else if (f.startsWith('model:')) (S.rd.models = S.rd.models || {})[f.slice(6)] = t.value;
        else if (f === 'quality_gate') S.rd.quality_gate = t.value === 'on';
        else if (f === 'min_sharp' || f === 'min_bright') S.rd[f] = Math.max(0, Number(t.value) || 0);
        else S.rd[f] = f === 'threshold' ? Math.min(0.99, Math.max(0.5, Number(t.value) || 0.9)) : t.value;
        S.rprev = null; break;
      }
      case 'recip': if (t.dataset.c) CFG.reportRecipients.cityHeads[t.dataset.c] = t.value; else CFG.reportRecipients.director = t.value; saveCfg(); break;
      default: return;
    }
    render();
  });

  // Keyboard: P/F/N mark the next unmarked row, Enter locks, J/K move through the queue, Esc closes zoom.
  document.addEventListener('keydown', (ev) => {
    if (ev.key === 'Escape' && (S.zoom || S.connectOpen)) { S.zoom = null; S.connectOpen = false; return render(); }
    if (ev.key === 'Escape' && document.activeElement?.dataset.act === 'search') return document.activeElement.blur();
    // "/" jumps to search from anywhere (except while typing in a field).
    if (ev.key === '/' && !/INPUT|SELECT|TEXTAREA/.test(document.activeElement?.tagName)) {
      const box = document.querySelector('[data-act=search]'); if (box) { ev.preventDefault(); box.focus(); box.select(); } return;
    }
    if (S.tab !== 'calibrate' || ev.metaKey || ev.ctrlKey || ev.altKey || /INPUT|SELECT|TEXTAREA/.test(document.activeElement?.tagName)) return;
    const k = (ev.key || "").toLowerCase();
    const click = (sel) => { const el = document.querySelector(sel); if (el) { ev.preventDefault(); el.click(); } };
    if (k === 'p' || k === 'f' || k === 'n') click(`.prow.next .key.${{ p: 'pass', f: 'fail', n: 'cant' }[k]}`);
    else if (k === 'enter') click('.lock[data-act=lock], .lock[data-act=next]');
    else if (k === 'j' || k === 'k') {
      const items = [...document.querySelectorAll('.qrow')];
      const i = items.findIndex((x) => x.classList.contains('sel'));
      const n = items[Math.max(0, Math.min(items.length - 1, i + (k === 'j' ? 1 : -1)))];
      if (n) { ev.preventDefault(); n.click(); n.scrollIntoView({ block: 'nearest' }); }
    }
  });

  // Magnifier: a round lens follows the cursor over a selfie and shows that spot at 2.5x.
  const dropLoupe = (keep) => document.querySelectorAll('.loupe').forEach((l) => { if (l.parentNode !== keep) l.remove(); });
  app.addEventListener('mousemove', (ev) => {
    const box = ev.target.closest('.selfie.loaded'), img = box?.querySelector('img');
    if (!img || !img.naturalWidth || ev.target.closest('.zoom, .sbadges')) return dropLoupe(null);
    dropLoupe(box);
    let L = box.querySelector('.loupe');
    if (!L) { L = document.createElement('div'); L.className = 'loupe'; L.style.backgroundImage = `url("${img.src}")`; box.appendChild(L); }
    const r = box.getBoundingClientRect(), Z = 2.5, R = 90;
    const s = Math.min(r.width / img.naturalWidth, r.height / img.naturalHeight);  // object-fit: contain
    const w = img.naturalWidth * s, hh = img.naturalHeight * s, ox = (r.width - w) / 2, oy = (r.height - hh) / 2;
    const x = ev.clientX - r.left, y = ev.clientY - r.top;
    L.style.left = x + 'px'; L.style.top = y + 'px';
    L.style.backgroundSize = `${w * Z}px ${hh * Z}px`;
    L.style.backgroundPosition = `${R - (x - ox) * Z}px ${R - (y - oy) * Z}px`;
  });
  app.addEventListener('mouseleave', () => dropLoupe(null));

  // Typing fields: keep focus, no re-render.
  app.addEventListener('input', (ev) => {
    const t = ev.target; const { act, id } = t.dataset;
    if (act === 'comment') (S.drafts[id] = S.drafts[id] || { verdicts: {}, comment: '' }).comment = t.value;
    else if (act === 'cantOther') S.drafts[id].verdicts[t.dataset.p].other = t.value;
    else if (act === 'exText') S.exForm[t.dataset.f] = t.value;
    else if (act === 'exFind') {
      S.exForm.find = t.value;
      clearTimeout(S._searchT);
      S._searchT = setTimeout(() => {
        const pos = t.selectionStart;
        render();
        const box = document.querySelector('[data-act=exFind]');
        if (box) { box.focus(); box.setSelectionRange(pos, pos); }
      }, 250);
    }
    else if (act === 'search') {
      // Re-render after a short pause, then put the cursor back so typing is not interrupted.
      S.f[t.dataset.k].q = t.value;
      clearTimeout(S._searchT);
      S._searchT = setTimeout(() => {
        const pos = t.selectionStart;
        render();
        const box = document.querySelector(`[data-act=search][data-k="${t.dataset.k}"]`);
        if (box) { box.focus(); box.setSelectionRange(pos, pos); }
      }, 250);
    }
  });

  render();
});

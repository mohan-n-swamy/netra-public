// Live data from Scheduler (via server.py). Falls back to the demo data in mock.js when the page is
// opened as a file, or when Scheduler is not connected. app.js waits on window.NETRA_READY.
(function () {
  const C = window.NETRA_CONFIG;
  const demo = window.NETRA_DATA;
  const pad = (n) => String(n).padStart(2, '0');
  const iso = (d) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
  const day = new URLSearchParams(location.search).get('day') || iso(new Date());

  // Scheduler's attendance feed has no gender or category. Defaults below; the auditor corrects gender.
  // The shift is Scheduler's own label (attendance[].shift_label); a day with none shows as "Unknown".
  // Work type comes from the FieldSpecialist's TrainingAcademy department (server: netra_reference.specialist_classification).
  // No department, or one we do not map, shows as "Not known" — never a guessed At-home.
  const DEFAULT = { gender: 'U' };
  const categoryOf = (dept) => (!dept ? 'UNK' : /occ/i.test(dept) ? 'ServiceHub' : /clinic/i.test(dept) ? 'ECLINIC' : /home/i.test(dept) ? 'HOME' : 'UNK');

  // Netra (Mohan's rubric v1.2) answers 23 checks with two models; ai_audit.py stores both. Each of our
  // rows is the combined answer of the checks below. face_surface_dirt and face_food_residue are not
  // used (ORG decision, 30 Oct). Beard / moustache also takes the separate ORG beard check.
  const ROWS = {
    uniform: ['uf_not_ohl', 'dress_stained', 'dress_torn', 'dress_frayed'],
    ironed: ['dress_crumpled'],
    pants: ['uf_not_ohl'],
    bbe: ['jw_wrist'],
    nails: ['nail_long', 'nail_dirty', 'nail_polish', 'nail_henna'],
    shoes: ['shoe_casual', 'shoe_sandal', 'shoe_colour', 'polish_dirty', 'polish_scuffed', 'polish_torn'],
    socks: ['sock_torn'],
    jewellery: ['jw_ring', 'jw_unprof'],
    hair_m: ['head_hair_matted'],
    hair_f: ['hair_loose', 'head_hair_matted'],
    facial_hair: ['face_hair_matted'],
  };
  // Mohan's fixed staff messages (appearance_questions.json fixed_messages), plus the beard check.
  const MSG = {
    dress_stained: 'Visible stain or dirt on the uniform.', dress_torn: 'Visible tear in the uniform.',
    dress_frayed: 'Visible fraying on the uniform.', dress_crumpled: 'Uniform visibly crumpled.',
    sock_torn: 'A hole or tear is visible in a sock.', nail_long: 'Nails extend beyond the fingertips.',
    nail_dirty: 'Visible dirt under or on the nails.', nail_polish: 'Nail polish is visible.', nail_henna: 'Henna is visible on the fingers.',
    hair_loose: 'Hair is loose below the collar.', uf_not_ohl: 'The clothing shown is not an accepted NSO uniform.',
    jw_wrist: 'A prohibited wrist item is visible.', jw_ring: 'A finger ring is visible.',
    jw_unprof: 'Jewellery outside the permitted SOP styles is visible.', shoe_casual: 'Casual or sports shoes are visible.',
    shoe_sandal: 'Open footwear is visible.', shoe_colour: 'The shoe colour does not meet the footwear SOP.',
    polish_dirty: 'Visible dirt or dust on the shoes.', polish_scuffed: 'Visible scuffing on the shoes.',
    polish_torn: 'Visible damage to the shoes.', face_hair_matted: 'Facial hair appears tangled or matted. Please review the photo.',
    head_hair_matted: 'Head hair appears tangled or matted. Please review the photo.', beard_unkempt: 'Beard or moustache looks unkempt.',
  };
  const QUEUE = { sidelane_penalty: 'fail', indeterminate: 'cant', control_pass: 'sample', exception_review: 'exempt' };
  const assessed = (ai) => Object.values(ai.models || {}).filter((m) => m.api_called && m.status !== 'error');
  function aiFor(ai, gender) {
    const out = {}, models = assessed(ai);
    if (!models.length) return out;
    const beard = ai.beard && !ai.beard.error ? ai.beard.raw_verdict : null;
    for (const p of C.parameters) {
      if (p.paused) continue; // a paused parameter gets no Netra call, so it is not shown or counted in calibration
      if (gender !== 'U' && p.gender !== 'all' && p.gender !== gender) continue;
      const fail = new Set(); let unsure = false;
      for (const m of models) for (const n of ROWS[p.id] || []) {
        const a = m.answers[n]; if (!a) continue;
        if (a.verdict === 'FAIL' && !a.review_only) fail.add(n);
        else if (a.raw_verdict !== 'PASS' || a.verdict !== 'PASS') unsure = true; // low confidence, unclear, or review-only
      }
      if (p.id === 'facial_hair') { if (beard === 'FAIL') fail.add('beard_unkempt'); else if (beard && beard !== 'PASS') unsure = true; }
      out[p.id] = fail.size ? { v: 'fail', reason: [...fail].map((n) => MSG[n]).join(' ') }
        : unsure ? { v: 'cant', reason: 'Netra is not sure here (unclear photo or low confidence).' } : { v: 'pass', reason: '' };
    }
    return out;
  }
  const remarkFor = (ai) => [...new Set(assessed(ai).flatMap((m) => Object.entries(m.answers)
    .filter(([n, a]) => a.verdict === 'FAIL' && MSG[n]).map(([n]) => MSG[n])))].join(' ');
  // Cut-off for a shift: the work type's own timing if it has one (ServiceHub), else the shift's. Saved Settings win.
  const deadlineFor = (shift, category) => {
    const S = window.NETRA_SETTINGS && window.NETRA_SETTINGS.shifts ? window.NETRA_SETTINGS : C;
    const byCat = S.shiftsByCategory || C.shiftsByCategory || {};
    return byCat[category]?.[shift]?.deadline || S.shifts[shift]?.deadline || null;
  };
  window.NETRA_DEADLINE = deadlineFor;
  function toData(res) {
    const specialist = [], audits = [];
    for (const p of res.people) {
      const id = 's' + p.schedId;
      const g = null; // Mohan's rubric never judges gender; the auditor sets it
      const category = categoryOf(p.dept);
      specialist.push({ id, empId: p.empId || p.schedId, name: p.name || `Scheduler #${p.schedId}`, city: p.city, ...DEFAULT, category, dept: p.dept || '', gender: g || 'U', genderSrc: g ? 'Netra AI' : '' });
      const shifts = (p.shifts || []).length ? p.shifts : ['Unknown'];
      const shift = p.photos[0]?.shift || shifts[0]; // the shift of the photos Netra scores
      const at = p.photos[0]?.at || '';
      const dl = deadlineFor(shift, category);
      const late = at && dl && at > dl; // no known shift: no cut-off to judge
      const status = !p.photos.length ? 'none' : late ? 'late' : p.photos.length === 1 ? 'one' : 'ok';
      audits.push({
        id: `${res.date}-${id}`, date: res.date, specialistId: id, shift, shifts, city: p.city, category,
        upload: { status, photos: p.photos, more: p.more || [], reusedFrom: null },
        ai: p.ai ? aiFor(p.ai, g || 'U') : {},
        aiRemark: p.ai ? remarkFor(p.ai) : '',
        queue: null,
        review: null,
      });
      const a = audits[audits.length - 1];
      if (status === 'ok' || status === 'one') {
        // Scored: Mohan's routing (ai_audit.review_bucket) decides who a person checks. Not scored yet: all.
        a.queue = !p.ai ? 'live' : QUEUE[p.ai.bucket] || null;
      }
    }
    return { today: res.date, specialist, auditors: C.auditors, audits, exceptions: res.exceptions || [], live: { day: res.date, errors: res.errors, ai: res.aiStatus, reviews: res.reviews || {}, claims: res.claims || {} } };
  }

  window.NETRA_ROWS = ROWS;   // which rubric checks make up each review row (labelled-case export)
  window.NETRA_AIFOR = aiFor; // the dashboard rebuilds Netra's per-row answer for earlier days the same way

  window.NETRA_SOURCE = { mode: 'demo', day };
  // Demo (no server): a stand-in auditor who is also an admin, so every screen can be tried.
  window.NETRA_ME = { demo: true, email: null, name: C.auditors[0], auditor: C.auditors[0], admin: true, superAdmin: true, token: true, auditorNames: C.auditors, adminNames: [] };
  window.NETRA_SETTINGS = null;
  window.NETRA_READY = (async () => {
    if (location.protocol === 'file:') { window.NETRA_SOURCE.reason = 'file'; return; }
    try {
      const api = (path) => (window.NETRA_API_PREFIX || '') + path;
      const st = await (await fetch(api('/api/status'))).json();
      Object.assign(window.NETRA_SOURCE, st);
      // With a server: the signed-in person and the shared settings come from it.
      window.NETRA_ME = await (await fetch(api('/api/me'))).json();
      window.NETRA_SETTINGS = await (await fetch(api('/api/settings'))).json();
      if (!st.connected) { window.NETRA_SOURCE.reason = 'no_token'; return; }
      const r = await fetch(api('/api/day?date=' + encodeURIComponent(day)));
      const res = await r.json();
      if (!r.ok) { window.NETRA_SOURCE.reason = res.error === 'token_expired' ? 'no_token' : 'error'; window.NETRA_SOURCE.error = res.error; return; }
      window.NETRA_DATA = toData(res);
      window.NETRA_SOURCE.mode = 'live';
    } catch (e) {
      window.NETRA_SOURCE.reason = 'error'; window.NETRA_SOURCE.error = String(e);
    }
  })();
})();

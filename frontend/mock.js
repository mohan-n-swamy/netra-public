// DEMO DATA — placeholder people only. Replace with Netra API calls (see README "API contract").
// Shapes here are the shapes the UI expects from the backend.
(function () {
  const C = window.NETRA_CONFIG;
  let seed = 20261028;
  const r = () => { seed |= 0; seed = (seed + 0x6d2b79f5) | 0; let t = Math.imul(seed ^ (seed >>> 15), 1 | seed); t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t; return ((t ^ (t >>> 14)) >>> 0) / 4294967296; };
  const pick = (a) => a[Math.floor(r() * a.length)];
  const pad = (n) => String(n).padStart(2, '0');
  const iso = (d) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
  const hhmm = (m) => `${pad(Math.floor(m / 60) % 24)}:${pad(m % 60)}`;
  const toMin = (s) => { const [h, m] = s.split(':').map(Number); return h * 60 + m; };

  const cityMix = { Bengaluru: ['BLR', 30], Hyderabad: ['HYD', 12], Mumbai: ['MUM', 10], 'Delhi NCR': ['NCR', 12], Pune: ['PUN', 8] };
  const specialist = [];
  let n = 1;
  for (const [city, [code, count]] of Object.entries(cityMix)) {
    for (let i = 1; i <= count; i++, n++) {
      const x = r();
      const category = x < 0.7 ? 'HOME' : x < 0.85 ? 'ServiceHub' : 'ECLINIC';
      specialist.push({
        id: `em${n}`,
        empId: `EMP-${10000 + n}`,
        name: `FieldSpecialist ${code}-${pad(i)}`,
        gender: r() < 0.72 ? 'M' : 'F',     // from Scheduler profile
        city, category,
        shift: category === 'HOME' ? pick(['S1', 'S1', 'S1', 'S2', 'S3', 'P1', 'P2']) : pick(['S1', 'S2']),
        offender: r() < 0.1,                // demo only: makes repeat offenders visible
      });
    }
  }

  // Demo history only — placeholder reviewers, so no real auditor gets invented numbers.
  const auditors = ['Demo auditor 1', 'Demo auditor 2', 'Demo auditor 3'];
  const today = new Date(); today.setHours(0, 0, 0, 0);
  const DAYS = 42;
  const audits = [];

  const paramsFor = (g) => C.parameters.filter((p) => p.gender === 'all' || p.gender === g);

  for (let d = DAYS - 1; d >= 0; d--) {
    const day = new Date(today); day.setDate(day.getDate() - d);
    const date = iso(day);
    const agreeRate = 0.93 + 0.045 * ((DAYS - 1 - d) / (DAYS - 1)); // drift towards calibration
    for (const e of specialist) {
      if (r() < 0.12) continue; // weekly off / not rostered
      const deadline = toMin(C.shifts[e.shift].deadline);
      const x = r();
      const status = x < 0.05 ? 'none' : x < 0.1 ? 'late' : x < 0.13 ? 'one' : 'ok';
      const photos = [];
      if (status !== 'none') {
        const t = status === 'late' ? deadline + 5 + Math.floor(r() * 150) : deadline - 10 - Math.floor(r() * 150);
        photos.push({ kind: 'Full body', at: hhmm(t) });
        if (status !== 'one') photos.push({ kind: 'Close-up', at: hhmm(t + 1 + Math.floor(r() * 3)) });
      }
      const audit = {
        id: `${date}-${e.id}`, date, specialistId: e.id, shift: e.shift, city: e.city, category: e.category,
        upload: { status, photos, reusedFrom: status === 'ok' && r() < 0.02 ? iso(new Date(day.getTime() - 86400000 * (1 + Math.floor(r() * 5)))) : null },
        ai: {}, queue: null, review: null,
      };
      if (status === 'ok' || status === 'one') {
        const pFail = e.offender ? 0.08 : 0.006;
        for (const p of paramsFor(e.gender)) {
          if (status === 'one' && p.closeUp) { audit.ai[p.id] = { v: 'cant', reason: 'One of the images not uploaded' }; continue; }
          const y = r();
          audit.ai[p.id] = y < pFail ? { v: 'fail', reason: pick(p.failReasons).label } : y < pFail + 0.02 ? { v: 'cant', reason: pick(['Image blurry / unclear', 'Parameter out of frame (nails / shoes / socks not in photo)', 'Too dark / poor lighting']) } : { v: 'pass' };
        }
        const vs = Object.values(audit.ai).map((a) => a.v);
        audit.queue = vs.includes('cant') ? 'cant' : vs.includes('fail') ? 'fail' : r() < C.calibration.samplePct / 100 ? 'sample' : null;

        // Past days: the auditor has already done the queue.
        if (audit.queue && d > 0) {
          const verdicts = {};
          for (const [pid, a] of Object.entries(audit.ai)) {
            const p = C.parameters.find((q) => q.id === pid);
            if (a.v === 'cant') {
              if (status === 'one' && p.closeUp) verdicts[pid] = { v: 'cant', cantReason: 'One of the images not uploaded' };
              else verdicts[pid] = r() < 0.8 ? { v: 'pass' } : r() < 0.7 ? { v: 'fail', reasons: [pick(p.failReasons).label] } : { v: 'cant', cantReason: 'Image blurry / unclear' };
            } else if (r() < agreeRate) {
              verdicts[pid] = a.v === 'fail' ? { v: 'fail', reasons: [a.reason] } : { v: 'pass' };
            } else {
              verdicts[pid] = a.v === 'fail' ? { v: 'pass' } : { v: 'fail', reasons: [pick(p.failReasons).label] };
            }
          }
          audit.review = { by: pick(auditors), at: `${date}T${hhmm(deadline + 60 + Math.floor(r() * 240))}`, verdicts, comment: '', locked: true };
        }
      }
      audits.push(audit);
    }
  }

  const addDays = (k) => { const x = new Date(today); x.setDate(x.getDate() + k); return iso(x); };
  const blr = specialist.filter((e) => e.city === 'Bengaluru');
  const male = blr.find((e) => e.gender === 'M');
  const female = blr.find((e) => e.gender === 'F');
  const exceptions = [
    { id: 'ex1', specialistId: male.id, name: male.name, empId: male.empId, city: male.city, paramId: 'facial_hair', type: 'Religious', note: 'Vow — beard not trimmed for the period', from: addDays(-10), to: addDays(20), approvedBy: 'City Logistics Head – Bengaluru' },
    { id: 'ex2', specialistId: female.id, name: female.name, empId: female.empId, city: female.city, paramId: 'jewellery', type: 'Ritual', note: 'Family wedding — bangles', from: addDays(-25), to: addDays(-18), approvedBy: 'City Logistics Head – Bengaluru' },
  ];

  // As on the server (ai_audit.review_bucket): an FieldSpecialist with an active exception always goes to a person.
  for (const a of audits) {
    const has = exceptions.some((x) => x.specialistId === a.specialistId && x.from <= a.date && a.date <= x.to);
    if (has && !a.queue && a.upload.status !== 'none' && a.upload.status !== 'late') a.queue = 'exempt';
  }

  window.NETRA_DATA = { today: iso(today), specialist, auditors, audits, exceptions };
})();

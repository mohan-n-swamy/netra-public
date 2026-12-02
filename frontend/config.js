// Netra front-end configuration.
// Lists here are the defaults; the Settings tab edits them (saved in the browser for the prototype —
// in production this moves to a Netra settings table so lists change without a code change).
window.NETRA_CONFIG = {
  categories: [
    { id: 'ServiceHub', label: 'ServiceHub' },
    { id: 'ECLINIC', label: 'eClinic' },
    { id: 'HOME', label: 'At-home' },
    { id: 'UNK', label: 'Not known' },
  ],

  // People who do the manual (calibration) audit. Shown in "Reviewing as".
  auditors: ['QualityVP', 'ClinicalAuditor'],

  cities: ['Bengaluru', 'Hyderabad', 'Mumbai', 'Delhi NCR', 'Pune'],

  // Upload deadline per shift. S1: photo after 10:00 = not uploaded.
  // ORG shift timings (QualityLead, 25 Nov): S1 06:00–12:45, S2 15:30–19:00, S3 19:00–22:30,
  // P1 06:30–12:45, P2 13:00–15:30. S1 and P1 selfies are allowed until 10:00; every other shift on or before its start.
  shifts: {
    S1: { start: '06:00', deadline: '10:00' },
    S2: { start: '15:30', deadline: '15:30' },
    S3: { start: '19:00', deadline: '19:00' },
    P1: { start: '06:30', deadline: '10:00' },
    P2: { start: '13:00', deadline: '13:00' },
  },
  // ServiceHub has its own timings (QualityLead, 25 Nov): shift 1 selfie by 07:00 (changed from 06:45, 25 Nov); shift 2 (16:00–21:00) by 16:00.
  // The 06:30–16:00 ServiceHub shift is judged as S1 (07:00), her call on 25 Nov: Scheduler does not label it apart.
  shiftsByCategory: {
    ServiceHub: {
      S1: { deadline: '07:00' },
      S2: { start: '16:00', deadline: '16:00' },
    },
  },

  // Grooming parameters (SOP + Scheduler rubric).
  // gender: 'all' | 'M' | 'F'.  closeUp: judged from the close-up photo (nails / face / bun).
  parameters: [
    {
      id: 'uniform', label: 'Uniform', gender: 'all',
      rule: 'Clean, tidy NSO uniform. ID card, shoulder stripes and name badge visible.',
      failReasons: [
        { label: 'Uniform: Not Maintained (Missing Stripes / Overall Untidy Appearance)' },
        { label: 'ID card / name badge not visible' },
        { label: 'Visible stain on uniform' },
      ],
    },
    {
      id: 'ironed', label: 'Uniform ironed', gender: 'all',
      rule: 'Uniform properly ironed.',
      failReasons: [{ label: 'Uniform not ironed' }],
    },
    {
      id: 'pants', label: 'Navy blue pants', gender: 'all',
      rule: 'Only NSO navy blue uniform pants. No coloured pants.',
      failReasons: [{ label: 'Non-NSO / coloured pants' }],
    },
    {
      id: 'bbe', label: 'Bare below elbows', gender: 'all',
      rule: 'Bare Below the Elbows policy followed.',
      failReasons: [{ label: 'BBE not followed (sleeve / watch / band below elbow)' }],
    },
    {
      id: 'nails', label: 'Nails', gender: 'all', closeUp: true,
      rule: 'All 10 nails trimmed, clean and visible. No nail paint.',
      failReasons: [
        { label: 'Long nails' },
        { label: 'Nail polish' },
        { label: 'Dirty nails' },
      ],
    },
    {
      id: 'shoes', label: 'Shoes', gender: 'all',
      rule: 'Formal shoes, neat and polished. Men: black only. Women: no heels.',
      ruleByCategory: {
        HOME: 'Formal shoes, neat and polished, placed next to you in the selfie. Men: black only. Women: no heels.',
        ServiceHub: 'Formal shoes, neat and polished. Men: black only. Women: no heels.',
        ECLINIC: 'Formal shoes, neat and polished. Men: black only. Women: no heels.',
      },
      failReasons: [
        { label: 'Casual / non-formal shoes' },
        { label: 'Shoes damaged / dirty / not polished' },
      ],
    },
    {
      id: 'socks', label: 'Socks', gender: 'all',
      rule: 'Neat, clean socks. Black or dark blue.',
      ruleByCategory: {
        HOME: 'Neat, clean socks. Black or dark blue.',
        ServiceHub: 'Neat, clean socks. Black or dark blue.',
        ECLINIC: 'Neat, clean socks. Black or dark blue.',
      },
      failReasons: [{ label: 'Socks: Missing / Dirty / Dark-Coloured' }],
    },
    {
      id: 'jewellery', label: 'Jewellery', gender: 'all',
      rule: 'Nothing below the elbow: no ring, watch, band, bracelet or bangle. Above the elbow only simple ear studs, a small nose-pin and one chain inside the shirt. Anklets tucked in socks. Anything else passes only with a pre-informed exception.',
      failReasons: [{ label: 'Unwanted jewellery' }],
    },
    {
      id: 'hair_m', label: 'Hair', gender: 'M', closeUp: true,
      rule: 'Side locks up to ear lobe. Ears and forehead not covered. Combed; gel if unmanageable.',
      failReasons: [
        { label: 'Male Hair: Long Hair' },
        { label: 'Hair: Not Maintained / Not Properly Combed' },
      ],
    },
    {
      // paused: not reviewed and not scored until QualityLead asks for it back (24 Nov). Remove the flag to restore.
      id: 'facial_hair', label: 'Beard / moustache', gender: 'M', closeUp: true, paused: true,
      rule: 'Clean shave OR beard/moustache trimmed and well maintained. Must look smart and presentable, never shabby.',
      failReasons: [
        { label: 'Male Facial Hair: Beard / Moustache Unkempt' },
        { label: 'Moustache: Not Properly Maintained' },
      ],
    },
    {
      id: 'hair_f', label: 'Hair bun + hairnet', gender: 'F', closeUp: true,
      rule: 'Hair tied in a neat bun with a hairnet.',
      failReasons: [
        { label: 'Female Hair: Bun and Hair Net Not Maintained' },
        { label: 'Hair: Not Maintained / Not Properly Combed' },
      ],
    },
  ],

  // Mandatory reason when an auditor picks "Not clear".
  cantTellReasons: [
    'Image not uploaded',
    'One of the images not uploaded',
    'Image blurry / unclear',
    'Too dark / poor lighting',
    'Face or uniform not visible',
    'Parameter out of frame (nails / shoes / socks not in photo)',
    'Photo looks reused / old',
    'Other',
  ],

  exceptionTypes: ['Religious', 'Ritual', 'Medical', 'Other'],

  calibration: {
    gatePct: 97,             // human audit can stop once this is held...
    windowDays: 14,          // ...over this many rolling days...
    minParamsInWindow: 2000, // ...with at least this many compared parameter calls
    samplePct: 10,           // share of AI-PASS selfies pulled for blind human check each day
  },

  repeatOffender: { week: 2, month: 3 }, // failing days in the period to count as a repeat offender

  reportRecipients: {
    director: 'Director – Logistics',
    cityHeads: {
      Bengaluru: 'City Logistics Head – Bengaluru',
      Hyderabad: 'City Logistics Head – Hyderabad',
      Mumbai: 'City Logistics Head – Mumbai',
      'Delhi NCR': 'City Logistics Head – Delhi NCR',
      Pune: 'City Logistics Head – Pune',
    },
  },
};

"""Required human checks, bound to the selected evidence and successful assessments."""
from __future__ import annotations

import hashlib
import json

from netra.appearance import CONFIDENCE_THRESHOLD, QUESTIONS, SLOT_MODELS, slot_model, slot_of
from web.sampling import independent_review_sample

BLIND_REVIEW = 100  # 0100: independent calibration / historical full review
FOCUSED_REVIEW = 101  # 0101: guided operational review


def review_scope(case: dict) -> dict:
    rubric = case.get('rubric')
    upload = case.get('upload') or {}
    one_image = (upload.get('source_known') is True
                 and ((upload.get('full_uploaded') is True and upload.get('nails_uploaded') is False)
                      or (upload.get('full_uploaded') is False and upload.get('nails_uploaded') is True)))
    if rubric and one_image:
        # A full explicit human checklist remains complete when a late model result
        # arrives. Operational mode keeps this exception out of blind calibration.
        reasons = {q['name']: ['One image submitted. Judge this check from the available evidence; choose Can\'t tell if it is insufficient.']
                   for q in QUESTIONS}
        reasons['uploaded'] = ['One image submitted according to the Scheduler record.']
        identity = {'item': case['id'], 'evidence': case.get('evidence_id'), 'rubric': rubric,
                    'upload': upload, 'reasons': reasons, 'one_image': True}
        token = hashlib.sha256(json.dumps(identity, sort_keys=True, default=str).encode()).hexdigest()
        return {'mode': FOCUSED_REVIEW, 'ready': True, 'reasons': reasons, 'token': token, 'one_image': True}
    prospective_blind = (case.get('bucket') == 'control_pass'
                         and independent_review_sample(case.get('emp_id'), case.get('sub_date')))
    if not rubric or case.get('bucket') == 'historical_drift' or (case.get('bucket') == 'control_pass' and not prospective_blind):
        return {'mode': BLIND_REVIEW, 'ready': True, 'reasons': {}, 'token': None}
    if prospective_blind:
        return {'mode': BLIND_REVIEW, 'ready': case.get('independent_models_ready') is True,
                'reasons': {}, 'token': None}

    assessed = {}
    for result in case.get('model_results', []):
        if (slot_of(result.get('model')) is None or result.get('status') not in {'ok', 'missing_photos'}
                or not result.get('api_called') or result.get('rubric_version') != rubric['rubric_version']
                or result.get('request_fingerprint') != rubric['request_fingerprint']):
            continue
        previous = assessed.get(result['model'])
        if previous is None or result['id'] > previous['id']:
            assessed[result['model']] = result
    assessed = {slot: assessed[name] for slot in SLOT_MODELS if (name := slot_model(assessed, slot))}

    reasons = {}
    for question in QUESTIONS:
        key = question['name']
        messages, verdicts = [], []
        for slot in SLOT_MODELS:
            answer = assessed.get(slot, {}).get('answers', {}).get(key)
            if not answer:
                continue
            raw, verdict = answer['raw_verdict'], answer['verdict']
            verdicts.append((raw, verdict))
            if raw == 'FAIL':
                messages.append('A possible issue needs your check against the photo.')
            elif raw == 'CANNOT_ASSESS':
                messages.append('The assessment could not establish this check from the photos.')
            confidence = answer.get('confidence')
            if confidence is not None and confidence < CONFIDENCE_THRESHOLD:
                messages.append('Assessment confidence is below the review threshold.')
            elif raw == 'PASS' and verdict == 'CANNOT_ASSESS':
                messages.append('The assessment marked this check uncertain.')
        if len(set(verdicts)) > 1:
            messages.append('The assessments differ on this check.')
        if messages:
            reasons[key] = list(dict.fromkeys(messages))

    missing_upload = (upload.get('source_known') is True and upload.get('presence_status') == 'present'
                      and (upload.get('full_uploaded') is False or upload.get('nails_uploaded') is False))
    if missing_upload:
        missing = ('Both required photos were not uploaded.' if not upload['full_uploaded'] and not upload['nails_uploaded']
                   else 'The full-body photo was not uploaded.' if not upload['full_uploaded']
                   else 'The hands/face photo was not uploaded.')
        reasons['uploaded'] = ['Scheduler records attendance with a missing upload. ' + missing]
    no_photos = (missing_upload and upload['full_uploaded'] is False and upload['nails_uploaded'] is False
                 and not case.get('has_full') and not case.get('has_nails'))
    keys = {q['name'] for q in QUESTIONS}
    ready = no_photos or (set(assessed) == set(SLOT_MODELS)
                         and all(keys <= set(r['answers']) for r in assessed.values()))
    identity = {'item': case['id'], 'evidence': case.get('evidence_id'), 'rubric': rubric,
                'assessments': {r['model']: r['id'] for r in assessed.values()}, 'reasons': reasons,
                'upload': upload, 'ready': ready}
    token = hashlib.sha256(json.dumps(identity, sort_keys=True, default=str).encode()).hexdigest()
    return {'mode': FOCUSED_REVIEW, 'ready': ready, 'reasons': reasons, 'token': token}

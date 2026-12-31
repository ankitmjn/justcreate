"""Check that benchmark review cannot overwrite human evidence or misassign scores."""
import csv
import json

import pytest

from scripts import reel_compare_review as review


def test_machine_review_rejects_missing_or_duplicate_candidate():
    row = dict(candidate_id='C001', scores={d: 4 for d in review.DIMENSIONS},
               critical_factual_or_constraint_error=False, edit_band='light', issues=[])
    with pytest.raises(ValueError):
        review.validate_reviews(json.dumps({'reviews': [row, row]}), ['C001', 'C002'])
    assert review.validate_reviews(json.dumps({'reviews': [row]}), ['C001']) == [row]
    row['scores']['natural_language'] = True
    with pytest.raises(ValueError):
        review.validate_reviews(json.dumps({'reviews': [row]}), ['C001'])


def test_reexport_preserves_actual_human_measurements(tmp_path, monkeypatch):
    item = dict(candidate_id='C001', brief_id='JC01_english', brand='Synthetic',
                brief={}, unavailable=True, script=None)
    monkeypatch.setattr(review, 'candidates', lambda folder: [item])
    review.export_packet(tmp_path)
    path = tmp_path / 'human_review.csv'
    with path.open() as handle:
        rows = list(csv.DictReader(handle))
    assert rows[0]['active_editing_seconds'] == ''
    rows[0]['active_editing_seconds'] = '73'
    rows[0]['reviewer_id'] = 'R1'
    with path.open('w', newline='') as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    review.export_packet(tmp_path)
    with path.open() as handle:
        saved = list(csv.DictReader(handle))
    assert saved[0]['active_editing_seconds'] == '73'
    assert saved[0]['reviewer_id'] == 'R1'


def test_parallel_review_persists_each_evaluator_once_and_resumes(tmp_path, monkeypatch):
    items = [dict(candidate_id='C001', brief_id='B1', brand='Demo', brief={},
                  script={'caption': 'Ad'}, schema_valid=True)]
    monkeypatch.setattr(review, 'export_packet', lambda folder: items)
    monkeypatch.setattr(review.compare, 'credentials', lambda: {'unused': 'secret'})
    calls = []
    def fake_call(provider, keys, system, prompt, limit):
        calls.append(provider)
        row = dict(candidate_id='C001', scores={d: 4 for d in review.DIMENSIONS},
                   critical_factual_or_constraint_error=False, edit_band='light', issues=[])
        return dict(provider=provider, success=True, raw_text=json.dumps({'reviews': [row]}),
                    tokens={'estimated_usd': .01})
    monkeypatch.setattr(review.compare, 'call', fake_call)
    review.judge(tmp_path, workers=2)
    review.judge(tmp_path, workers=2)
    saved = [json.loads(line) for line in (tmp_path / 'judge_attempts.jsonl').read_text().splitlines()]
    assert sorted(calls) == ['claude', 'openai']
    assert len(saved) == 2 and all(len(r['reviews']) == 1 for r in saved)


def test_parallel_review_accounts_for_budget_before_submission(tmp_path, monkeypatch):
    items = [dict(candidate_id='C001', brief_id='B1', brand='Demo', brief={}, script={}, schema_valid=True)]
    monkeypatch.setattr(review, 'export_packet', lambda folder: items)
    monkeypatch.setattr(review.compare, 'credentials', lambda: {})
    (tmp_path / 'judge_attempts.jsonl').write_text(json.dumps(dict(batch_id='old', tokens={'estimated_usd': 2.9}))+'\n')
    monkeypatch.setattr(review.compare, 'call', lambda *args: pytest.fail('No budget for another call'))
    with pytest.raises(ValueError, match='budget'):
        review.judge(tmp_path, workers=4)

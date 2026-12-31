"""Summarize observations and explicitly provisional machine reviews."""
import argparse
from collections import Counter, defaultdict
import csv
import json
from pathlib import Path
import statistics
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import reel_compare as compare
from scripts.reel_compare_review import DIMENSIONS


def report(folder):
    attempts = compare.load_results(folder)
    mapping = {r['candidate_id']: r for r in json.loads((folder / 'provider_map.json').read_text())}
    manifest = json.loads((folder / 'manifest.json').read_text())
    briefs = {r['id']: r['brief'] for r in manifest['corpus']['briefs']}
    path = folder / 'judge_attempts.jsonl'
    judgments = [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []
    # A resumed run may add Gemini and reassess an expanded candidate set.
    # Use the latest successful batch for each brief and evaluator once.
    latest = {}
    for batch in judgments:
        if batch.get('reviews'):
            latest[(batch['brief_id'], batch['provider'])] = batch
    reviews = []
    for batch in latest.values():
        for item in batch.get('reviews', []):
            reviews.append(dict(item, **mapping[item['candidate_id']], evaluator=batch['provider'],
                language=briefs[mapping[item['candidate_id']]['brief_id']]['language']))
    metrics = {}
    for provider in compare.PROVIDERS:
        primary = [r for r in attempts if r['provider'] == provider and r['phase'] == 'primary']
        selected = {}
        for r in attempts:
            if r['provider'] == provider and r.get('assessment', {}).get('schema_valid'):
                selected.setdefault(r['brief_id'], r)
        valid = list(selected.values())
        scored = [r for r in reviews if r['provider'] == provider]
        by_candidate = defaultdict(list)
        for r in scored:
            by_candidate[r['candidate_id']].append(r)
        band_order = {'none': 0, 'light': 1, 'moderate': 2, 'heavy': 3}
        conservative_bands = [max((r['edit_band'] for r in group), key=band_order.get)
                              for group in by_candidate.values()]
        metrics[provider] = dict(
            generated=len(valid),
            primary_valid=sum(r.get('assessment', {}).get('schema_valid', False) for r in primary),
            completed_double_reviews=sum(len(r) == 2 for r in by_candidate.values()),
            machine_quality_mean=statistics.mean(statistics.mean(r['scores'].values()) for r in scored) if scored else None,
            dimension_means={d: statistics.mean(r['scores'][d] for r in scored) if scored else None for d in DIMENSIONS},
            language_means={lang: statistics.mean(statistics.mean(r['scores'].values()) for r in scored if r['language'] == lang)
                            if any(r['language'] == lang for r in scored) else None for lang in ('english', 'hinglish')},
            evaluator_means={e: statistics.mean(statistics.mean(r['scores'].values()) for r in scored if r['evaluator'] == e)
                             if any(r['evaluator'] == e for r in scored) else None for e in ('openai', 'claude')},
            edit_bands_by_evaluator={e: dict(Counter(r['edit_band'] for r in scored if r['evaluator'] == e)) for e in ('openai', 'claude')},
            conservative_edit_bands=dict(Counter(conservative_bands)),
            edit_band_agreements=sum(len(group) == 2 and len({r['edit_band'] for r in group}) == 1 for group in by_candidate.values()),
            critical_flag_either=sum(any(r['critical_factual_or_constraint_error'] for r in group) for group in by_candidate.values()),
            critical_flag_both=sum(len(group) == 2 and all(r['critical_factual_or_constraint_error'] for r in group) for group in by_candidate.values()),
            mandatory_failures=[r['brief_id'] for r in valid if r['assessment']['issues']],
            fast_spoken_pace=[r['brief_id'] for r in valid if r['assessment']['words_per_second'] > 2.6],
            slow_spoken_pace=[r['brief_id'] for r in valid if r['assessment']['words_per_second'] < 1.3],
            median_words_per_second=statistics.median(r['assessment']['words_per_second'] for r in valid) if valid else None,
            human_editing_seconds=None,
        )
    (folder / 'quality_summary.json').write_text(json.dumps(metrics, indent=2) + '\n')
    (folder / 'machine_reviews_unblinded.json').write_text(json.dumps(reviews, ensure_ascii=False, indent=2) + '\n')
    primary_by_pair = {(r['brief_id'], r['provider']): r for r in attempts if r['phase'] == 'primary'}
    review_by_id = defaultdict(list)
    for r in reviews:
        review_by_id[r['candidate_id']].append(r)
    fields = ['provider', 'model', 'brief_id', 'language', 'candidate_id', 'primary_status', 'eventual_status',
              'selected_attempt', 'total_attempts', 'primary_elapsed_seconds', 'successful_elapsed_seconds',
              'estimated_usd_known_all_attempts', 'usage_missing_attempts', 'cost_basis', 'spoken_words', 'words_per_second',
              'machine_quality_mean', 'machine_edit_band_conservative', 'machine_critical_flag_either',
              'human_editing_seconds']
    with (folder / 'comparison.csv').open('w', newline='') as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for cid, meta in mapping.items():
            attempt = primary_by_pair.get((meta['brief_id'], meta['provider']), {})
            related = [r for r in attempts if r['provider'] == meta['provider'] and r['brief_id'] == meta['brief_id']]
            chosen = next((r for r in related if r.get('assessment', {}).get('schema_valid')), {})
            assessment = chosen.get('assessment', {})
            token = chosen.get('tokens') or {}
            judgments_for_script = review_by_id[cid]
            writer.writerow(dict(provider=meta['provider'], model=manifest['providers'][meta['provider']]['model'],
                brief_id=meta['brief_id'], language=briefs[meta['brief_id']]['language'], candidate_id=cid,
                primary_status='valid' if attempt.get('assessment', {}).get('schema_valid') else 'failed' if attempt else 'not_run',
                eventual_status='valid' if chosen else 'unavailable', selected_attempt=chosen.get('attempt'), total_attempts=len(related),
                primary_elapsed_seconds=attempt.get('elapsed_seconds'), successful_elapsed_seconds=chosen.get('elapsed_seconds'),
                estimated_usd_known_all_attempts=sum((r.get('tokens') or {}).get('estimated_usd', 0) for r in related),
                usage_missing_attempts=sum(not r.get('tokens') for r in related),
                cost_basis=token.get('cost_basis'), spoken_words=assessment.get('spoken_words'),
                words_per_second=assessment.get('words_per_second'),
                machine_quality_mean=statistics.mean(statistics.mean(r['scores'].values()) for r in judgments_for_script) if judgments_for_script else None,
                machine_edit_band_conservative=max((r['edit_band'] for r in judgments_for_script), key=band_order.get) if judgments_for_script else None,
                machine_critical_flag_either=any(r['critical_factual_or_constraint_error'] for r in judgments_for_script) if judgments_for_script else None,
                human_editing_seconds=None))
    print(json.dumps(metrics, indent=2))
    return metrics


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, required=True)
    report(parser.parse_args().out)

"""Explicit scenario estimates from local counters, never a Railway bill guarantee."""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / 'data/linux-validation-20261231'


def main():
    measured = json.loads((OUT / 'measurements.json').read_text())
    rows = [json.loads(s) for s in (OUT / 'samples.jsonl').read_text().splitlines()]
    rows = [r for r in rows if 'services' in r]
    phases = {p['name']: p for p in measured['phases']}

    def memory(name, field):
        selected = [r for r in rows if r['phase'] == name]
        return sum(sum(s[field] for s in r['services']) for r in selected) / len(selected)

    def cpu_rate(name):
        services = list(phases[name]['services'].values())
        return sum(s['cpu_seconds'] for s in services) / services[0]['sample_span_seconds']

    idle_names = ['idle_after_ai', 'idle_after_all']
    baseline_cpu = sum(cpu_rate(p) for p in idle_names) / len(idle_names)
    estimates = {}
    scenarios = [('light', 25, 10, 2000), ('pilot', 100, 25, 10000), ('busy', 500, 100, 50000)]
    for convention, field in [('working_set', 'working_bytes'), ('including_file_cache', 'raw_bytes')]:
        baseline_memory = sum(memory(p, field) for p in idle_names) / len(idle_names)
        workloads = {}
        for phase, count in [('ai', 3), ('ocr', 4), ('web_burst', 600)]:
            duration = phases[phase]['duration_seconds']
            workloads[phase] = {
                'incremental_cpu_seconds_per_item': max(0, cpu_rate(phase) - baseline_cpu) * duration / count,
                'incremental_gb_seconds_per_item': max(0, memory(phase, field) - baseline_memory) / 1e9 * duration / count,
                'elapsed_seconds_per_item': duration / count}
        estimates[convention] = {'baseline_gb': baseline_memory / 1e9,
                                'baseline_cpu_cores': baseline_cpu, 'workloads': workloads, 'scenarios': []}
        for name, ai, ocr, web in scenarios:
            counts = {'ai': ai, 'ocr': ocr, 'web_burst': web}
            avg_cpu = baseline_cpu + sum(workloads[k]['incremental_cpu_seconds_per_item'] * v for k, v in counts.items()) / 86400
            avg_gb = baseline_memory / 1e9 + sum(workloads[k]['incremental_gb_seconds_per_item'] * v for k, v in counts.items()) / 86400
            components = {'memory': avg_gb * 10, 'cpu': avg_cpu * 20,
                          'volume_budget': 2 * .15, 'egress_budget': 10 * .05}
            infrastructure = max(5, sum(components.values()))
            # A planning allowance only; no separate storage provider was purchased.
            total = infrastructure + .50
            estimates[convention]['scenarios'].append({
                'name': name, 'daily_ai_analyses': ai, 'daily_ocr_documents': ocr, 'daily_web_requests': web,
                'components_usd': components, 'offsite_backup_allowance_usd': .50,
                'estimated_monthly_before_tax_usd': round(total, 2),
                'with_25_percent_operating_headroom_usd': round(total * 1.25, 2),
                'illustrative_18_percent_tax_usd': round(total * 1.18, 2),
                'api_fees_domain_and_paid_monitoring_excluded': True})
    results = {
        'rates_checked_on': '2026-12-31', 'rates_source': 'https://docs.railway.com/pricing',
        'budget_usd': 15, 'memory_unit': 'decimal GB for conservative conversion',
        'scope': 'Five synthetic workspaces; persistent app, OCR and Ollama services. Linux ARM local VM.',
        'assumptions': ['30 day month; workload counts are across the entire pilot, not per creator.',
                        'CPU cost derived from cumulative CPU time, not the configured CPU ceiling.',
                        'Model unloaded between requests; caches observed after generation remain in the conservative case.',
                        'One health request per second adds measurement overhead to the idle baseline.',
                        'No live integration traffic, large customer database, sustained soak or Railway bill was measured.',
                        'The 18 percent tax column is illustrative only; actual account tax is unverified.',
                        'Offsite backup allowance is a budget placeholder, not a vendor quote.',
                        'Does not include public AI API token charges, a domain or a paid monitoring plan.'],
        'estimates': estimates,
        'decision': 'Not confirmed within $15. Full current configuration has Railway compatibility blockers; conservative pilot estimate has insufficient tax and operating headroom.'}
    (OUT / 'cost-forecast.json').write_text(json.dumps(results, indent=2) + '\n')
    print(json.dumps({name: value['scenarios'] for name, value in estimates.items()}, indent=2))


if __name__ == '__main__': main()

"""Hosting estimate for the hosted AI profile. Never a billing guarantee."""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / 'data/railway-validation-20261231'


def main():
    measured = json.loads((OUT/'measurements.json').read_text())
    samples = [json.loads(line) for line in (OUT/'samples.jsonl').read_text().splitlines()]
    samples = [s for s in samples if 'services' in s]
    phases = {p['name']:p for p in measured['phases']}
    assert measured['profile'] == 'hosted_haiku'
    assert all(p.get('returncode',0)==0 for p in phases.values())
    assert all(not s['OOMKilled'] for s in measured['final_container_states'].values())

    def memory(name,field):
        rows=[s for s in samples if s['phase']==name]
        return sum(sum(v[field] for v in s['services']) for s in rows)/len(rows)
    def cpu(name):
        return sum(p['cpu_seconds'] for p in phases[name]['services'].values())/phases[name]['duration_seconds']

    idle=[name for name in ('idle_after_ai','idle_after_all','soak') if name in phases]
    # Use the largest idle average, not the quietest period, for planning.
    baseline_cpu=max(cpu(name) for name in idle)
    estimates={}
    for convention,field in [('working_set','working_bytes'),('including_file_cache','raw_bytes')]:
        baseline_memory=max(memory(name,field) for name in idle)
        units={'ai':33,'ocr':4,'web_burst':600}
        increments={}
        for name,count in units.items():
            duration=phases[name]['duration_seconds']
            increments[name]={'cpu_seconds':max(0,cpu(name)-baseline_cpu)*duration/count,
                              'gb_seconds':max(0,memory(name,field)-baseline_memory)/1e9*duration/count}
        scenarios=[]
        for name,ai,ocr,web in [('light',25,10,2000),('pilot',100,25,10000),('busy',500,100,50000)]:
            counts={'ai':ai,'ocr':ocr,'web_burst':web}
            avg_cpu=baseline_cpu+sum(increments[k]['cpu_seconds']*v for k,v in counts.items())/86400
            avg_gb=baseline_memory/1e9+sum(increments[k]['gb_seconds']*v for k,v in counts.items())/86400
            components={'memory':avg_gb*10,'cpu':avg_cpu*20,'volume_allowance':2*.15,'egress_allowance':10*.05}
            railway=max(5,sum(components.values()))
            total=railway+.50
            buffered=total*1.25
            scenarios.append({'name':name,'daily_ai_operations':ai,'daily_ocr':ocr,'daily_web':web,
                              'components_usd':components,'railway_before_tax_usd':round(railway,2),
                              'with_backup_allowance_usd':round(total,2),'with_25_percent_headroom_usd':round(buffered,2),
                              'with_headroom_and_illustrative_18_percent_tax_usd':round(buffered*1.18,2),
                              'within_15_with_headroom':buffered<=15})
        estimates[convention]={'idle_gb':baseline_memory/1e9,'idle_cpu_cores':baseline_cpu,
                              'incremental_units':increments,'scenarios':scenarios}
    peak={field:max(sum(v[field] for v in s['services']) for s in samples) for field in ('working_bytes','raw_bytes')}
    old=json.loads((ROOT/'data/linux-validation-20261231/cost-forecast.json').read_text())
    result={'scope':'Local Linux Docker measurement with real OCR and simulated hosted API transport',
            'rates_source':'https://docs.railway.com/pricing','rates_checked':'2026-12-31',
            'peak_bytes':peak,'estimates':estimates,
            'previous_idle_cpu_cores':old['estimates']['working_set']['baseline_cpu_cores'],
            'assumptions':['Five synthetic workspaces; no actual Meta or Gmail traffic.',
                           'One health probe per second; use largest warm idle phase average.',
                           'Hosted AI costs excluded. Simulated transport is not live model performance or token pricing.',
                           'AI operations mix 30 enquiry analyses and three introductions. Reel runtime covered by offline suite, not load tested here.',
                           '2 GB used volume allowance, 10 GB egress, $0.50 backup allowance; actual storage and retention may vary.',
                           '25 percent operating headroom; 18 percent tax is only a sensitivity example, not a verified tax rate.',
                           'Domain, paid monitoring and provider API charges excluded.',
                           'Memory includes both active and file cache conventions because Railway accounting was not measured.',
                           'Small fixtures and short run cannot establish long term uptime or a guaranteed bill.']}
    (OUT/'cost-forecast.json').write_text(json.dumps(result,indent=2)+'\n')
    print(json.dumps(result,indent=2))


if __name__=='__main__':main()

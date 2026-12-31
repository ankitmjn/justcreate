"""Summarize measured cases without treating provider simulations as live SLAs."""
import json
import math
import os
import argparse
from datetime import datetime
from pathlib import Path
from collections import Counter

ROOT=Path(os.getenv('JC_CAPACITY_OUTPUT',str(Path(__file__).resolve().parents[2]/'data/capacity-validation-20261231')))

def stats(values):
    if not values:return None
    a=sorted(values)
    return dict(n=len(a),mean=sum(a)/len(a),p95=a[math.ceil(len(a)*.95)-1],max=max(a))

def summarize(path):
    r=json.loads(path.read_text());n=r['creators']
    samples_file=path.parent/'samples.jsonl'
    if samples_file.exists():
        samples=[json.loads(line) for line in samples_file.read_text().splitlines()]
        r['resources']={phase:{key:stats([v[key] for v in samples if v['phase']==phase and key in v])
            for key in ('cores','raw_bytes','working_bytes','pids')}
            for phase in sorted({v['phase'] for v in samples})}
    # The first measured driver's final kill could race an in flight health
    # probe. Preserve the raw record and label that operator induced disconnect.
    killed=datetime.fromisoformat(r['container_state']['FinishedAt'].replace('Z','+00:00')).timestamp()
    for probe in r['health']:
        if probe['status']!=200 and abs(probe['at']-killed)<1:
            probe['phase']='operator_shutdown'
    out=dict(creators=n,case=path.parent.name,startup=r.get('startup'),restart=r.get('restart'),
             driver_error=r.get('driver_error'),resources=r.get('resources'),limits=r['limits'])
    web=r.get('webhooks',[])
    offered=[v for v in web if v['status']!='not_offered_after_240s']
    out['webhooks']=dict(status_counts=dict(Counter(str(v['status']) for v in web)),
        latency_seconds=stats([v['seconds'] for v in offered]),duration_seconds=r.get('burst_seconds'))
    out['health']={phase:dict(statuses=dict(Counter(str(v['status']) for v in r['health'] if v['phase']==phase)),
        latency_seconds=stats([v['seconds'] for v in r['health'] if v['phase']==phase]))
        for phase in sorted({v['phase'] for v in r['health']})}
    scripts=r.get('scripts',[])
    out['scripts']=dict(attempted=len(scripts),statuses=dict(Counter(str(v.get('status','exception')) for v in scripts)),
        generation_seconds=stats([v['generation_seconds'] for v in scripts if 'generation_seconds' in v]),
        total_seconds=stats([v['total_seconds'] for v in scripts]),
        fallback_count=sum(v.get('source')=='openai' for v in scripts),
        save_responses_200=sum(v.get('save_status')==200 for v in scripts),
        unapproved_export_blocked=sum(v.get('unapproved_export_status')==409 for v in scripts),
        approved_exports=sum(v.get('approved_export_status')==200 and v.get('shared') is False for v in scripts),
        requires_review=sum(v.get('requires_review') is True and v.get('unsaved') is True for v in scripts))
    out['result']='blocked_at_startup'
    marker=path.parent/'before_restart'/'ready.json'
    if marker.exists() and r.get('startup',{}).get('health_at'):
        started=json.loads(marker.read_text())['started']
        out['runtime_startup_seconds']=r['startup']['health_at']-started
    if 'final' in r:
        ledger_file=path.parent/'provider-ledger-after-stop.json'
        final_ledger=json.loads(ledger_file.read_text()) if ledger_file.exists() else r['ledger_final']
        events=r['final']['events'];sends=[v for v in final_ledger if v['kind']=='send']
        delivered=Counter((v['account'],v['item']) for v in sends)
        received={v['comment_id'] for v in events}
        acknowledged={item for v in web if v['status']==200 for item in v['ids']}
        qtime=[];quiet=[]
        received_at={(v['account_id'],v['comment_id']):v['received_at'] for v in events}
        for v in sends:
            if (v['account'],v['item']) in received_at:
                duration=v['at']-received_at[(v['account'],v['item'])]
                qtime.append(duration)
                if v['item'].startswith('quiet-'):quiet.append(duration)
        out['delivery']=dict(statuses=dict(Counter(v['status'] for v in events)),
            unique_persisted=len(received),acknowledged_unique=len(acknowledged),
            acknowledged_missing=sorted(acknowledged-received),
            provider_acceptances=len(sends),duplicate_sends=sum(max(0,c-1) for c in delivered.values()),
            queue_seconds=stats(qtime),quiet_creator_queue_seconds=stats(quiet),
            uncertain=[v for v in events if v['comment_id']=='crash-uncertain'],
            queued_recovery_statuses=dict(Counter(v['status'] for v in events if v['comment_id'].startswith('recovery-'))),
            accepted_before_kill=r['crash_accepted_before_kill'],
            saved_script_after_restart=r.get('saved_script_after_restart'),
            saved_versions=len(r['final']['scripts']))
        desired=min(n,50 if n==500 else 20)
        script_stats=out['scripts']['generation_seconds']
        burst_health=out['health'].get('burst',{})
        burst_latencies=burst_health.get('latency_seconds')
        crash=out['delivery']['uncertain']
        out['gates']=dict(
            all_planned_webhooks_acknowledged=len(web)==1000+n-1+50 and all(v['status']==200 for v in web),
            webhook_p95_under_two_seconds=bool(offered) and out['webhooks']['latency_seconds']['p95']<=2,
            burst_health_all_ok=bool(burst_latencies) and set(burst_health['statuses'])=={'200'},
            burst_health_p95_under_one_second=bool(burst_latencies) and burst_latencies['p95']<=1,
            all_script_flows_complete=len(scripts)==desired and all(v.get('save_status')==200 and v.get('unapproved_export_status')==409 for v in scripts),
            script_p95_under_thirty_seconds=bool(script_stats) and script_stats['p95']<=30,
            zero_acknowledged_comments_missing=not out['delivery']['acknowledged_missing'],
            zero_duplicate_sends=out['delivery']['duplicate_sends']==0,
            uncertain_send_held=bool(r['crash_accepted_before_kill']) and bool(crash) and all(v['status']=='unknown' for v in crash),
            all_ten_recovery_replies_accepted=out['delivery']['queued_recovery_statuses']=={'accepted':10},
            approved_flow_completed_and_survives=bool((r.get('saved_script_after_restart') or {}).get('approved')),
            restart_under_sixty_seconds=bool(r.get('restart',{}).get('ok')) and r['restart']['seconds']<=60)
        if 'runtime_startup_seconds' in out:
            out['gates']['runtime_startup_under_sixty_seconds']=0 <= out['runtime_startup_seconds'] <= 60
        out['result']='passed_short_simulation' if all(out['gates'].values()) else 'failed'
    phases=r.get('resources',{})
    # Conservative forecast uses raw cgroup memory, including page cache. Base
    # usage includes frequent diagnostic health checks. Actual Railway metering
    # and a long live workload still need validation.
    idle=phases.get('idle')
    if idle and idle['cores'] and idle['raw_bytes']:
        cores=idle['cores']['mean'];gb=idle['raw_bytes']['mean']/1e9
        burst=phases.get('burst',idle)
        burst_core=max(cores,(burst.get('cores') or {}).get('mean',cores))
        burst_gb=max(gb,(burst.get('raw_bytes') or {}).get('mean',gb*1e9)/1e9)
        projections={}
        for name,fraction in [('idle',0),('one_hour_busy_per_day',1/24),('four_hours_busy_per_day',4/24)]:
            cpu=20*(cores*(1-fraction)+burst_core*fraction)
            memory=10*(gb*(1-fraction)+burst_gb*fraction)
            # Explicit allowances, not measured usage: OCR reserve 50 MB,
            # volume 5 GB, egress 10 GB and external backups $0.50.
            resources=cpu+memory+.50+.75+.50
            base=max(5,resources)+.50
            projections[name]=dict(cpu=cpu,memory=memory,platform_and_backup_usd=base,
                with_25_percent_headroom=base*1.25,with_headroom_and_illustrative_18_percent_tax=base*1.25*1.18)
        out['forecast']=dict(cpu_cores=cores,raw_memory_gb=gb,scenarios=projections,
            excludes='AI API charges, domain, paid support, actual provider rate limits; allowances are not measurements')
    return out

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--cases',nargs='+',default=['5','20-measured','100','500']);args=parser.parse_args()
    results=[summarize(ROOT/name/'results.json') for name in args.cases if (ROOT/name/'results.json').exists()]
    (ROOT/'summary.json').write_text(json.dumps(results,indent=2))
    for r in results:
        print(json.dumps({k:v for k,v in r.items() if k not in ('resources','health','delivery')},indent=2))

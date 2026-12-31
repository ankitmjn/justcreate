"""Host driver. Runs only disposable, explicitly named synthetic containers.

Usage: .venv-live/bin/python deploy/capacity/run.py --creators 20 100 500
"""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from collections import Counter
import hashlib
import hmac
import http.client
import json
import math
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import threading
import time

import requests

REPO = Path(__file__).resolve().parents[2]
OUT = Path(os.getenv('JC_CAPACITY_OUTPUT', str(REPO/'data/capacity-validation-20261231')))
OUT.mkdir(parents=True,exist_ok=True)
IMAGE=os.getenv('JC_CAPACITY_IMAGE','justcreate-capacity:20261231')
NETWORK='jc-capacity-isolated'
ORIGIN='http://localhost:18050'
META_SECRET='capacity-test-meta-secret'

def docker(*args, check=True):
    p=subprocess.run(['docker',*args],capture_output=True,text=True)
    if check and p.returncode: raise RuntimeError(p.stderr[-1600:])
    return p.stdout.strip()

def emit(**data):
    print(json.dumps(dict(at=time.time(),**data)),flush=True)

def stats(values):
    if not values: return None
    v=sorted(values)
    return dict(n=len(v),mean=sum(v)/len(v),p50=v[math.ceil(len(v)*.5)-1],p95=v[math.ceil(len(v)*.95)-1],max=max(v))

class UnixHTTP(http.client.HTTPConnection):
    def connect(self):
        self.sock=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.host)

endpoint=json.loads(docker('context','inspect'))[0]['Endpoints']['docker']['Host'].removeprefix('unix://')

def api(path):
    c=UnixHTTP(endpoint,timeout=5)
    try:
        c.request('GET',path,headers={'Host':'localhost'})
        r=c.getresponse()
        data=json.loads(r.read())
        if r.status!=200: raise RuntimeError(str(data))
        return data
    finally: c.close()

def ledger():
    return requests.get('http://localhost:18051/ledger',timeout=10).json()

class Case:
    def __init__(self,n,tag=None,cpu=1):
        self.n=n
        self.cpu=cpu
        self.tag=tag or os.getenv('JC_CAPACITY_PREFIX','')+str(n)
        self.directory=OUT/self.tag
        if (self.directory/'results.json').exists():
            raise RuntimeError('This case already has results. Use a fresh --tag; do not reuse benchmark state.')
        self.directory.mkdir(exist_ok=True)
        self.app='jc-capacity-app-'+self.tag
        self.provider='jc-capacity-provider-'+self.tag
        self.volume='jc-capacity-data-'+self.tag
        self.pvolume='jc-capacity-ledger-'+self.tag
        self.phase='startup'
        self.stop=threading.Event()
        self.samples=[]
        self.health=[]
        self.results={}
        self.work=[]

    def monitor(self):
        previous=None
        while not self.stop.wait(2):
            try:
                d=api('/containers/'+self.app+'/stats?stream=false&one-shot=true')
                stamp=time.time(); cpu=d['cpu_stats']['cpu_usage']['total_usage']/1e9
                mem=d['memory_stats']; raw=mem.get('usage',0)
                sample=dict(at=stamp,phase=self.phase,raw_bytes=raw,
                    working_bytes=max(0,raw-mem.get('stats',{}).get('inactive_file',0)),
                    cpu_seconds=cpu,pids=d.get('pids_stats',{}).get('current',0))
                if previous and cpu>=previous[1]: sample['cores']=(cpu-previous[1])/(stamp-previous[0])
                previous=(stamp,cpu)
                self.samples.append(sample)
                with (self.directory/'samples.jsonl').open('a') as f: f.write(json.dumps(sample)+'\n')
            except Exception as e:
                with (self.directory/'monitor-errors.log').open('a') as f: f.write(type(e).__name__+': '+str(e)+'\n')

    def health_loop(self):
        while not self.stop.wait(2):
            if self.phase=='startup': continue
            phase=self.phase;t=time.monotonic()
            try:
                r=requests.get(ORIGIN+'/healthz',timeout=10)
                status=r.status_code
            except requests.RequestException: status='timeout_or_connection'
            self.health.append(dict(at=time.time(),phase=phase,status=status,seconds=time.monotonic()-t))

    def ready(self,limit=240):
        start=time.time()
        while time.time()-start<limit:
            state=json.loads(docker('inspect',self.app))[0]['State']
            if not state['Running']:
                return dict(ok=False,seconds=time.time()-start,state=state)
            try:
                r=requests.get(ORIGIN+'/healthz',timeout=10)
                if r.status_code==200:
                    return dict(ok=True,seconds=time.time()-start,health_at=time.time(),health=r.json())
            except requests.RequestException: pass
            time.sleep(2)
        return dict(ok=False,seconds=time.time()-start,reason='readiness deadline')

    def webhook(self,events):
        entries=[]
        for row,item in events:
            entries.append(dict(id=row['account'],time=int(time.time()),changes=[dict(field='comments',value=dict(
                id=item,media={'id':row['media']},**{'from':{'id':'person-'+item,'username':'synthetic_person'}},
                text='LINK',timestamp=time.time()))]))
        raw=json.dumps(dict(object='instagram',entry=entries)).encode()
        signature='sha256='+hmac.new(META_SECRET.encode(),raw,hashlib.sha256).hexdigest()
        start=time.monotonic()
        try:
            r=requests.post(ORIGIN+'/webhooks/instagram',data=raw,headers={'Content-Type':'application/json',
                'X-Hub-Signature-256':signature},timeout=30)
            result=dict(status=r.status_code,seconds=time.monotonic()-start,ids=[item for _,item in events],at=time.time())
        except requests.RequestException as e:
            result=dict(status=type(e).__name__,seconds=time.monotonic()-start,ids=[item for _,item in events],at=time.time())
        return result

    def session(self,row):
        s=requests.Session();s.trust_env=False
        s.headers['Cookie']='jc_beta='+row['token']+'; jc_workspace='+row['workspace_cookie']
        s.headers['X-CSRF-Token']=row['csrf']
        return s

    def script(self,row,approve=False):
        start=time.monotonic();base=ORIGIN+'/api/deal-workspace/'+row['deal']+'/reel'
        result=dict(account=row['account'],approve=approve)
        def v(data): return dict(version=data['version'],brief_version=data['brief']['version'],agreement_version=data['agreement']['version'])
        try:
            with self.session(row) as s:
                state=s.get(base,timeout=60);state.raise_for_status()
                current=v(state.json())
                t=time.monotonic()
                generated=s.post(base+'/generate',json={**current,'mode':'ai','format':'continuous'},timeout=100)
                result.update(submission_status=generated.status_code,submission_seconds=time.monotonic()-t)
                if generated.status_code==202:
                    ident=generated.json()['job_id']
                    deadline=time.monotonic()+240
                    while time.monotonic()<deadline:
                        time.sleep(1)
                        generated=s.get(base+'/jobs/'+ident,timeout=30)
                        if generated.status_code!=200 or generated.json().get('status')=='done':break
                    else:
                        raise TimeoutError('AI job exceeded observation deadline')
                result.update(status=generated.status_code,generation_seconds=time.monotonic()-t)
                if generated.status_code!=200:
                    result['error']=generated.json();return result
                data=generated.json()
                if data.get('status')=='done':data=data['result']
                result.update(source=data['source'],requires_review=data['requires_review'],unsaved=not data['saved'])
                saved=s.post(base+'/versions',json={**current,'script':data['script']},timeout=60)
                result['save_status']=saved.status_code
                state=s.get(base,timeout=60).json();current=v(state)
                result['version']=current['version']
                result['unapproved_export_status']=s.post(base+'/export',json=current,timeout=60).status_code
                if approve:
                    preview=s.post(base+'/preview',json=current,timeout=60).json()
                    approved=s.post(base+'/approve',json={'review_token':preview['review_token'],'approved':True},timeout=60)
                    exported=s.post(base+'/export',json=current,timeout=60)
                    result.update(approval_status=approved.status_code,approved_export_status=exported.status_code,
                                  shared=exported.json().get('shared'))
        except Exception as e: result['exception']=type(e).__name__+': '+str(e)[:180]
        finally: result['total_seconds']=time.monotonic()-start
        return result

    def snapshot(self,label):
        target=self.directory/label
        target.mkdir(exist_ok=True)
        # Called only while stopped, so copies contain a consistent DB/WAL pair.
        docker('cp',self.app+':/persist/workspace/.',str(target))
        events=[]; saved=[]
        for row in self.rows:
            root=target/'beta/workspaces'/row['uid']
            p=root/'live.sqlite3'
            if p.exists():
                with sqlite3.connect(p) as db:
                    db.row_factory=sqlite3.Row
                    events.extend(dict(r) for r in db.execute('SELECT id,account_id,comment_id,status,received_at,accepted_at,detail,attempts FROM events'))
            p=root/'live-brands.sqlite3'
            if p.exists():
                with sqlite3.connect(p) as db:
                    db.row_factory=sqlite3.Row
                    saved.extend(dict(r) for r in db.execute('SELECT s.deal_id,s.version,a.approved_at FROM reel_script_versions s LEFT JOIN reel_script_approvals a ON a.deal_id=s.deal_id AND a.version=s.version'))
        value=dict(events=events,scripts=saved)
        (self.directory/(label+'.json')).write_text(json.dumps(value,indent=2))
        return value

    def run(self):
        emit(case=self.tag,stage='starting')
        for volume in (self.volume,self.pvolume):
            if docker('volume','ls','--filter','name=^'+volume+'$','-q'):
                raise RuntimeError('Synthetic volume already exists. Use a fresh --tag.')
        docker('volume','create',self.volume);docker('volume','create',self.pvolume)
        docker('run','-d','--name',self.provider,'--network',NETWORK,'--network-alias','provider',
            '--memory','256m','--cpus','1','--pids-limit','512',
            '-v',self.pvolume+':/persist','--entrypoint','python',IMAGE,'/audit/provider.py')
        docker('run','-d','--name',self.app,'--network',NETWORK,'--network-alias','app',
            '--memory','2560m','--memory-swap','2560m','--cpus',str(self.cpu),'--pids-limit','4096',
            '-e','CREATORS='+str(self.n),'-v',self.volume+':/persist',IMAGE)
        threads=[threading.Thread(target=self.monitor,daemon=True),threading.Thread(target=self.health_loop,daemon=True)]
        for t in threads:t.start()
        try:
            self.results['startup']=self.ready(limit=600)
            emit(case=self.tag,stage='startup_result',result=self.results['startup'])
            if not self.results['startup']['ok']: return
            docker('cp',self.app+':/persist/workspace/manifest.json',str(self.directory/'manifest.json'))
            self.rows=json.loads((self.directory/'manifest.json').read_text())
            self.phase='idle';time.sleep(60)
            self.phase='baseline'
            self.results['baseline_scripts']=[self.script(self.rows[i]) for i in (1,2)]
            self.phase='burst'
            # One viral Reel, plus a quiet Reel for every other creator. Each
            # delivery is an independent signed HTTP webhook, with 50 replays.
            events=[(self.rows[0],f'viral-{i}') for i in range(1000)]
            events+=[(row,f'quiet-{i}') for i,row in enumerate(self.rows[1:],1)]
            # Interleave quiet creators throughout the burst deterministically.
            import random
            random.Random(31).shuffle(events)
            events+= [(self.rows[0],f'viral-{i}') for i in range(50)]
            count=min(self.n,50 if self.n==500 else 20)
            emit(case=self.tag,stage='burst',webhooks=len(events),simultaneous_scripts=count)
            started=time.time()
            def post_one(event):
                if time.time()-started>240:
                    return dict(status='not_offered_after_240s',ids=[event[1]],seconds=0,at=time.time())
                return self.webhook([event])
            with ThreadPoolExecutor(max_workers=20) as wp, ThreadPoolExecutor(max_workers=count) as sp:
                sf=[sp.submit(self.script,row,i==0) for i,row in enumerate(self.rows[:count])]
                wf=[wp.submit(post_one,e) for e in events]
                self.results['webhooks']=[f.result() for f in as_completed(wf)]
                self.results['scripts']=[f.result() for f in as_completed(sf)]
            self.results['burst_seconds']=time.time()-started
            emit(case=self.tag,stage='burst_finished',seconds=self.results['burst_seconds'],
                 webhooks=dict(Counter(str(r['status']) for r in self.results['webhooks'])),
                 scripts=dict(Counter(str(r.get('status',r.get('exception'))) for r in self.results['scripts'])))
            self.phase='drain';time.sleep(45)
            self.results['ledger_before_restart']=ledger()
            self.phase='restart_setup'
            row=self.rows[-1]
            self.results['crash_enqueue']=self.webhook([(row,'crash-uncertain')]+[(row,f'recovery-{i}') for i in range(10)])
            deadline=time.time()+60;accepted=False
            while time.time()<deadline:
                if any(r['item']=='crash-uncertain' for r in ledger()):
                    accepted=True;break
                time.sleep(.2)
            self.results['crash_accepted_before_kill']=accepted
            self.phase='restart'
            docker('kill',self.app)
            self.results['before_restart']=self.snapshot('before_restart')
            docker('start',self.app)
            self.results['restart']=self.ready(limit=300)
            emit(case=self.tag,stage='restart',result=self.results['restart'])
            if self.results['restart']['ok']:
                # A stale sending lease becomes unknown after 120 seconds in
                # production. Wait for the real timeout rather than edit clocks.
                self.phase='recovery';time.sleep(130)
                self.results['replay_after_restart']=self.webhook([(row,'crash-uncertain'),(self.rows[0],'viral-0')])
                time.sleep(5)
                with self.session(self.rows[0]) as s:
                    response=s.get(ORIGIN+'/api/deal-workspace/'+self.rows[0]['deal']+'/reel',timeout=60)
                    self.results['saved_script_after_restart']=dict(status=response.status_code,
                        version=response.json().get('version'),approved=bool((response.json().get('script') or {}).get('approved_at')))
                self.phase='warm_idle';time.sleep(30)
            self.phase='shutdown'
            self.results['shutdown_at']=time.time()
            docker('kill',self.app,check=False)
            time.sleep(1)
            self.results['ledger_final']=ledger()
            self.results['final']=self.snapshot('final')
        except Exception as e:
            import traceback
            self.results['driver_error']=traceback.format_exc()
            emit(case=self.tag,stage='error',error=str(e))
        finally:
            self.stop.set()
            for t in threads:t.join(timeout=12)
            self.results.update(creators=self.n,limits=dict(memory_mib=2560,cpu=self.cpu,pids=4096),health=self.health)
            (self.directory/'app.log').write_text(docker('logs',self.app,check=False))
            # docker logs can put stderr on its own stream.
            p=subprocess.run(['docker','logs',self.app],capture_output=True,text=True)
            (self.directory/'app.log').write_text(p.stdout+'\n'+p.stderr)
            self.results['container_state']=json.loads(docker('inspect',self.app))[0]['State']
            self.results['resources']={}
            for phase in sorted({s['phase'] for s in self.samples}):
                rows=[s for s in self.samples if s['phase']==phase]
                self.results['resources'][phase]={key:stats([r[key] for r in rows if key in r]) for key in ('cores','raw_bytes','working_bytes','pids')}
            (self.directory/'results.json').write_text(json.dumps(self.results,indent=2))
            docker('rm','-f',self.app,self.provider,check=False)
            emit(case=self.tag,stage='finished',artifacts=str(self.directory))

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--creators',type=int,nargs='+',default=[20,100,500]);p.add_argument('--tag')
    p.add_argument('--cpus',type=float,default=1)
    args=p.parse_args()
    if not 0 < args.cpus <= 4:
        p.error('--cpus must be greater than zero and at most four')
    if args.tag and len(args.creators)!=1:
        p.error('--tag requires exactly one creator count')
    if not docker('network','ls','--filter','name=^'+NETWORK+'$','-q'):
        docker('network','create','--internal',NETWORK)
    if not docker('ps','-q','--filter','name=^jc-capacity-ingress$'):
        docker('run','-d','--name','jc-capacity-ingress','--network','bridge',
            '-p','127.0.0.1:18050:18050','-p','127.0.0.1:18051:18051',
            '--memory','192m','--cpus','1','--entrypoint','python',
            '-v',str(REPO/'deploy/capacity/proxy.py')+':/audit/proxy.py:ro',IMAGE,'/audit/proxy.py')
        docker('network','connect',NETWORK,'jc-capacity-ingress')
    for n in args.creators: Case(n,args.tag,cpu=args.cpus).run()

"""Run the unchanged gateway and workers against isolated network providers."""
import gc
import json
import os
import subprocess
import sys
import time
import socket
from pathlib import Path

import requests
from werkzeug.test import Client
from werkzeug.wrappers import Response
from replylane.beta import BetaGateway
from replylane.beta_accounts import create_creator
from replylane.meta import MetaClient
from replylane.script_ai import HostedScriptAssistant, ProviderFailure
from replylane.__main__ import serve_app
from common import config, ROOT, ORIGIN, brief, versions

# A second safety boundary in addition to Docker's internal network. Unexpected
# provider code must fail rather than reach a real service.
_connect = socket.socket.connect
def confined_connect(sock, address):
    if isinstance(address, tuple):
        host = str(address[0])
        if not (host.startswith('172.') or host.startswith('127.') or host in ('::1', 'provider')):
            raise RuntimeError('External network disabled in capacity audit')
    return _connect(sock, address)
socket.socket.connect = confined_connect

class SyntheticMeta(MetaClient):
    def __init__(self, settings):
        super().__init__(settings)
        self.base = 'http://provider:18051'
        self.http.trust_env = False
        self.inbox_http.trust_env = False

def transport(provider, key, prompt, timeout):
    with requests.Session() as http:
        http.trust_env = False
        r = http.post('http://provider:18051/ai', json=dict(provider=provider,prompt=prompt), timeout=timeout)
    if r.status_code != 200:
        raise ProviderFailure('upstream', retryable=True)
    return r.json()

def assistant():
    return HostedScriptAssistant(keys={'claude':'synthetic-claude-key','openai':'synthetic-openai-key'}, transport=transport)

def seed(n):
    g = BetaGateway(config(), start_worker=False, meta_factory=SyntheticMeta)
    manifest = []
    for i in range(n):
        with g.accounts.connect() as db:
            # Fixture insertion bypasses signup capacity only in this isolated DB.
            uid = create_creator(db, f'creator{i}@example.test', f'Creator {i}', g.accounts.dummy_hash, True, time.time())
        a = g.workspace_app(g.accounts.user(uid))
        store, meta = a.extensions['store'], a.extensions['meta']
        account, media = f'account{i}', f'media{i}'
        now = time.time()
        store.execute('INSERT INTO account(singleton,id,username,token,status,connected_at,subscribed) VALUES (1,?,?,?,\'connected\',?,1)',
                      (account,f'creator{i}',meta.encrypt('synthetic-access-token'),now))
        store.execute('INSERT INTO media VALUES (?,?,\'IMAGE\',\'\',\'\',?)',(media,'Synthetic Reel',now))
        store.execute('INSERT INTO rules(id,media_id,keywords,match_mode,message,link,active,activated_at,updated_at) VALUES (?,?,?,\'keywords\',?,?,1,?,?)',
                      ('rule',media,'["link"]','Your requested link','https://example.test/item',now-10,now-10))
        token = g.accounts.start_session(uid)
        c = Client(g, Response)
        c.set_cookie('jc_beta', token, domain='localhost')
        csrf = c.get('/api/session', base_url=ORIGIN).json['csrf']
        headers = {'X-CSRF-Token':csrf}
        def req(method, path, data=None):
            r = c.open(path, method=method, base_url=ORIGIN, headers=headers, json=data)
            if r.status_code != 200:
                raise RuntimeError(f'Fixture {path}: {r.status_code}: {r.json}')
            return r.json
        bs = a.extensions['brands'].store
        did, _ = bs.ingest('manual','workspace',f'message{i}','','Synthetic Contact','Example Campaign',
                           f'message{i}','Please create one paid Reel for Example Brand.',now)
        bs.execute("UPDATE deals SET stage='confirmed',brand='Example Brand',value='12000',user_edited=1 WHERE id=?",(did,))
        base = '/api/deal-workspace/' + did
        current = req('GET',base)
        req('POST',base+'/agreement', dict(version=current['agreement']['version'],deal_version=current['deal']['version'],
            plan_version=current['version'],message_id=current['latest_message']['id'],confirmed=True,
            terms={**current['agreement']['terms'],'brand':'Example Brand','value':'12000','deliverables':'One Reel',
                   'usage_rights':'Organic only.','payment_terms':'30 days after publication.'}))
        current = req('GET',base+'/reel')
        req('PUT',base+'/reel/brief',dict(brief=brief(i),reviewed=True,reel_confirmed=True,
            agreement_version=current['agreement']['version'],deal_version=current['deal']['version'],
            brief_version=0,message_id=current['latest_message']['id']))
        manifest.append(dict(uid=uid,account=account,media=media,deal=did,token=token,csrf=csrf,
                             workspace_cookie=c.get_cookie('jc_workspace',domain='localhost').value))
        # Seeding is not a concurrency benchmark. Release Flask route graphs so
        # fixture preparation does not impose an artificial memory requirement.
        g.apps.pop(uid)
        # Routing now holds an explicit account index. Fixture construction
        # releases that app too; runtime reloads every workspace normally.
        if hasattr(g,'routes'):
            g.routes.pop(account,None)
            store.commit_observer=None
        del c, a, req
        if i % 20 == 0:
            gc.collect()
            print(json.dumps(dict(stage='seed',completed=i+1,total=n)), flush=True)
    (ROOT/'manifest.json').write_text(json.dumps(manifest))
    print(json.dumps(dict(stage='seed_complete',total=n)), flush=True)

if __name__ == '__main__':
    n = int(os.environ['CREATORS'])
    if len(sys.argv)>1 and sys.argv[1]=='seed':
        seed(n)
        sys.exit(0)
    if not (ROOT/'manifest.json').exists():
        subprocess.run([sys.executable,__file__,'seed'],check=True)
    started = time.time()
    g = BetaGateway(config(), start_worker=True, meta_factory=SyntheticMeta)
    for a in [g.owner, *g.apps.values()]:
        a.extensions['reel_scripts'].assistant_factory = assistant
    from replylane.backups import start_backups
    start_backups(ROOT)
    (ROOT/'ready.json').write_text(json.dumps(dict(started=started,ready=time.time(),creators=n)))
    print(json.dumps(dict(stage='ready',creators=n,startup_seconds=time.time()-started)),flush=True)
    serve_app(g,'0.0.0.0',8040)

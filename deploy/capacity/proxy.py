"""Host ingress only, with fixed upstreams on the internal audit network."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading
import json
import time
import requests

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args): pass
    def forward(self):
        upstream='http://app:8040' if self.server.server_port==18050 else 'http://provider:18051'
        data=self.rfile.read(int(self.headers.get('Content-Length',0)))
        headers={k:v for k,v in self.headers.items() if k.lower() not in ('connection','content-length')}
        try:
            with requests.Session() as s:
                s.trust_env=False
                r=s.request(self.command,upstream+self.path,headers=headers,data=data,timeout=110,allow_redirects=False)
            self.send_response(r.status_code)
            for k,v in r.headers.items():
                if k.lower() not in ('connection','content-length','transfer-encoding','content-encoding'):
                    self.send_header(k,v)
            self.send_header('Content-Length',str(len(r.content)))
            self.end_headers();self.wfile.write(r.content)
        except (BrokenPipeError,ConnectionResetError) as exc:
            print(json.dumps(dict(at=time.time(),event='downstream_closed',kind=type(exc).__name__,port=self.server.server_port)),flush=True)
        except requests.RequestException as exc:
            print(json.dumps(dict(at=time.time(),event='upstream_error',kind=type(exc).__name__,port=self.server.server_port)),flush=True)
            self.send_error(502)
    do_GET=forward
    do_POST=forward
    do_PUT=forward

class IngressServer(ThreadingHTTPServer):
    # The workload opens up to 71 simultaneous connections. The standard
    # library default backlog of five is an artificial ingress constraint.
    request_queue_size=128
    daemon_threads=True

for port in (18050,18051):
    server=IngressServer(('0.0.0.0',port),Handler)
    threading.Thread(target=server.serve_forever,daemon=False).start()

"""Private OCR endpoint. No workspace mount, credentials, or internet access."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
import threading

LOCK = threading.Lock()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, status, data):
        body = json.dumps(data).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.reply(200 if self.path == '/healthz' else 404, {'status': 'ok'})

    def do_POST(self):
        self.connection.settimeout(10)
        if self.path not in ('/image', '/pdf'):
            self.reply(404, {'error': 'invalid'})
            return
        if not LOCK.acquire(blocking=False):
            self.reply(503, {'error': 'busy'})
            return
        process = None
        try:
            size = int(self.headers.get('Content-Length', '0'))
            if not 0 < size <= 6 * 1024**2:
                self.reply(413, {'error': 'invalid'})
                return
            raw = self.rfile.read(size)
            if len(raw) != size:
                raise ValueError()
            process = subprocess.Popen([sys.executable, str(Path(__file__).with_name('ocr_worker.py')),
                                        self.path[1:]], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                       stderr=subprocess.DEVNULL, start_new_session=True,
                                       env={'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8', 'HOME': '/tmp'})
            output, _ = process.communicate(raw, timeout=45)
            if process.returncode or len(output) > 100000:
                raise ValueError()
            result = json.loads(output)
            self.reply(200, result)
        except Exception:
            self.reply(503, {'error': 'unavailable'})
        finally:
            if process is not None and process.poll() is None:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait(timeout=3)
            # Clean up files left by a worker terminated before its finally block.
            for path in Path('/tmp').glob('ocr-*'):
                if path.is_dir() and not path.is_symlink():
                    shutil.rmtree(path)
            LOCK.release()


if __name__ == '__main__':
    host = os.getenv('OCR_HOST', '0.0.0.0')
    class Server(ThreadingHTTPServer):
        address_family = socket.AF_INET6 if ':' in host else socket.AF_INET
        def server_bind(self):
            if self.address_family == socket.AF_INET6:
                self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
            super().server_bind()
    Server((host, int(os.getenv('PORT', '8050'))), Handler).serve_forever()

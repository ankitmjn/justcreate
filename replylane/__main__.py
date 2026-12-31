import atexit
import os
import signal

from waitress import serve

from .config import Settings
from .beta import create_beta_app


def serve_app(app, host, port):
    # Invoice attachments allow 6 MiB plus multipart framing. Flask retains
    # its smaller default limit for every other request.
    return serve(app, host=host, port=port, threads=8,
                 max_request_body_size=8 * 1024 * 1024,
                 clear_untrusted_proxy_headers=True)


def main():
    os.umask(0o077)
    settings = Settings.from_env()
    host = os.getenv('HOST', '127.0.0.1')
    port = int(os.getenv('PORT', '8040'))
    if host not in ('127.0.0.1', 'localhost', '::1') and not settings.admin_password:
        raise SystemExit('Set ADMIN_PASSWORD before binding to a public network interface.')
    workers = os.getenv('APP_WORKERS_ENABLED', 'true')
    if workers not in ('true', 'false'):
        raise SystemExit('APP_WORKERS_ENABLED must be true or false.')
    app = create_beta_app(settings, start_worker=workers == 'true')
    atexit.register(app.stop)
    if workers == 'true':
        from .backups import start_backups
        backup_stop = start_backups(settings.data_dir)
        atexit.register(backup_stop.set)
    def shutdown(signum, frame):
        raise SystemExit(0)
    signal.signal(signal.SIGTERM, shutdown)
    print('JustCreate is running at ' + settings.base_url + ' (' + settings.mode + ')', flush=True)
    serve_app(app, host, port)


if __name__ == '__main__':
    main()

import os
import secrets
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse


def load_local_environment(path=Path('.env')):
    """Small literal env loader. Never execute or interpolate environment values."""
    if not path.is_file():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith('#') or '=' not in line:
            continue
        key, value = line.split('=', 1)
        value = value.strip()
        if len(value) > 1 and value[0] == value[-1] and value[0] in ('"', "'"):
            value = value[1:-1]
        os.environ.setdefault(key.strip(), value)


@dataclass
class Settings:
    mode: str = 'sandbox'
    data_dir: Path = Path('data')
    secret: str = ''
    admin_password: str = ''
    base_url: str = 'http://127.0.0.1:8040'
    meta_app_id: str = ''
    meta_app_secret: str = ''
    meta_config_id: str = ''
    meta_verify_token: str = ''
    meta_api_version: str = 'v27.0'
    meta_human_agent_approved_app_id: str = ''
    hourly_limit: int = 600
    reconcile_interval: int = 300
    healthcheck_host: str = ''
    push_subject: str = 'mailto:inkwell11.kola@icloud.com'

    def allows_host(self, host, path, method):
        expected = urlparse(self.base_url)
        allowed = {expected.netloc}
        if expected.hostname in ('localhost', '127.0.0.1'):
            allowed |= {'localhost:' + str(expected.port or 80), '127.0.0.1:' + str(expected.port or 80)}
        return host in allowed or bool(
            self.healthcheck_host == 'healthcheck.railway.app'
            and host == self.healthcheck_host and path == '/healthz' and method in ('GET', 'HEAD'))

    @property
    def live(self):
        return self.mode == 'live'

    @property
    def human_agent_approved(self):
        return bool(self.meta_app_id and self.meta_human_agent_approved_app_id == self.meta_app_id)

    @property
    def oauth_ready(self):
        return all((self.meta_app_id, self.meta_app_secret, self.meta_config_id,
                    self.meta_verify_token))

    @property
    def redirect_url(self):
        return self.base_url + '/auth/meta/callback'

    @classmethod
    def from_env(cls):
        load_local_environment()
        data = Path(os.getenv('DATA_DIR', './data')).resolve()
        data.mkdir(parents=True, exist_ok=True, mode=0o700)
        mode = os.getenv('APP_MODE', 'sandbox')
        if mode not in ('sandbox', 'live'):
            raise ValueError('APP_MODE must be sandbox or live.')
        secret = os.getenv('APP_SECRET', '')
        password = os.getenv('ADMIN_PASSWORD', '')
        base_url = os.getenv('APP_BASE_URL', 'http://127.0.0.1:8040').rstrip('/')
        healthcheck_host = os.getenv('APP_HEALTHCHECK_HOST', '')
        if healthcheck_host not in ('', 'healthcheck.railway.app'):
            raise ValueError('APP_HEALTHCHECK_HOST must be empty or healthcheck.railway.app.')
        parsed = urlparse(base_url)
        if not parsed.hostname or parsed.path or parsed.username or parsed.query or parsed.fragment:
            raise ValueError('APP_BASE_URL must be an origin with no path or credentials.')
        if mode == 'live':
            if len(secret) < 32 or len(password) < 14:
                raise ValueError('Live mode requires APP_SECRET (32+ characters) and ADMIN_PASSWORD (14+ characters).')
            if parsed.scheme != 'https':
                raise ValueError('Live mode requires an HTTPS APP_BASE_URL.')
        elif not password and parsed.hostname not in ('127.0.0.1', 'localhost', '::1'):
            raise ValueError('A hosted sandbox requires ADMIN_PASSWORD.')
        if not secret:
            key_path = data / '.sandbox-key'
            if not key_path.exists():
                fd = os.open(str(key_path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, 'w') as f:
                    f.write(secrets.token_urlsafe(48))
            secret = key_path.read_text().strip()
        return cls(
            mode=mode, data_dir=data, secret=secret, admin_password=password,
            base_url=base_url, healthcheck_host=healthcheck_host, meta_app_id=os.getenv('META_APP_ID', ''),
            push_subject=os.getenv('PUSH_VAPID_SUBJECT', 'mailto:inkwell11.kola@icloud.com').strip(),
            meta_app_secret=os.getenv('META_APP_SECRET', ''),
            meta_config_id=os.getenv('META_CONFIG_ID', ''),
            meta_verify_token=os.getenv('META_VERIFY_TOKEN', ''),
            meta_api_version=os.getenv('META_API_VERSION', 'v27.0'),
            meta_human_agent_approved_app_id=os.getenv('META_HUMAN_AGENT_APPROVED_APP_ID', '').strip(),
            hourly_limit=max(1, min(600, int(os.getenv('SEND_LIMIT_PER_HOUR', '600')))),
            reconcile_interval=max(60, int(os.getenv('RECONCILE_INTERVAL_SECONDS', '300'))),
        )

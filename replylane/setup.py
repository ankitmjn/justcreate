"""Owner managed Meta configuration for the private pilot."""
import base64
import hashlib
import json
import os
import re
import secrets
import tempfile

from cryptography.fernet import Fernet, InvalidToken


FIELDS = ('meta_app_id', 'meta_app_secret', 'meta_config_id', 'meta_verify_token')


def cipher(config):
    key = hashlib.sha256(('replylane:meta-setup:' + config.secret).encode()).digest()
    return Fernet(base64.urlsafe_b64encode(key))


def load_setup(config):
    if not config.live:
        return
    path = config.data_dir / 'meta-setup.enc'
    if not path.exists():
        return
    try:
        values = json.loads(cipher(config).decrypt(path.read_bytes()))
        if not isinstance(values, dict) or any(not isinstance(values.get(k), str) for k in FIELDS):
            raise ValueError()
    except (InvalidToken, ValueError, TypeError):
        raise ValueError('Saved Meta setup cannot be read. Restore the original APP_SECRET before starting.') from None
    # A complete saved configuration takes precedence, avoiding a mixed app identity.
    for key in FIELDS:
        setattr(config, key, values[key])


def save_setup(config, body):
    if not isinstance(body, dict):
        raise ValueError('Enter your Meta app details.')
    app_id = body.get('app_id', '')
    config_id = body.get('config_id', '')
    secret = body.get('app_secret', '')
    if not isinstance(app_id, str) or not re.fullmatch(r'[0-9]{3,40}', app_id):
        raise ValueError('Enter the numeric Meta app ID.')
    if not isinstance(config_id, str) or not re.fullmatch(r'[0-9]{3,40}', config_id):
        raise ValueError('Enter the numeric login configuration ID.')
    if not secret and app_id == config.meta_app_id:
        secret = config.meta_app_secret
    if not isinstance(secret, str) or not re.fullmatch(r'[a-fA-F0-9]{32}', secret):
        raise ValueError('Enter the 32 character Meta app secret from your app settings.')
    values = dict(meta_app_id=app_id, meta_config_id=config_id, meta_app_secret=secret,
                  meta_verify_token=config.meta_verify_token or secrets.token_urlsafe(32))
    encrypted = cipher(config).encrypt(json.dumps(values).encode())
    config.data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor, temporary = tempfile.mkstemp(prefix='.meta-setup-', dir=str(config.data_dir))
    try:
        with os.fdopen(descriptor, 'wb') as output:
            output.write(encrypted)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, config.data_dir / 'meta-setup.enc')
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    for key, value in values.items():
        setattr(config, key, value)

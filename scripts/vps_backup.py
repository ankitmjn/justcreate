"""Consistent daily SQLite backups, using the tested pilot snapshot routine."""
import json
import os
from pathlib import Path
import time

from pilot_maintenance import snapshot


if __name__ == '__main__':
    os.umask(0o077)
    directory = snapshot(Path(os.environ.get('DATA_DIR', '/app/data')),
                         Path(os.environ.get('APP_BACKUP_DIR', '/app/backups')), time.time())
    print(json.dumps({'backup': directory.name, 'status': 'ok'}))

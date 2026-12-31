"""Daily local snapshots on deployments with an explicitly configured directory."""
import logging
import os
from pathlib import Path
import threading
import time

LOG = logging.getLogger(__name__)


def start_backups(data_dir):
    destination = os.getenv('APP_BACKUP_DIR', '')
    stop = threading.Event()
    if not destination:
        return stop
    from scripts.pilot_maintenance import snapshot

    def run():
        # Leave startup and health checks free of backup I/O. The snapshot
        # routine skips an already completed day and locks against manual runs.
        if stop.wait(60):
            return
        while not stop.is_set():
            try:
                snapshot(Path(data_dir), Path(destination), time.time())
            except Exception as exc:
                LOG.error('Daily snapshot failed (%s); previous backups retained.', type(exc).__name__)
            stop.wait(3600)

    threading.Thread(target=run, name='replylane-backups', daemon=True).start()
    return stop

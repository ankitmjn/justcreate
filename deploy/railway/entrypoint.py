"""Initialize one dedicated persistent mount, then drop all root privileges."""
import os
from pathlib import Path
import stat
import sys


def prepare(root=Path('/persist'), uid=10001, gid=10001):
    if root.is_symlink():
        raise RuntimeError('Persistent mount must not be a symlink')
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    for name in ('workspace', 'backups'):
        path = root / name
        if path.is_symlink():
            raise RuntimeError('Persistent directories must not be symlinks')
        path.mkdir(mode=0o700, exist_ok=True)
    # Reject linked or special entries before changing any ownership. Only this
    # app's dedicated volume is traversed, never arbitrary environment paths.
    paths = [root, *root.rglob('*')]
    for path in paths:
        info = path.lstat()
        if not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
            raise RuntimeError('Persistent storage contains an unsupported entry')
    for path in paths:
        info = path.lstat()
        if (info.st_uid, info.st_gid) != (uid, gid):
            os.chown(path, uid, gid, follow_symlinks=False)
    for path in (root, root / 'workspace', root / 'backups'):
        path.chmod(0o700)


def main():
    if os.getenv('DATA_DIR') != '/persist/workspace' or os.getenv('APP_BACKUP_DIR') != '/persist/backups':
        raise SystemExit('Railway requires workspace and backups under the dedicated /persist mount.')
    if os.getenv('ENQUIRY_AI_PROVIDER') != 'haiku':
        raise SystemExit('This deployment profile requires the hosted Haiku enquiry assistant.')
    if os.getuid() == 0:
        prepare()
        os.setgroups([])
        os.setgid(10001)
        os.setuid(10001)
    if os.getuid() != 10001 or os.getgid() != 10001:
        raise SystemExit('The app must run as its dedicated user.')
    os.umask(0o077)
    command = sys.argv[1:] or ['python', '-m', 'replylane']
    os.execvp(command[0], command)


if __name__ == '__main__':
    main()

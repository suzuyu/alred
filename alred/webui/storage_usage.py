"""Read-only bounded accounting; never follows symlinks or deletes files."""
import os
from pathlib import Path
import stat


def measure(roots, state, limit=1000000):
    totals = {key: dict(bytes=0, allocated_bytes=0, files=0) for key in
              ('operations', 'archives', 'collections', 'config_git', 'download_zip', 'read_cache', 'web_management', 'project_other')}
    seen, warnings, examined = set(), [], 0
    for base, web in [(Path(p), False) for p in roots] + [(Path(state), True)]:
        if base.is_symlink() or any(p.is_symlink() for p in base.parents):
            warnings.append('symlink の保存領域を計測から除外しました。')
            continue
        def error(_):
            warnings.append('読み取れない保存領域があります。')
        for folder, dirs, names in os.walk(base, followlinks=False, onerror=error):
            dirs[:] = [d for d in dirs if not (Path(folder) / d).is_symlink()]
            for name in names:
                examined += 1
                if examined > limit:
                    return dict(categories=totals, complete=False, warnings=['計測件数の上限です。表示は部分集計です。'])
                path = Path(folder) / name
                try:
                    info = path.lstat()
                except OSError:
                    error(None)
                    continue
                identity = (info.st_dev, info.st_ino)
                if not stat.S_ISREG(info.st_mode) or identity in seen:
                    continue
                seen.add(identity)
                parts = path.relative_to(base).parts
                key = ('read_cache' if '.read-cache' in parts else
                       'config_git' if 'config-git' in parts else
                       'download_zip' if name in {'result.zip', 'hosts.zip'} else
                       'collections' if 'collections' in parts else
                       'archives' if 'operations' in parts and 'archive' in parts else
                       'operations' if 'operations' in parts else
                       'web_management' if web else 'project_other')
                totals[key]['bytes'] += info.st_size
                totals[key]['allocated_bytes'] += info.st_blocks * 512
                totals[key]['files'] += 1
    return dict(categories=totals, complete=not warnings, warnings=sorted(set(warnings)))

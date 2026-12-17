"""Download verified wheels from official PyPI, then install locally."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import urllib.request

target = Path(__file__).resolve().parents[1] / 'runtime-packages'
target.mkdir(exist_ok=True)
for package in ('playwright', 'pyee', 'greenlet', 'typing_extensions'):
    with urllib.request.urlopen(f'https://pypi.org/pypi/{package}/json', timeout=30) as r:
        meta = json.load(r)
    tags = (f'cp{sys.version_info.major}{sys.version_info.minor}', 'py3-none-any')
    candidates = [x for x in meta['urls'] if x['filename'].endswith('.whl') and
                  ('win_amd64' in x['filename'] or 'none-any' in x['filename']) and
                  any(t in x['filename'] for t in (*tags, 'py3-none-win'))]
    wheel = candidates[0]
    with urllib.request.urlopen(wheel['url'], timeout=90) as r:
        data = r.read()
    assert hashlib.sha256(data).hexdigest() == wheel['digests']['sha256']
    (target / wheel['filename']).write_bytes(data)
    print(wheel['filename'], flush=True)
subprocess.run([sys.executable, '-m', 'pip', 'install', '--no-index', '--find-links', str(target), 'playwright'], check=True)

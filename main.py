"""Pterodactyl entry point: python main.py (allocated SERVER_PORT)."""
import os
from pathlib import Path
import shutil
import sys
import hashlib
import subprocess

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)
os.environ.setdefault('PYTHONUNBUFFERED', '1')

if __name__ == '__main__':
    # Pterodactyl's /tmp can be a small tmpfs even with plenty of allocated disk.
    # Keep pip extraction and application temporary files on the persistent disk.
    temporary = ROOT / '.install-tmp'
    temporary.mkdir(exist_ok=True)
    for variable in ('TMPDIR', 'TEMP', 'TMP'):
        os.environ[variable] = str(temporary)
    if sys.platform != 'win32' and os.environ.get('CAPTION_INSTALL_DEPS', '1') == '1':
        local_site = ROOT / '.local' / 'lib' / f'python{sys.version_info.major}.{sys.version_info.minor}' / 'site-packages'
        sys.path.insert(0, str(local_site))
        stamp = ROOT / '.dependencies-installed'
        fingerprint = hashlib.sha256((ROOT / 'requirements.lock.txt').read_bytes()+sys.version.encode()).hexdigest()
        if not stamp.exists() or stamp.read_text().strip() != fingerprint:
            print('Installing dependencies using persistent storage for temporary files...', flush=True)
            print(f'Available installation disk: {shutil.disk_usage(ROOT).free // (1024**2)} MiB', flush=True)
            subprocess.run([sys.executable, '-m', 'pip', 'install', '--disable-pip-version-check',
                            '--no-cache-dir', '--upgrade', '--prefix', str(ROOT / '.local'),
                            '-r', str(ROOT / 'requirements.txt')], check=True)
            stamp.write_text(fingerprint, encoding='utf-8')
    for variable, binary in [('CAPTION_FFMPEG', 'ffmpeg'), ('CAPTION_FFPROBE', 'ffprobe')]:
        if not shutil.which(os.environ.get(variable, binary)):
            raise SystemExit(f'{binary} is missing. Select the Python 3.12 yolks image with FFmpeg.')
    from server import app, STORAGE
    from caption_core import _font
    _font('DejaVu Sans Bold', 32)
    _font('Rubik Black', 32)
    import uvicorn
    port = int(os.environ.get('SERVER_PORT', os.environ.get('PORT', '8765')))
    if os.environ.get('CAPTION_INITIAL_CHECK', '1') == '1':
        from bootstrap_check import run_check
        try:
            run_check()
        except Exception as exc:
            print(f'Installation check failed: {exc}', flush=True)
            print('The editor will start. Check recognition/export before using your own videos.', flush=True)
    print(f'Caption Studio ready on port {port}. Login: admin.', flush=True)
    if not os.environ.get('CAPTION_PASSWORD'):
        print(f'Open {STORAGE / ".access-password"} in the panel Files tab to view your site password.', flush=True)
    uvicorn.run(app, host=os.environ.get('CAPTION_BIND', '0.0.0.0'), port=port,
                proxy_headers=False, access_log=False)

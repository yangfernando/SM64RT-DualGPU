"""Stage the pinned host and a private Windows toolchain. Python 3.14+ for zstd."""
import concurrent.futures
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
CACHE = ROOT / 'build/host-pkgs'
SDK = ROOT / 'build/host-sdk'
HOST = ROOT / 'build/host-src'
REVISION = '20e618b75ae4a6810bd92ac6a937cb167517aac5'
SDL = 'SDL2-devel-2.30.11-mingw.tar.gz'


def obtain(spec):
    url, expected = spec
    path = CACHE / url.rsplit('/', 1)[1]
    if not path.exists():
        subprocess.run(['curl.exe', '-fsSL', '--retry', '2', '-o', path, url], check=True)
    with path.open('rb') as f:
        if hashlib.file_digest(f, 'sha256').hexdigest() != expected:
            raise ValueError(f'Checksum mismatch: {path}')
    return path


def install(path):
    with tarfile.open(path) as src:
        for member in src:
            if not (member.isfile() or member.islnk()):
                continue
            if path.name == SDL:
                prefix = 'SDL2-2.30.11/x86_64-w64-mingw32/'
                if not member.name.startswith(prefix):
                    continue
                member.name = 'ucrt64/' + member.name[len(prefix):]
            if member.name.startswith(('usr/bin/', 'usr/lib/', 'ucrt64/')):
                if member.islnk():
                    target = (SDK / member.linkname).resolve()
                    if not target.is_relative_to(SDK):
                        raise ValueError(member.name)
                    dest = SDK / tarfile.data_filter(member, SDK).name
                    if not dest.exists():
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copyfile(target, dest)
                else:
                    src.extract(member, SDK, filter='data')


def main(rom):
    if not HOST.exists():
        subprocess.run(['git', '-c', 'core.autocrlf=false', 'clone', '--no-checkout',
                        'https://github.com/DarioSamo/sm64rt.git', HOST], check=True)
        subprocess.run(['git', '-C', HOST, 'checkout', '--detach', REVISION], check=True)
    if subprocess.check_output(['git', '-C', HOST, 'rev-parse', 'HEAD'], text=True).strip() != REVISION:
        raise ValueError('Wrong host revision')
    expected = (HOST / 'sm64.us.sha1').read_text().split()[0]
    dest = HOST / 'baserom.us.z64'
    for f in [rom, dest] if dest.exists() else [rom]:
        if hashlib.sha1(f.read_bytes()).hexdigest() != expected:
            raise ValueError(f'Wrong US input: {f}')
    if not dest.exists():
        shutil.copyfile(rom, dest)
    CACHE.mkdir(parents=True, exist_ok=True)
    packages = json.loads((HERE / 'packages.json').read_text())
    specs = [('https://repo.msys2.org/' + p['repo'] + '/' + p['file'], p['sha256'])
             for p in packages.values()]
    specs.append(('https://www.libsdl.org/release/' + SDL,
                  '0590db0a47b564aab92499ed03eaa75db9aee17c371080caa3b05df9d49d9ff9'))
    with concurrent.futures.ThreadPoolExecutor(6) as pool:
        for path in pool.map(obtain, specs):
            install(path)
    for name in ['tmp', 'etc', 'home', 'dev']:
        (SDK / name).mkdir(exist_ok=True)
    shutil.copyfile(sys.executable, SDK / 'usr/bin/python3.exe')
    print(REVISION, SDK)


if __name__ == '__main__':
    main(Path(sys.argv[1]))

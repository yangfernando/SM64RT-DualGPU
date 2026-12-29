"""Build a local source snapshot from an explicit list. Never push or reuse Git history."""
import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import posixpath
import re
import subprocess
from urllib.parse import unquote
import zipfile

ROOT = Path(__file__).resolve().parents[2]
LIST = 'tools/dev/release-files.txt'
NAME = 'sm64rt-mgpu'
TOP = {'.gitattributes', '.gitignore', 'LICENSE', 'Makefile', 'README.md',
       'README_CN.md', 'START-HERE.md', 'START-WINDOWS.cmd', 'THIRD_PARTY.md', 'RELEASE_NOTES.md'}
SOURCES = ('src/renderer/', 'src/mgpu_pt_core/', 'tests/', 'tools/dev/',
           'tools/host/', 'tools/phase0/', 'tools/phase1/', 'tools/validation/')
SENSITIVE = re.compile(
    r'-----BEGIN [A-Z ]*PRIVATE KEY-----|github_pat_[\w]{20,}|gh[pousr]_[\w]{20,}|'
    r'sk-(?:proj-)?[\w-]{25,}|AKIA[A-Z0-9]{16}|https?://[^/\s]+@|'
    r'[A-Z]:[\\/]+Users[\\/]+|/(?:home|Users)/[\w.-]+/|'
    r'(?:password|api[_-]?key|access[_-]?token)\s*[:=]\s*["\x27][^\s"\x27]{8,}', re.I)


def allowed(name):
    if name in TOP or name in (LIST, 'src/renderer/shaders/path_gi.hlsli',
                                'src/renderer/shaders/material_pt.hlsli'):
        return True
    if not re.fullmatch(r'[\w.-]+(?:/[\w.-]+)+', name):
        return False
    if any(p.startswith('.') or p.endswith('.') for p in name.split('/')):
        return False
    path = PurePosixPath(name)
    if name.startswith('docs/'):
        return path.suffix == '.md' or name == 'docs/renderer.lock.json'
    if name.startswith('reports/'):
        return path.suffix in {'.md', '.svg'} or name in {
            'reports/data/uncapped-4k-gi8.json', 'reports/data/path-gi.json'}
    return name.startswith(SOURCES) and path.suffix in {'.cpp', '.h', '.py', '.cmd', '.mk', '.json'}


def read_file(root, name):
    if not allowed(name):
        raise ValueError(f'Unapproved path: {name}')
    path = root / name
    if path.resolve(strict=True) != path or not path.is_file() or path.stat().st_size > 2**21:
        raise ValueError(f'Unexpected file or link: {name}')
    data = path.read_bytes()
    text = data.decode('utf-8')
    if '\0' in text or SENSITIVE.search(text):
        raise ValueError(f'Binary data or possible private information in {name}')
    if name.endswith('.json'):
        json.loads(text)
    if name.endswith('.svg') and re.search(r'<(?:script|image)\b|data:|(?:xlink:)?href=', text, re.I):
        raise ValueError(f'Review SVG contents: {name}')
    data = data.replace(b'\r\n', b'\n')
    return data.replace(b'\n', b'\r\n') if name.endswith('.cmd') else data


def collect(root):
    names = read_file(root, LIST).decode().splitlines()
    if names != sorted(set(names)) or len({n.casefold() for n in names}) != len(names):
        raise ValueError('List must be sorted and unique')
    if not TOP.union({LIST, 'tools/dev/release.py'}).issubset(names):
        raise ValueError('Incomplete release list')
    files = {name: read_file(root, name) for name in names}
    for name, data in files.items():
        if not name.endswith('.md'):
            continue
        for link in re.findall(r'\]\(([^)]+)\)', data.decode()):
            if link.startswith(('https://', 'http://', '#')):
                continue
            target = posixpath.normpath(posixpath.join(posixpath.dirname(name), unquote(link.split('#')[0])))
            if target not in files and not any(p.startswith(target + '/') for p in files):
                raise ValueError(f'Missing local link in {name}: {link}')
    return files


def git(repo, *args):
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
    env.update(GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT='0')
    return subprocess.check_output(['git', '-c', 'core.autocrlf=false', *args], cwd=repo, env=env)


def snapshot(out, files):
    out.mkdir(parents=True, exist_ok=False)
    repo = out / NAME
    repo.mkdir()
    git(repo, 'init', '-q', '--template=', '-b', 'main')
    if not (repo / '.git').is_dir() or Path(git(repo, 'rev-parse', '--show-toplevel').decode().strip()) != repo:
        raise ValueError('Expected an independent repository')
    hashes = {}
    for name, data in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        hashes[name] = hashlib.sha256(data).hexdigest()
    git(repo, 'add', '--', *files)
    git(repo, '-c', 'user.name=SM64RT MGPU Snapshot', '-c', 'user.email=snapshot@example.invalid',
        'commit', '-qm', 'Snapshot dual-GPU GI renderer, host tools and benchmark reports')
    commit = git(repo, 'rev-parse', 'HEAD').decode().strip()
    if (git(repo, 'remote') or git(repo, 'status', '--porcelain') or
            git(repo, 'rev-list', '--all', '--count').strip() != b'1' or
            set(git(repo, 'ls-tree', '-rz', '--name-only', 'HEAD').decode().split('\0')[:-1]) != set(files)):
        raise ValueError('Unexpected Git snapshot contents')
    git(repo, 'fsck', '--full')
    bundle = out / (NAME + '.bundle')
    git(repo, 'bundle', 'create', str(bundle), 'refs/heads/main', 'HEAD')
    git(repo, 'bundle', 'verify', str(bundle))
    archive = out / (NAME + '-source.zip')
    with zipfile.ZipFile(archive, 'x', compression=zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items():
            z.writestr(NAME + '/' + name, data)
    with zipfile.ZipFile(archive) as z:
        if len(z.namelist()) != len(files) or any(z.read(NAME + '/' + n) != b for n, b in files.items()):
            raise ValueError('ZIP mismatch')
    manifest = out / 'manifest.json'
    manifest.write_text(json.dumps({'branch': 'main', 'commit': commit, 'files_sha256': hashes},
                                   indent=2, ensure_ascii=False) + '\n', encoding='utf-8', newline='\n')
    (out / 'SHA256SUMS.txt').write_text(''.join(
        f'{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.name}\n' for p in (archive, bundle, manifest)),
        encoding='ascii', newline='\n')
    print(commit, out)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--check', action='store_true')
    mode.add_argument('--output', help='New directory name under build/')
    args = parser.parse_args()
    files = collect(ROOT)
    print(f'Checked {len(files)} source files')
    if args.output is not None:
        out = ROOT / 'build' / args.output
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]*', args.output) or out.resolve() != out:
            parser.error('Choose a simple new folder name under build/')
        snapshot(out, files)


if __name__ == '__main__':
    main()

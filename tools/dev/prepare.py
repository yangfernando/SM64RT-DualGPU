"""Generate and verify an isolated RT64 experiment without touching the upstream tree."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[2]
BUILD = ROOT / 'build'
POINTER = BUILD / 'dev-path.txt'
MATERIAL_POINTER = BUILD / 'material-dev-path.txt'
sys.path.insert(0, str(ROOT))
from tools.phase0 import source
from src.renderer import patch_rt64


def digest(path):
    value = hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            value.update(chunk)
    return value.hexdigest()


def tracked(lock):
    for sub in ['', *(item['path'] for item in lock['submodules'])]:
        repo = source.SRC / sub
        for line in source.git(repo, 'ls-files', '-z', '--stage', '--eol').split('\0'):
            if not line or line.startswith('160000 '):
                continue
            meta, eol, name = line.split('\t', 2)
            rel = Path(sub) / name
            if rel.parts[0] not in ('src', 'LICENSE', 'README.md'):
                continue
            if not meta.startswith('100') or (repo / name).is_symlink():
                raise ValueError(f'Unsupported entry {rel}')
            # Match the Linux checkout for native text, retaining explicit eol=crlf.
            yield rel, eol.split()[:2] == ['i/lf', 'w/crlf'] and 'eol=crlf' not in eol


def revision(lock, files):
    return hashlib.sha256(json.dumps([lock, files], sort_keys=True).encode()).hexdigest()


def verify(folder=None):
    if folder is None:
        folder = ROOT / POINTER.read_text().strip()
    folder = folder.resolve()
    if folder.parent != BUILD.resolve() or not folder.name.startswith('rt64-'):
        raise ValueError('Unexpected dev directory')
    info = json.loads((folder / 'build-info.json').read_text())
    sha = revision(info['lock'], info['files'])
    if (sha != info['revision'] or folder.name != 'rt64-' + sha[:16] or
            info['lock'] != json.loads(source.LOCK.read_text())):
        raise ValueError('Build identity mismatch')
    for name, expected in info['files'].items():
        path = (folder / name).resolve()
        if not path.is_relative_to(folder) or digest(path) != expected:
            raise ValueError(f'Modified source {name}')
    return folder, info


def material_build():
    """Prefer a dedicated build only when explicitly using material PT."""
    pointer = MATERIAL_POINTER if MATERIAL_POINTER.is_file() else POINTER
    tree, info = verify(ROOT / pointer.read_text().strip())
    dll = tree / 'bin/Release/rt64lib.dll'
    if not dll.is_file() or dll.resolve()!=dll or b'SM64RT_MATERIAL_PT_V1' not in dll.read_bytes():
        raise ValueError(f'Build the material PT renderer in {tree} before using --material-pt')
    return tree, info


def prepare():
    lock = source.inventory(source.SRC)
    if lock != json.loads(source.LOCK.read_text()):
        raise ValueError('Wrong upstream revision')
    BUILD.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=BUILD) as tmp:
        stage = Path(tmp) / 'stage'
        entries = list(tracked(lock))
        if len({p.as_posix().casefold() for p, _ in entries}) != len(entries):
            raise ValueError('Case collision on Windows')
        for rel, normalize in entries:
            (stage / rel).parent.mkdir(parents=True, exist_ok=True)
            if normalize:
                (stage / rel).write_bytes((source.SRC / rel).read_bytes().replace(b'\r\n', b'\n'))
            else:
                shutil.copyfile(source.SRC / rel, stage / rel)
        patch_rt64.apply(stage / 'src')
        files = {p.relative_to(stage).as_posix(): digest(p) for p in sorted(stage.rglob('*')) if p.is_file()}
        sha = revision(lock, files)
        info = dict(lock=lock, revision=sha, files=files)
        (stage / 'build-info.json').write_text(json.dumps(info, indent=2))
        dest = BUILD / ('rt64-' + sha[:16])
        if dest.exists():
            verify(dest)
        else:
            stage.rename(dest)
        pointer = Path(tmp) / POINTER.name
        pointer.write_text(dest.relative_to(ROOT).as_posix() + '\n')
        pointer.replace(POINTER)
    return dest, info


def package(folder, info):
    # Allowlist only. Never copy .git, local profiles, builds, logs or measurements.
    entries = [folder / p for p in info['files']]
    entries.extend([folder / 'build-info.json', POINTER, source.LOCK])
    for pattern in ('tests/transfer_test.cpp', 'tools/dev/*.py', 'tools/dev/*.cmd', 'tools/phase0/*.py',
                    'tools/phase0/inventory.cmd', 'tools/phase0/dxr_inventory.cpp', 'tools/phase0/render_address.h',
                    'tools/phase1/*.cmd', 'tools/phase1/*.cpp', 'tools/phase1/*.h', 'tools/validation/*.py',
                    'src/mgpu_pt_core/*.h', 'src/renderer/*.py','src/renderer/*.h',
                    'src/renderer/shaders/*.py', 'src/renderer/shaders/*.hlsli', 'docs/*.md', 'docs/archive/*.md', 'reports/phase0.md', 'reports/renderer-*.md',
                    'tools/phase0/build-renderer.cmd', 'tests/fixture.json', 'README.md'):
        entries.extend(sorted(ROOT.glob(pattern)))
    path = BUILD / 'windows-kit.zip'
    with tempfile.TemporaryDirectory(dir=BUILD) as tmp:
        staging = Path(tmp) / path.name
        with zipfile.ZipFile(staging, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=2) as z:
            for p in entries:
                if p.resolve() != p or not p.is_relative_to(ROOT):
                    raise ValueError(f'Unsafe archive entry {p}')
                z.write(p, p.relative_to(ROOT).as_posix())
        with zipfile.ZipFile(staging) as z:
            if z.testzip() is not None:
                raise ValueError('Archive CRC failed')
        staging.replace(path)
    (BUILD / 'windows-kit.sha256').write_text(digest(path) + '  windows-kit.zip\n')
    print(path, path.stat().st_size, 'bytes')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--verify', action='store_true', help='check already prepared source without Git')
    parser.add_argument('--package', action='store_true')
    parser.add_argument('--material-slot', action='store_true',
                        help='prepare a separate material PT tree without switching the default renderer')
    args = parser.parse_args()
    if args.material_slot:
        if args.package:
            parser.error('--material-slot cannot replace the default renderer in a distribution')
        POINTER = MATERIAL_POINTER
    folder, info = verify() if args.verify else prepare()
    print(folder, len(info['files']), 'files', info['revision'])
    if args.package:
        package(folder, info)

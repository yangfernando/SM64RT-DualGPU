"""Export a clean development handoff. No local Git settings, refs or working indexes."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from tools.dev.prepare import BUILD, digest, prepare
from tools.phase0 import source
from tools.dev import release


def snapshot_pack(repo, commit, dest):
    """Include just the specified commit and its trees/blobs. Gitlinks are packed separately."""
    if source.git(repo, 'rev-parse', 'HEAD') != commit:
        raise ValueError(f'Unexpected revision at {repo}')
    objects = {commit, source.git(repo, 'rev-parse', 'HEAD^{tree}')}
    for entry in source.git(repo, 'ls-tree', '-r', '-t', '-z', 'HEAD').split('\0'):
        if not entry:
            continue
        meta, name = entry.split('\t', 1)
        mode, kind, oid = meta.split()
        if kind == 'commit':
            continue
        if mode not in ('100644', '100755', '040000'):
            raise ValueError(f'Unsupported entry {name}')
        objects.add(oid)
    with dest.open('xb') as f:
        subprocess.run(['git', '-C', str(repo), 'pack-objects', '--stdout', '--quiet', '--threads=2'],
                       input=('\n'.join(sorted(objects))+'\n').encode('ascii'), stdout=f, check=True)


def project_files():
    # Keep the project subset complete even when host sources or reports change.
    for name in release.collect(ROOT):
        yield Path(name)


def export():
    _, info = prepare()
    lock = info['lock']
    name = 'sm64rt-mgpu'
    target = BUILD / 'sm64rt-windows-dev.zip'
    with tempfile.TemporaryDirectory(dir=BUILD) as tmp:
        stage = Path(tmp) / name
        entries = list(project_files())
        for rel in entries:
            (stage/rel).parent.mkdir(exist_ok=True, parents=True)
            shutil.copyfile(ROOT/rel, stage/rel)
        # A new baseline in a disposable repository. Never edit the user's index.
        git = source.git
        git(stage, 'init', '-q', '-b', 'main')
        git(stage, 'config', 'core.autocrlf', 'false')
        git(stage, 'add', '--', '.')
        git(stage, '-c', 'user.name=Codex Handoff', '-c', 'user.email=handoff@example.invalid',
            '-c', 'commit.gpgSign=false', 'commit', '-qm', 'Snapshot RT64 dual GPU experiments for Windows development')
        offline = stage/'build/offline'
        offline.mkdir(parents=True)
        git(stage, 'bundle', 'create', str(offline/'project.bundle'), 'main')
        payload = [offline/'project.bundle']
        for module in [{'path':'', 'commit':lock['commit']}, *lock['submodules']]:
            pack = offline/(module['commit']+'.pack')
            snapshot_pack(source.SRC/module['path'], module['commit'], pack)
            payload.append(pack)
            print('Packed', module['commit'][:12], pack.stat().st_size, flush=True)
        for path in sorted((ROOT/'runs/synthetic').glob('*')):
            if path.name in ('manifest.json','report.json') or path.name in [
                    f'{gpu}{i}.csv' for gpu in 'AB' for i in range(1,4)]:
                if path.resolve() != path:
                    raise ValueError('Unexpected fixture symlink')
                rel = path.relative_to(ROOT)
                (stage/rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, stage/rel)
                entries.append(rel)
        if json.loads((stage/'runs/synthetic/manifest.json').read_text())['kind'] != 'synthetic':
            raise ValueError('Unexpected fixture')
        manifest = dict(format=1, baseline=git(stage,'rev-parse','HEAD'), renderer=info['revision'],
                        payload={p.name:digest(p) for p in payload},
                        project={p.as_posix():digest(stage/p) for p in entries})
        index = offline/'manifest.json'
        index.write_text(json.dumps(manifest, indent=2)+'\n',encoding='utf-8')
        archive = Path(tmp)/target.name
        with zipfile.ZipFile(archive,'w',compression=zipfile.ZIP_DEFLATED) as z:
            for path in entries:
                z.write(stage/path,(Path(name)/path).as_posix())
            for path in [*payload,index]:
                z.write(path,path.relative_to(tmp).as_posix(),compress_type=zipfile.ZIP_STORED)
        with zipfile.ZipFile(archive) as z:
            if z.testzip() is not None:
                raise ValueError('Bad archive CRC')
        archive.replace(target)
    target.with_suffix('.sha256').write_text(f'{digest(target)}  {target.name}\n')
    print(target, target.stat().st_size, 'bytes', 'baseline', manifest['baseline'])


if __name__ == '__main__':
    export()

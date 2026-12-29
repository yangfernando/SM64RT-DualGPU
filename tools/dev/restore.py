"""Restore a migration archive offline. Existing source and worktree edits are never replaced."""
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from tools.dev.prepare import BUILD, digest, prepare
from tools.phase0 import source

OFFLINE = BUILD/'offline'
git = source.git


def checked(base, name, sha):
    path = (base/name).resolve(strict=True)
    if not path.is_relative_to(base.resolve()) or digest(path) != sha:
        raise ValueError(f'File changed or damaged: {name}')
    return path


def unpack(repo, commit, pack):
    git(repo, 'init', '-q', '-b', 'main')
    git(repo, 'config', 'core.autocrlf', 'false')
    git(repo, 'config', 'core.longpaths', 'true')
    # Pack contains no ancestry. Mark the documented boundary before traversal.
    (repo/'.git/shallow').write_bytes((commit+'\n').encode('ascii'))
    with pack.open('rb') as f:
        subprocess.run(['git','-C',str(repo),'index-pack','--stdin'], stdin=f,
                       stdout=subprocess.DEVNULL, check=True)
    git(repo, 'checkout', '--quiet', '--detach', commit)
    git(repo, 'fsck', '--connectivity-only', '--no-dangling')


def restore():
    manifest = json.loads((OFFLINE/'manifest.json').read_text(encoding='utf-8'))
    if manifest['format'] != 1:
        raise ValueError('Unknown handoff version')
    lock = json.loads(source.LOCK.read_text(encoding='utf-8'))
    modules = [{'path':'','commit':lock['commit']}, *lock['submodules']]
    for mod in modules:
        if not re.fullmatch('[a-f0-9]{40}', mod['commit']):
            raise ValueError('Invalid commit ID')
    new_project = not (ROOT/'.git').exists()
    new_source = not source.SRC.exists()
    if new_project:
        for name, sha in manifest['project'].items():
            checked(ROOT, name, sha)
    if not new_source and source.inventory(source.SRC) != lock:
        raise ValueError('Existing renderer differs from pinned source')
    with tempfile.TemporaryDirectory(dir=BUILD) as tmp:
        root = Path(tmp)
        if new_project:
            bundle = checked(OFFLINE,'project.bundle',manifest['payload']['project.bundle'])
            project = root/'project'
            git(root,'clone','-q','--no-checkout','--branch','main',str(bundle),str(project))
            if git(project,'rev-parse','HEAD') != manifest['baseline']:
                raise ValueError('Project baseline mismatch')
            git(project,'config','core.autocrlf','false')
            git(project,'remote','remove','origin')
            git(project,'read-tree','HEAD')
        if new_source:
            pristine = root/'rt'
            pristine.mkdir()
            for mod in modules:
                repo = (pristine/mod['path']).resolve()
                if not repo.is_relative_to(pristine) or (repo/'.git').exists():
                    raise ValueError('Unexpected submodule location')
                repo.mkdir(exist_ok=True,parents=True)
                name = mod['commit']+'.pack'
                unpack(repo, mod['commit'], checked(OFFLINE,name,manifest['payload'][name]))
            for mod in modules:
                repo = pristine/mod['path']
                if (repo/'.gitmodules').is_file():
                    git(repo,'submodule','--quiet','init')
            if source.inventory(pristine) != lock:
                raise ValueError('Restored dependencies differ from lockfile')
            pristine.rename(source.SRC)
        if new_project:
            (project/'.git').rename(ROOT/'.git')
    folder, info = prepare()
    if info['revision'] != manifest['renderer']:
        if new_project:
            raise ValueError('Initial generated source differs from the Linux build')
        print('Current edits changed the generated build identity.')
    print('Project',git(ROOT,'rev-parse','--short','HEAD'))
    print('Renderer',info['revision'],folder)
    print('Offline restore complete. Windows compilation and GPU validation are separate steps.')


if __name__ == '__main__':
    try:
        restore()
    except (OSError,ValueError,KeyError,subprocess.CalledProcessError) as e:
        sys.exit(f'Restore stopped. Preserve the existing directory and check the archive. {e}')

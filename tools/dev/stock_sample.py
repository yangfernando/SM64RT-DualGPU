"""Build the unmodified upstream Sample and DLL outside either working tree."""
import argparse
import json
import math
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT))
from tools.dev.prepare import BUILD, POINTER, digest, tracked, revision
from tools.phase0 import source


def checkout():
    lock = source.inventory(source.SRC)
    if lock!=json.loads(source.LOCK.read_text(encoding='utf-8')):
        raise ValueError('Wrong upstream revision')
    return lock


def copy_source(dest, root, entries):
    names = list(entries)
    if (len({str(p).casefold() for p in names})!=len(names) or
            any(p.is_absolute() or p.drive or '..' in p.parts for p in names)):
        raise ValueError('Invalid or overlapping source names')
    dest.mkdir()
    files = {}
    for rel in names:
        path = dest/rel
        path.parent.mkdir(parents=True,exist_ok=True)
        shutil.copyfile(root/rel,path)
        files[rel.as_posix()] = digest(root/rel)
    return files


def verify_files(dest, files):
    root = dest.resolve()
    for name,value in files.items():
        path = dest/name
        if not path.resolve().is_relative_to(root) or digest(path)!=value:
            raise ValueError(f'Stock file differs: {name}')


def build(tree, toolset):
    lock = checkout()
    files = copy_source(tree,source.SRC,(rel for rel,_ in tracked(lock)))
    verify_files(tree,files)
    cmd = ['msbuild.exe','src/RT64.sln','/m','/t:Build','/p:Configuration=Release',
           '/p:Platform=x64','/p:PlatformToolset='+toolset,'/bl:stock.binlog']
    with (tree/'build.log').open('xb') as log:
        subprocess.run(cmd,cwd=tree,stdout=log,stderr=subprocess.STDOUT,check=True)
    verify_files(tree,files)
    if checkout()!=lock:
        raise ValueError('Upstream changed during compilation')
    release = tree/'bin/Release'
    binaries = {name:digest(release/name) for name in ('sample.exe','rt64lib.dll')}
    info = dict(lock=lock,files=files,revision=revision(lock,files),binaries=binaries,command=cmd)
    (tree/'stock.json').write_text(json.dumps(info,indent=2),encoding='utf-8')
    return info


def verify_stock(tree):
    info = json.loads((tree/'stock.json').read_text(encoding='utf-8'))
    lock = checkout()
    files = info['files']
    if (lock!=info['lock'] or revision(lock,files)!=info['revision'] or
            set(files)!={name.as_posix() for name,_ in tracked(lock)} or
            set(info['binaries'])!={'sample.exe','rt64lib.dll'}):
        raise ValueError('Stock identity mismatch')
    verify_files(tree,files)
    verify_files(source.SRC,files)
    verify_files(tree/'bin/Release',info['binaries'])
    return info


def check_capture(result, path):
    with path.open('rb') as image:
        header = image.read(24)
    if (len(header)!=24 or header[:16]!=b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR' or
            struct.unpack('>II',header[16:])!=(result['window_width'],result['window_height'])):
        raise ValueError('Unexpected window capture header')
    if ((result['client_width'],result['client_height'])!=(1280,720) or
            result['captures']<4 or not math.isfinite(result['elapsed_ms']) or result['elapsed_ms']<1000 or
            not 0<=result['min_luma']<result['max_luma']<=255 or
            result['max_luma']-result['min_luma']<32 or
            not 0<result['lit']<=result['samples']<=result['window_width']*result['window_height'] or
            result['lit']*10<result['samples']):
        raise ValueError('Unexpected client size or insufficient nonblank output')


def smoke(tree, run_id):
    info = verify_stock(tree)
    folder = ROOT/'runs'/run_id
    folder.mkdir()
    release = tree/'bin/Release'
    helper = BUILD/'stock_window.exe'
    plan = dict(build=tree.name,revision=info['revision'],binaries=info['binaries'],
                window_helper=digest(helper))
    (folder/'plan.json').write_text(json.dumps(plan,indent=2),encoding='utf-8')
    env = {k:v for k,v in os.environ.items() if not k.upper().startswith(('SM64RT_','HOST_'))}
    with (folder/'sample.log').open('xb') as log, (folder/'capture.log').open('xb') as errors:
        child = subprocess.Popen([release/'sample.exe'],cwd=release,env=env,stdout=log,
                                 stderr=subprocess.STDOUT,stdin=subprocess.DEVNULL,
                                 creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            data = subprocess.check_output([helper,str(child.pid),folder],cwd=folder,
                                           env=env,stderr=errors,timeout=75)
            code = child.wait(timeout=15)
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()
            (folder/'exit.txt').write_text(str(child.returncode))
    if code:
        raise ValueError(f'Sample exit {code}')
    result = json.loads(data)
    check_capture(result,folder/'sample.png')
    verify_files(release,info['binaries'])
    result.update(exit_code=code,image=digest(folder/'sample.png'))
    (folder/'report.json').write_text(json.dumps(result,indent=2),encoding='utf-8')
    print(run_id,result)
    return info


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('name')
    parser.add_argument('--test',help='Run the already built stock Sample under a new run ID')
    parser.add_argument('--toolset',choices=['v142','v143','v145'],default='v145')
    args = parser.parse_args()
    if not re.fullmatch('[a-z0-9][a-z0-9-]{0,48}',args.name):
        parser.error('Invalid build name')
    BUILD.mkdir(exist_ok=True)
    folder = BUILD/('stock-'+args.name)
    before = POINTER.read_bytes() if POINTER.exists() else None
    if args.test is not None:
        if not re.fullmatch('[a-z0-9][a-z0-9-]{1,61}',args.test):
            parser.error('Invalid run ID')
        info = smoke(folder,args.test)
    else:
        info = build(folder,args.toolset)
    if (POINTER.read_bytes() if POINTER.exists() else None)!=before:
        raise ValueError('Active experimental build changed')
    print(folder,len(info['files']),info['revision'],info['binaries'])


if __name__=='__main__':
    try:
        main()
    except (OSError,ValueError,TypeError,KeyError,subprocess.SubprocessError) as error:
        sys.exit(f'Stock Sample check failed: {error}')

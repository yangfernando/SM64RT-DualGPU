"""Compare full x64 RT64 layouts and public exports against a measured Sample build."""
import argparse
import os
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT))
from tools.dev.run import binary_ids, digest, prior_build, save, verify


def public_exports(text, header):
    # dumpbin /exports: ordinal, hint, RVA, public name, optional alias.
    rows = re.findall(r'^\s*(\d+)\s+[0-9A-Fa-f]+\s+[0-9A-Fa-f]+\s+(RT64_\w+)\b',text,re.M)
    exports = {name:int(ordinal) for ordinal,name in rows}
    required = re.findall(r'GetProcAddress\(\s*lib\.handle\s*,\s*"(RT64_\w+)"\s*\)',header)
    if not required or len(rows)!=len(exports) or len(set(exports.values()))!=len(rows):
        raise ValueError('Missing loader declarations or duplicate exports')
    if set(required)!=set(exports):
        raise ValueError(f'RT64 loader/export mismatch: {sorted(set(required)^set(exports))}')
    return exports


def probe(tree, info, folder):
    folder.mkdir()
    public = tree/'src/rt64lib/public'
    header = public/'rt64.h'
    binary = tree/'bin/Release'
    env = dict(os.environ, TEMP=str(folder), TMP=str(folder))
    exe = folder/'layout.exe'
    with (folder/'compile.log').open('xb') as log:
        subprocess.run(['cl.exe','/nologo','/std:c++17','/EHsc','/utf-8','/I'+str(public),
                        '/Folayout.obj','/Felayout.exe',str(ROOT/'tests/rt64_abi.cpp')],
                       cwd=folder,env=env,stdout=log,stderr=subprocess.STDOUT,check=True)
    layout = subprocess.check_output([exe],cwd=folder,env=env).decode('ascii').splitlines()
    (folder/'layout.txt').write_text('\n'.join(layout)+'\n',encoding='ascii')
    types = [line for line in layout if ' sizeof=' in line]
    fields = [line for line in layout if ' offsetof=' in line]
    if len(types)!=12 or len(fields)!=116 or len(set(layout))!=128:
        raise ValueError(f'Incomplete RT64 layout probe in {folder.name}')
    table = subprocess.check_output(['dumpbin.exe','/nologo','/exports',binary/'rt64lib.dll'],
                                    cwd=folder,env=env)
    (folder/'dumpbin.txt').write_bytes(table)
    exports = public_exports(table.decode('ascii',errors='replace'),header.read_text(encoding='utf-8'))
    return dict(revision=info['revision'],binaries=binary_ids(binary),header=digest(header),
                types=len(types),fields=len(fields),layout=layout,exports=exports)


def compare(before, after):
    return {key:before[key]==after[key] for key in ('header','layout','exports')}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run_id')
    parser.add_argument('--reference-run',required=True)
    args = parser.parse_args()
    if not re.fullmatch('[a-zA-Z0-9][a-zA-Z0-9_-]{0,62}',args.run_id):
        parser.error('Invalid run ID')
    old = prior_build(args.reference_run)
    current = verify()
    if old[1]['revision']==current[1]['revision']:
        parser.error('Reference and current trees are identical')
    folder = ROOT/'build'/args.run_id
    folder.mkdir()
    before = probe(*old,folder/'reference')
    after = probe(*current,folder/'current')
    checks = compare(before,after)
    save(folder/'abi.json',dict(reference_run=args.reference_run,reference=before,current=after,checks=checks))
    print(folder,after['types'],'types,',after['fields'],'fields,',len(after['exports']),'exports',checks)
    return 0 if all(checks.values()) else 1


if __name__=='__main__':
    try:
        sys.exit(main())
    except (OSError,ValueError,KeyError,subprocess.SubprocessError) as error:
        sys.exit(f'ABI check failed: {error}')

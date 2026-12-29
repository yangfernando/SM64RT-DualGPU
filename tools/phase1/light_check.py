"""Build a standalone DXIL test from the selected RT64 tree's light selection loop."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]

# 16 equal-weight cases, then a dominant light that swallows both dim
# weights in float addition. The first draw in that case removes it.
TEMPLATE = """
RWStructuredBuffer<uint> results : register(u0);

[numthreads(64, 1, 1)]
void main(uint3 pos : SV_DispatchThreadID) {
    bool extreme = pos.y == 16;
    uint sLightCount = extreme ? 3 : pos.y+1;
    uint lLightCount = sLightCount;
    float sLightIntensities[17];
    float randomRange = 0;
    for (uint j = 0; j < sLightCount; ++j) {
        float w = extreme ? (j == 0 ? 1024.0f : (j == 1 ? 1.f/32768 : 1.f/65536)) : 1.0f;
        sLightIntensities[j] = w;
        randomRange += w;
    }
    for (uint s = 0; s < lLightCount; ++s) {
        float u = extreme && s == 0 ? 0.0f : pos.x * (1.0f/255.0f);
        float r = u * randomRange;
        // WALK
        results[(pos.y*256 + pos.x)*16 + s] = chosen+1;
        // REMOVE
    }
}
"""


def shader(source):
    start = source.index('uint chosen = 0;', source.index('float3 ComputeLightsRandom('))
    walk = source[start:source.index('// Store and clear', start)]
    clear = source.index('sLightIntensities[chosen] = 0.0f;', start)
    update = source[clear:source.index('// Compute and add the light.', clear)]
    return TEMPLATE.replace('// WALK',walk).replace('// REMOVE',update)


def identity(tree, generated, executable):
    digest = lambda data: hashlib.sha256(data).hexdigest()
    return dict(tree=tree.name, shader=digest(generated.encode('utf-8')),
                runner=digest(Path(__file__).with_suffix('.cpp').read_bytes()),
                executable=digest(executable.read_bytes()))


def verify_results(lines, master, worker):
    draws = (sum(range(1,17))+3)*256
    expected = [f'{device} draws={draws} mismatches=0' for device in (master,worker)]
    if not master or not worker or master==worker or lines!=expected:
        raise ValueError(f'Unexpected CDF check output: {lines}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run',action='store_true',help='Run on the physical adapter pair chosen by the game host')
    args = parser.parse_args()
    build = ROOT/'build'
    tree = (ROOT/(build/'dev-path.txt').read_text().strip()).resolve(strict=True)
    if tree.parent != build or not tree.name.startswith('rt64-'):
        raise ValueError('Expected generated RT64 tree')
    subprocess.run([sys.executable,'-B','tools/dev/prepare.py','--verify'],cwd=ROOT,check=True)
    src = tree/'src/rt64lib/shaders/Lights.hlsli'
    generated = shader(src.read_text(encoding='utf-8'))
    record = build/'light_check.json'
    executable = build/'light_check.exe'
    if args.run:
        if not __package__:
            parser.error('Run as python -B -m tools.phase1.light_check --run')
        from tools.host.live import adapters
        if json.loads(record.read_text()) != identity(tree,generated,executable):
            raise ValueError('Stale light check build. Rebuild before testing.')
        master,worker,_,buses = adapters(False)
        print(f"master={master} pci={buses['master']} worker={worker} pci={buses['worker']}",flush=True)
        result = subprocess.check_output([executable,master,worker],cwd=ROOT,text=True,timeout=90)
        print(result,end='')
        verify_results(result.splitlines(),master,worker)
        return
    (build/'light_check.hlsl').write_text(generated,encoding='utf-8')
    subprocess.run(['dxc','-T','cs_6_0','-E','main','-WX','-O3','-Fh','light_dxil.h',
                    '-Vn','lightDXIL','light_check.hlsl'],cwd=build,check=True)
    subprocess.run(['cl','/nologo','/std:c++17','/W4','/WX','/EHsc','/O2','/Isrc','/Ibuild',
                    '/Fobuild/light_check.obj','/Febuild/light_check.exe','tools/phase1/light_check.cpp',
                    '/link','d3d12.lib','dxgi.lib','user32.lib'],cwd=ROOT,check=True)
    record.write_text(json.dumps(identity(tree,generated,executable),indent=2),encoding='utf-8')


if __name__ == '__main__':
    main()

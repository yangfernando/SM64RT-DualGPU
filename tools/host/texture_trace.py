"""Follow stock skybox files to paired RT64 handles and both DXR view bindings."""
from collections import Counter
import re

SKIES = ('water','bitfs','wdw','cloud_floor','ccm','ssl','bbh','bidw','clouds','bits')
PREFIX = 'gfx/textures/skyboxes/'
ENDING = 'gfx/levels/ending/cake'
# Scripted route, area 1 only. A solid color has no sky texture.
SCENES = {(16,1):'water',(26,1):'water',(9,1):'water',(12,1):'clouds',(6,1):None}


def audit(out,err,rows,cameras):
    mounts = re.findall(r"^fs: mounting '([^'\n]*)'$",out,re.M)
    packs = sum(p.lower().replace('\\','/').endswith('/res/base.zip') for p in mounts)
    if packs!=1:
        raise ValueError(f'Expected one base pack mount, got {packs}')
    skipped = Counter(re.findall(r'^unknown texture format: \x60([^\x60\n]+)\x60, skipping$',err,re.M))
    expected = {PREFIX+name for name in SKIES}
    if skipped!=Counter(expected | {ENDING}):
        raise ValueError('Stock texture precache exclusions differ')
    files = {}
    ready = set()
    draws = []
    for line in err.splitlines():
        if not line.startswith('TextureTrace'):
            continue
        fields = line.split()
        if fields[:2]==['TextureTrace','file'] and len(fields)==4:
            key,path = int(fields[2]),fields[3]
            if key<=0 or key in files or not path.endswith('.png') or path[:-4] not in expected:
                raise ValueError('Unexpected or duplicate texture request')
            files[key] = path[len(PREFIX):-4]
        elif fields[:2]==['TextureTrace','upload'] and len(fields)==8:
            key,rgba,w,h,pitch,size = map(int,fields[2:])
            if (key not in files or key in ready or rgba!=1 or (w,h)!=(248,248) or
                    pitch!=4*w or size!=pitch*h):
                raise ValueError('Missing request or invalid stock skybox upload')
            ready.add(key)
        elif fields[:2]==['TextureTrace','draw'] and len(fields)==4:
            key,sky = map(int,fields[2:])
            if sky and sky not in ready:
                raise ValueError('Skybox selected before paired upload')
            draws.append((key,files[sky] if sky else None))
        else:
            raise ValueError('Malformed texture event')
    if set(files.values())!=set(SKIES) or len(files)!=len(SKIES) or ready!=set(files):
        raise ValueError('Incomplete stock skybox uploads')
    active = [r for r in rows if int(r['key'])]
    if not active or len(active)!=len(draws) or len(draws)!=len(cameras):
        raise ValueError('Unpaired texture draws')
    usage = Counter()
    for r,(key,sky),view in zip(active,draws,cameras):
        scene = int(r['level']),int(r['area'])
        if (key!=int(r['key']) or int(r['tick'])!=view['tick'] or
                view.get('key',key)!=key or view.get('sky_bound') is not (sky is not None)):
            raise ValueError(f'Texture selection and DXR views disagree at key {key}')
        if scene in SCENES and SCENES[scene]!=sky:
            raise ValueError(f'Wrong skybox for level/area {scene} at key {key}')
        usage[scene,sky] += 1
    return dict(base_mounts=packs,precache_skips=sum(skipped.values()),paired_uploads=len(ready),
                draws=len(draws),ending_requested=False,
                usage=[dict(level=l,area=a,sky=sky,frames=n) for ((l,a),sky),n in usage.items()])

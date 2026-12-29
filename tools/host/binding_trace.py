"""Replay paired host mesh and instance events up to every active DXR draw."""
from collections import Counter
from contextlib import nullcontext
import csv
import hashlib
import struct


HEADER = 'event,id,a,b,c,d,e'.split(',')
COUNTS = ('mesh_created','mesh_dropped','mesh_live','instance_created','instance_dropped',
          'instance_live','bindings','mesh_writes','instance_writes','rebinds')


def slot_settings(plan,folder):
    """Keep archived generation-only captures readable without claiming slot evidence."""
    flag = plan['experiment'].get('AUDIT_SLOTS')
    versioned = 'binding_trace_version' in plan
    version = plan.get('binding_trace_version')
    if (versioned!=('AUDIT_SLOTS' in plan['experiment']) or
            versioned and (type(version) is not int or version!=2 or type(flag) is not int or flag!=1
                           or plan['options'].get('audit_bindings') is not True)
            or versioned!=(folder/'gpu.slots.csv').is_file()):
        raise ValueError('Inconsistent DXR slot trace version, settings or file')
    return versioned


def audit(folder,rows,*,slots=False,primary=None):
    """resources.csv and gpu.devices.csv have already passed their full schema checks."""
    path = folder/'gpu.slots.csv'
    if slots!=path.is_file():
        raise ValueError('Missing or unexpected DXR slot trace')
    with (folder/'resources.csv').open(newline='') as resources, \
            (folder/'gpu.devices.csv').open(newline='') as devices, \
            (folder/'bindings.csv').open(newline='') as source, \
            (path.open(newline='') if slots else nullcontext()) as slot_file:
        device = (d for d in csv.DictReader(devices,strict=True) if d['key']!='7')
        active = (r for r in rows if int(r['key']))
        try:
            return replay(csv.reader(source,strict=True),active,csv.DictReader(resources,strict=True),device,
                          csv.reader(slot_file,strict=True) if slots else None,primary)
        except (csv.Error,KeyError,TypeError,struct.error) as error:
            raise ValueError(f'Invalid binding trace or companion table: {error}') from error


def replay(reader,active,resources,devices,slots=None,primary=None):
    if next(reader,None)!=HEADER:
        raise ValueError('Invalid bindings.csv header')
    if slots is not None and next(slots,None)!=['key','slot','instance','mesh','upload']:
        raise ValueError('Invalid gpu.slots.csv header')
    slot_digest = hashlib.sha256()
    checked = 0
    previous_slots = {}
    moved = reassigned = 0
    ordinals = {}
    captures = {f['tick']:f for f in primary['frames']} if primary else {}
    if primary and (slots is None or len(captures)!=len(primary['frames']) or not captures):
        raise ValueError('Unpaired Primary captures for DXR slots')
    visible = []
    pairs = {'mesh':{},'instance':{}}
    occupied = {'mesh':set(),'instance':set()}
    seen = {'mesh':set(),'instance':set()}
    uploads,ray,bindings = Counter(),set(),{}
    written = set()
    counters,totals = Counter(),Counter()
    prior,prior_ray,frames = {},set(),[]
    newest = 0
    digest = hashlib.sha256()
    for line,row in enumerate(reader,2):
        if (len(row)!=7 or any(not v.isascii() or not v.isdecimal() or len(v)>20 for v in row[1:])):
            raise ValueError(f'Malformed binding event at line {line}')
        op = row[0]
        id_,*args = map(int,row[1:])
        if not id_ or max(id_,*args)>=2**64:
            raise ValueError(f'Invalid binding identifier at line {line}')
        if op in pairs:
            a,b,rt,d,e = args
            if (id_<=newest or not a or not b or a==b or a in occupied[op] or b in occupied[op]
                    or rt not in (0,1) or (op=='instance' and rt) or d or e):
                raise ValueError(f'Invalid or overlapping {op} generation at line {line}')
            newest = id_
            pairs[op][id_] = (a,b)
            for slot in (a,b):
                totals[op+'_slot_reuses'] += int(slot in seen[op])
                occupied[op].add(slot)
                seen[op].add(slot)
            if rt:
                ray.add(id_)
            counters[op+'_created'] += 1
            ordinals[id_] = counters[op+'_created']
            continue
        if op=='bind':
            if id_ not in pairs['instance'] or args[0] not in pairs['mesh'] or not args[1]:
                raise ValueError(f'Unknown instance, mesh or shader at line {line}')
            refs = tuple(args)
            counters['instance_writes'] += 1
            counters['rebinds'] += int(id_ in bindings and bindings[id_]!=refs)
            bindings[id_] = refs
            written.add(id_)
            continue
        if any(args):
            raise ValueError(f'Unexpected binding event fields at line {line}')
        if op=='upload':
            if id_ not in pairs['mesh']:
                raise ValueError(f'Upload to missing mesh at line {line}')
            uploads[id_] += 1
            counters['mesh_writes'] += 1
            continue
        if op in ('drop_instance','drop_mesh'):
            kind = op[5:]
            if id_ not in pairs[kind]:
                raise ValueError(f'Unknown or retired {kind} at line {line}')
            occupied[kind].difference_update(pairs[kind].pop(id_))
            del ordinals[id_]
            if kind=='instance':
                bindings.pop(id_,None)
                written.discard(id_)
            else:
                uploads.pop(id_,None)
                ray.discard(id_)
            counters[kind+'_dropped'] += 1
            continue
        if op!='draw':
            raise ValueError(f'Unknown binding event at line {line}')
        host,counts,device = next(active,None),next(resources,None),next(devices,None)
        if any(not r or int(r['key'])!=id_ for r in (host,counts,device)):
            raise ValueError(f'Unpaired binding draw at key {id_}')
        counters['mesh_live'] = len(pairs['mesh'])
        counters['instance_live'] = len(pairs['instance'])
        counters['bindings'] = len(bindings)
        for name in COUNTS:
            if int(counts[name])!=counters[name]:
                raise ValueError(f'Binding counter {name} differs at key {id_}')
        if len(bindings)!=len(pairs['instance']) or any(not uploads[r[0]] for r in bindings.values()):
            raise ValueError(f'Unbound instance or uninitialized/retired mesh at key {id_}')
        if written!=bindings.keys():
            raise ValueError(f'Instance missing a fresh binding at key {id_}')
        written.clear()
        traced = {i for i,r in bindings.items() if r[0] in ray}
        unique = {bindings[i][0] for i in traced}
        if len(traced)!=int(device['instances']) or len(unique)!=int(device['unique_blas']):
            raise ValueError(f'Ray instance or unique mesh count differs from DXR at key {id_}')
        if slots is not None:
            # Scene::addInstance appends and removeInstance preserves relative
            # order. View then filters this list to meshes with a live BLAS.
            current_slots = {i:slot for slot,i in enumerate(sorted(traced))}
            prior_order = list(previous_slots)
            moved += sum(previous_slots[i]!=s for i,s in current_slots.items() if i in previous_slots)
            reassigned += sum(a!=b for a,b in zip(prior_order,current_slots))
            capture = captures.pop(int(host['tick']),None)
            if capture:
                counts = capture['slot_hits']
                if (len(counts)!=len(traced) or sum(counts)!=capture['hits'] or
                        any(type(n) is not int or n<0 for n in counts)):
                    raise ValueError(f'Invalid Primary slot counts at key {id_}')
                visible.append(dict(tick=capture['tick'],pixels=capture['pixels'],hits=capture['hits'],
                                    global_y=capture['global_y'],instances=[]))
            for i,slot in current_slots.items():
                mesh = bindings[i][0]
                expected = (id_,slot,ordinals[i],ordinals[mesh],uploads[mesh])
                actual = next(slots,None)
                if actual!=list(map(str,expected)):
                    raise ValueError(f'DXR slot mismatch at key {id_}, slot {slot}, host instance {i}, '
                                     f'mesh {mesh}: expected {expected}, got {actual}')
                checked += 1
                slot_digest.update(struct.pack('<5Q',*expected))
                if capture and counts[slot]:
                    visible[-1]['instances'].append(dict(slot=slot,instance_id=i,mesh_id=mesh,
                                                         upload=uploads[mesh],hits=counts[slot],
                                                         prior_slot=previous_slots.get(i)))
            previous_slots = current_slots
        # A mesh can be updated in place without a change of binding.
        current = {i:(*refs,uploads[refs[0]]) for i,refs in bindings.items()}
        common = prior.keys() & current.keys()
        common_ray = prior_ray & traced
        changed = dict(continued=len(common),new_instances=len(current)-len(common),
                       retired_instances=len(prior)-len(common),
                       ray_continued=len(common_ray),ray_entered=len(traced-prior_ray),
                       ray_exited=len(prior_ray-traced),
                       ray_mesh_changed=sum(prior[i][0]!=current[i][0] for i in common_ray),
                       ray_mesh_updated=sum(prior[i][0]==current[i][0] and prior[i][-1]!=current[i][-1]
                                            for i in common_ray),
                       mesh_changed=sum(prior[i][0]!=current[i][0] for i in common),
                       mesh_updated=sum(prior[i][0]==current[i][0] and prior[i][-1]!=current[i][-1] for i in common),
                       material_changed=sum(prior[i][1:5]!=current[i][1:5] for i in common))
        totals.update(changed)
        prior,prior_ray = current,traced
        # Compare captures independently of allocator addresses and map iteration order.
        state = hashlib.sha256(struct.pack('<QQ',id_,len(current)))
        for i,refs in sorted(current.items()):
            state.update(struct.pack('<8Q',i,*refs,int(refs[0] in ray)))
        digest.update(state.digest())
        frames.append(dict(key=id_,tick=int(host['tick']),level=int(host['level']),area=int(host['area']),
                           ray_instances=len(traced),unique_meshes=len(unique),sha256=state.hexdigest(),**changed))
    if not frames or op!='draw' or any(next(it,None) is not None for it in (active,resources,devices)):
        raise ValueError('Incomplete binding trace or extra draws')
    report = dict(frames=len(frames),totals=dict(totals),sha256=digest.hexdigest(),draws=frames)
    if slots is not None:
        if not checked or next(slots,None) is not None or captures:
            raise ValueError('Empty or trailing DXR slot records')
        report['slots'] = dict(checked=checked,sha256=slot_digest.hexdigest(),
                               moved_instances=moved,reassigned_slots=reassigned)
    if visible:
        report['primary_hits'] = visible
    return report


def compare(forward,reverse):
    """Compare visible binding generations; allocation reuse need not repeat."""
    if not forward or not reverse or forward['frames']!=reverse['frames'] or not forward['frames']:
        raise ValueError('Missing or unequal binding tracks')
    for data in (forward,reverse):
        if len(data['draws'])!=data['frames']:
            raise ValueError('Truncated binding track')
    for a,b in zip(forward['draws'],reverse['draws']):
        if a!=b:
            raise ValueError(f"Binding tracks differ at ticks {a['tick']} and {b['tick']}")
    if forward['sha256']!=reverse['sha256']:
        raise ValueError('Binding track digests differ')
    if forward.get('slots')!=reverse.get('slots'):
        raise ValueError('DXR slot traces differ or one direction is missing')
    return dict(frames=forward['frames'],sha256=forward['sha256'],
                slots=forward.get('slots'),
                address_reuse=[{k:v for k,v in r['totals'].items() if k.endswith('_slot_reuses')}
                               for r in (forward,reverse)])

"""Launch fixed-resolution play or a separate scripted gameplay test."""
import argparse
import csv
import hashlib
import io
import json
import os
import re
import subprocess
if __package__:
    from .run import ROOT, REVISION, stage_bridge
    from .device_index import render_pci
else:
    from run import ROOT, REVISION, stage_bridge
    from device_index import render_pci


def select_adapters(active, cards, single, allow_fallback=False, *, worker_pci=None):
    displays = [c for c in cards if active[c['luid']]['primary_display']=='1']
    if len(displays) != 1:
        raise RuntimeError('Expected exactly one DXR adapter driving the primary display')
    master = displays[0]
    if worker_pci is not None:
        if single or allow_fallback:
            raise ValueError('An explicit worker requires strict dual GPU mode')
        requested = render_pci(worker_pci)
        if requested==render_pci(master['render_pci']):
            raise RuntimeError('The requested worker shares the display GPU render PCI address')
        workers = [c for c in cards if c['render_pci'].upper()==requested]
        if len(workers)!=1 or workers[0]['luid'].upper()==master['luid'].upper():
            raise RuntimeError(f'Expected one distinct DXR worker at {requested}')
        return master['luid'],workers[0]['luid']
    if single:
        return master['luid'], None
    workers = [c for c in cards if master['name']==c['name'] and master['luid']!=c['luid']
               and master['render_pci'].casefold()!=c['render_pci'].casefold()]
    if len(workers) != 1:
        if allow_fallback:
            print('No unique compatible worker. Falling back to primary GPU only.',flush=True)
            return master['luid'], None
        raise RuntimeError('Expected one compatible worker on a distinct physical GPU')
    return master['luid'], workers[0]['luid']


def probe_transfer(active, master, worker, width):
    """Verify one full rotation of the shared slots before launching the game."""
    case = {1280:'720p',1920:'1080p',3840:'4k'}[width]
    command = [ROOT/'build/transfer_bench.exe','--master',active[master]['index'],
               '--worker',active[worker]['index'],'--mode','verify','--case',case,
               '--segments','4','--frames','4','--delay-ms','0']
    result = subprocess.run(command,capture_output=True,timeout=30,encoding='utf-8',errors='replace')
    if result.returncode:
        raise RuntimeError(f'Transfer probe exited {result.returncode}: {result.stderr[-256:].strip()}')
    rows = list(csv.DictReader(io.StringIO(result.stdout)))
    if len(rows)!=4:
        raise ValueError('Transfer probe returned incomplete results')
    has_pci = 'render_pci' in active[master], 'render_pci' in active[worker]
    if any(has_pci) and not all(has_pci):
        raise ValueError('Transfer probe has incomplete PCI identities')
    for i,r in enumerate(rows):
        expected = dict(case=case,mode='verify',master_luid=master,worker_luid=worker,
                        frame=str(i+4),slot=str(i%3),format='rgba16f',segments='4',
                        width=str(width),height=str(width*9//16),rows=str(width*9//32),verified='1')
        if all(has_pci):
            expected.update(master_pci=active[master]['render_pci'],worker_pci=active[worker]['render_pci'])
        if any(r.get(k)!=v for k,v in expected.items()):
            raise ValueError(f'Unexpected transfer result for frame {i+4}')
    return dict(case=case,frames=4,segments=4,master=master,worker=worker)


def adapters(single, allow_fallback=False, probe_width=None, *, reverse_pair=False, worker_pci=None):
    if reverse_pair and (single or allow_fallback or not probe_width):
        raise ValueError('Swapping devices requires a strict dual GPU preflight')
    if worker_pci is not None:
        worker_pci = render_pci(worker_pci)
        if single or allow_fallback or not probe_width:
            raise ValueError('An explicit worker requires a strict dual GPU preflight')
    table = subprocess.check_output([ROOT/'build/transfer_bench.exe', '--list'], text=True, timeout=30)
    capable = [r for r in csv.DictReader(io.StringIO(table)) if r['device8_fl12_1_dxr']=='1']
    active = {r['luid']:r for r in capable}
    inventory = subprocess.check_output([ROOT/'build/dxr_inventory.exe'], encoding='utf-8', timeout=30)
    listed = [c for c in csv.DictReader(io.StringIO(inventory)) if c['luid'] in active]
    cards = [c for c in listed if c.get('render_pci')]
    master,worker = select_adapters(active,cards,single,allow_fallback,worker_pci=worker_pci)
    if worker_pci is not None:
        # A stale inventory, duplicate LUID or virtual alias must not silently
        # select a different board when resolving the PCI request to DXGI indices.
        if (len({r['luid'].upper() for r in capable})!=len(capable) or
                len({r['index'] for r in capable})!=len(capable) or
                sum(r['primary_display']=='1' for r in capable)!=1 or
                sum((r.get('render_pci') or '').upper()==worker_pci for r in capable)!=1):
            raise ValueError('Ambiguous or missing transfer adapter identity for explicit worker')
        for luid in (master,worker):
            if (not re.fullmatch(r'[0-9A-Fa-f]{8}-[0-9A-Fa-f]{8}',luid) or
                    luid=='00000000-00000000' or sum(c['luid']==luid for c in listed)!=1):
                raise ValueError(f'Invalid or ambiguous DXR adapter identity for {luid}')
            render_pci(active[luid].get('render_pci'))
    if reverse_pair:
        master,worker = worker,master
    buses = {c['luid']:c['render_pci'] for c in cards}
    for luid in (master,worker):
        if luid and 'render_pci' in active[luid] and active[luid]['render_pci']!=buses[luid]:
            raise ValueError(f'Transfer and DXR inventories disagree for {luid}')
    probe=None
    if worker and probe_width:
        try:
            probe=dict(ok=True,**probe_transfer(active,master,worker,probe_width))
            if worker_pci is not None:
                probe.update(master_pci=buses[master],worker_pci=buses[worker])
        except (RuntimeError, ValueError, OSError, subprocess.SubprocessError, csv.Error) as error:
            if not allow_fallback:
                raise RuntimeError(f'Dual GPU preflight failed: {error}') from error
            print(f'Transfer probe failed. Starting on primary GPU only. {error}',flush=True)
            probe=dict(ok=False,master=master,worker=worker,reason=str(error))
            worker=None
    return master,worker,probe,dict(master=buses[master],worker=buses.get(worker))


def configure(path, cfg, target_override):
    if not path.exists():
        path.write_text(''.join(f'{k} {v}\n' for k,v in cfg.items()),encoding='ascii')
    elif target_override:
        # Preserve local bindings, volume and any non-ASCII path bytes.
        original = path.read_bytes()
        line = f'rt64_target_fps {target_override}'.encode('ascii')
        updated, count = re.subn(rb'(?m)^rt64_target_fps[ \t]+[0-9]+',line,original)
        if not count:
            updated = original + b'\r\n' + line + b'\r\n'
        if updated != original:
            temp = path.with_suffix('.tmp')
            temp.write_bytes(updated)
            temp.replace(path)


def capture_ticks(ticks, step, start=None):
    if not step and start is None:
        return range(0)
    first = start if start is not None else step
    if not 1 <= first <= ticks or not 1 <= step <= min(ticks,1000000):
        raise ValueError('Invalid capture interval or first tick')
    planned = range(first,ticks+1,step)
    if len(planned)>24:
        raise ValueError('Limit capture to 24 frames. Use --capture-start for a short interval.')
    return planned


def check_snapshot_gap(gap, ticks, capture, start):
    if gap is None:
        return
    if (type(gap) is not int or capture!=1 or not start or
            gap<start+2 or gap+3>ticks):
        raise ValueError('Snapshot gap needs --capture 1, --capture-start and at least two drawn frames on each side')


def main(argv=None, *, test_bridge=None, stop_file=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--test', help='New isolated test directory under runs')
    parser.add_argument('--scene', choices=['bob','jrb','lobby'],help='Hold a formal test scene after entry')
    parser.add_argument('--ticks', type=int, default=800)
    parser.add_argument('--width', type=int, choices=[1280,1920,3840], default=3840)
    parser.add_argument('--gi', type=int, choices=range(1,33), default=8)
    parser.add_argument('--glossy',action='store_true',help='Experimental normalized Phong at indirect hits')
    parser.add_argument('--material-pt',action='store_true',
                        help='Use experimental material-aware path transport')
    parser.add_argument('--medium-debug', action='store_true',
                        help='Capture only: RGB = absorbed segments, layered alpha, refractive connections')
    parser.add_argument('--batch-history',action='store_true',
                        help='Use dual-style FP16 history for a single-device legacy GI reference capture')
    parser.add_argument('--bounces', type=int, choices=range(1,9),
                        help='Enable path-traced diffuse GI with this bounce limit. Omit for legacy RT64 GI.')
    parser.add_argument('--target', type=int, choices=[0,30,60,120,240],
                        help='Uncapped by default (0). Select a positive target for legacy pacing.')
    parser.add_argument('--capture', type=int, default=0, help='Lockstep snapshots every N ticks')
    parser.add_argument('--audit-history',action='store_true',
                        help='Read back merged GI, master history and motion vectors on consecutive frames')
    parser.add_argument('--audit-entry-history',action='store_true',
                        help='Force and read back all entry subframes of a short 720p capped dual camera test')
    parser.add_argument('--audit-resources',action='store_true',
                        help='Validate paired resource lifetimes on every draw of a scripted dual capture')
    parser.add_argument('--audit-devices',action='store_true',
                        help='Validate paired DXR scene and binding table counts during a resource audit')
    parser.add_argument('--audit-bindings',action='store_true',
                        help='Trace instance and mesh lifetimes across draws with --audit-devices')
    parser.add_argument('--audit-camera',action='store_true',
                        help='Record both DXR poses in scripted adaptive dual runs (add --audit-health for --realtime) or with --audit-devices')
    parser.add_argument('--audit-textures',action='store_true',
                        help='Check stock skybox uploads, paired bindings and base pack mounts with --audit-camera')
    parser.add_argument('--level-camera',action='store_true',
                        help='Horizontal view control for a full Primary audit starting at scene entry')
    parser.add_argument('--audit-import',action='store_true',
                        help='Capture worker GI and matching master hit IDs before merge')
    parser.add_argument('--audit-primary',action='store_true',
                        help='Compare first-hit IDs, depth and normals on both GPUs before secondary rays')
    parser.add_argument('--audit-health',action='store_true',
                        help='Record DXGI process memory and absolute render timestamps in a real-time test')
    parser.add_argument('--audit-filter',action='store_true',
                        help='Record full-frame denoiser dispatches and capture filtered GI for a scripted replay')
    parser.add_argument('--packed-gi',action='store_true',
                        help='Test R11G11B10_FLOAT transfer and master-side alpha reconstruction')
    parser.add_argument('--round-gi',action='store_true',
                        help='Round packed GI to nearest with ties to even before the UAV store')
    parser.add_argument('--capture-start',type=int,help='First snapshot tick. Default is one capture interval.')
    parser.add_argument('--snapshot-gap',type=int,metavar='N',
                        help='Replace snapshots N and N+1 in an isolated lockstep capture')
    parser.add_argument('--single', action='store_true')
    parser.add_argument('--partition',choices=['adaptive','bottom','stripe64','stripe128','sample'],
                        default='adaptive',help='GI scheduling for paired tests or play')
    parser.add_argument('--worker-percent',type=int,choices=range(1,100),default=50,metavar='N',
                        help='Worker percentage for --partition bottom')
    parser.add_argument('--copy-segments',type=int,choices=(1,4),
                        help='Compare one or four GPU copies in a fixed bottom partition test')
    parser.add_argument('--full-primary',action='store_true',
                        help='Dispatch full-height worker primary rays in a fixed bottom partition test')
    parser.add_argument('--no-stream',action='store_true',
                        help='Wait for all worker GI before the four copies in an adaptive test')
    parser.add_argument('--fast-rebalance',action='store_true',
                        help='Allow a larger correction when both worker GI and transfer rates recover')
    parser.add_argument('--direct-copy',action='store_true',
                        help='Use both existing render queues for transfers in a bottom partition test')
    parser.add_argument('--require-dual',action='store_true',help='Reject missing or ambiguous worker in free play')
    parser.add_argument('--probe-worker',action='store_true',help='Check the cross-GPU transfer before startup')
    parser.add_argument('--worker-pci',type=render_pci,metavar='BB:DD.F',default=argparse.SUPPRESS,
                        help='Select a distinct DXR worker by render PCI address before reversal. '
                             'Allows a different model and requires successful transfer preflight.')
    parser.add_argument('--reverse-pair',action='store_true',
                        help='Swap the two physical GPUs for an isolated scripted capture and probe the new direction')
    parser.add_argument('--borderless',action='store_true',help='Borderless fullscreen at the desktop resolution')
    parser.add_argument('--window-width',type=int,choices=[1280,1920],
                        help='Scale the fixed render buffer to a 16:9 window. F8 switches size.')
    parser.add_argument('--cycle-window',action='store_true',help='Exercise two window resizes in a test')
    parser.add_argument('--cycle-borderless',action='store_true',
                        help='Toggle borderless at ticks 245 and 300 in an isolated scripted test')
    parser.add_argument('--realtime', action='store_true',
                        help='Keep the 30 Hz game clock by replacing stale unrendered snapshots')
    parser.add_argument('--fixed-work', action='store_true',
                        help='Benchmark one full render per scripted update without a 30 Hz deadline')
    parser.add_argument('--no-warmup', action='store_true', help='Test control for first activation')
    parser.add_argument('--natural', action='store_true', help='Run host_live without scripted inputs in a test')
    a = parser.parse_args(argv)
    worker_pci = getattr(a,'worker_pci',None)
    if worker_pci is not None:
        if a.single:
            parser.error('--worker-pci cannot be used with --single')
        a.require_dual = a.probe_worker = True
    if a.audit_entry_history and not (a.test and not a.natural and not a.single and a.audit_camera and
                                     a.partition=='adaptive' and a.bounces and not a.capture and
                                     a.target in (60,120,240) and a.width==1280 and a.ticks<=1200):
        parser.error('--audit-entry-history requires a scripted adaptive dual --audit-camera test, '
                     '720p, --bounces, --target 60/120/240 and at most 1200 ticks')
    if a.audit_textures and not a.audit_camera:
        parser.error('--audit-textures requires --audit-camera')
    if a.audit_camera and not a.audit_devices:
        scripted = a.test and not (a.natural or a.capture or a.fixed_work or a.realtime)
        if not (a.audit_health or scripted) or a.single or a.partition!='adaptive':
            parser.error('--audit-camera requires --audit-devices or a scripted adaptive dual test (--realtime needs --audit-health)')
        a.probe_worker = True
    if a.level_camera and not (a.audit_camera and a.audit_primary and a.bounces and a.partition=='bottom'
                               and a.full_primary and a.capture_start and a.scene):
        parser.error('--level-camera requires --bounces, a scene entry --capture-start and full bottom Primary and camera audits')
    if a.reverse_pair:
        if not a.test or not a.capture or a.natural or a.single:
            parser.error('--reverse-pair requires a scripted dual GPU --test capture')
        a.probe_worker = True
    if a.audit_health and (not a.test or not a.realtime or a.natural or a.capture or a.fixed_work or a.target):
        parser.error('--audit-health requires an uncapped scripted --test --realtime run')
    if a.fast_rebalance and (not a.test or a.natural or a.single or a.partition!='adaptive' or
                             a.no_stream or a.gi<4 or (a.bounces or 0)<2 or not (a.fixed_work or a.capture)):
        parser.error('--fast-rebalance needs a scripted adaptive streaming test, GI >= 4, '
                     'bounces >= 2 and --fixed-work or --capture')
    if a.glossy and not a.bounces:
        parser.error('--glossy requires --bounces')
    if a.medium_debug and not (a.material_pt and a.capture and a.test):
        parser.error('--medium-debug requires --material-pt and a scripted capture')
    if a.material_pt and (not a.bounces or a.glossy):
        parser.error('--material-pt requires --bounces and cannot be combined with --glossy')
    if a.batch_history and (not a.test or a.natural or not a.single or a.bounces or not a.capture):
        parser.error('--batch-history requires --test --single --capture without --bounces or --natural')
    if a.round_gi and not a.packed_gi:
        parser.error('--round-gi requires --packed-gi')
    if a.audit_history and (not a.test or a.natural or a.single or not a.bounces or a.capture!=1 or
                            a.partition!='adaptive' or a.packed_gi or (a.capture_start or 1)>=a.ticks):
        parser.error('--audit-history needs consecutive scripted adaptive dual GPU path captures')
    if a.audit_resources and (not a.test or a.natural or a.single or not a.capture):
        parser.error('--audit-resources requires a scripted dual GPU capture')
    if a.audit_bindings and not a.audit_devices:
        parser.error('--audit-bindings requires --audit-devices and --audit-resources')
    if a.audit_devices and (not a.audit_resources or not a.test or a.natural or a.single or not a.capture):
        parser.error('--audit-devices requires --audit-resources in a scripted dual GPU capture')
    if a.audit_primary and (not a.test or a.natural or a.single or not a.capture or a.packed_gi):
        parser.error('--audit-primary requires an unpacked scripted dual GPU capture')
    if a.audit_filter and (not a.test or a.natural or not a.capture or not a.bounces or a.packed_gi):
        parser.error('--audit-filter requires an unpacked scripted path GI capture with denoising')
    if a.audit_import and (not a.test or a.natural or a.single or not a.bounces or not a.capture):
        parser.error('--audit-import requires a scripted dual GPU test with --capture and --bounces')
    if a.packed_gi and (not a.test or a.natural or a.single or not a.bounces or a.audit_import or
                        a.partition not in ('bottom','stripe64','stripe128') or not (a.fixed_work or a.capture)):
        parser.error('--packed-gi requires a scripted dual path test with bottom or stripes, '
                     '--capture or --fixed-work, without --audit-import')
    if a.window_width and (a.borderless or a.fixed_work):
        parser.error('Scaled windows require windowed play or a separate validation run')
    if a.cycle_window and (not a.window_width or not a.test or a.natural or a.ticks<340):
        parser.error('--cycle-window needs --window-width and a scripted test of at least 340 ticks')
    if a.cycle_borderless and (not a.test or a.natural or a.window_width or a.fixed_work or a.ticks<340):
        parser.error('--cycle-borderless needs a scripted native-size test of at least 340 ticks without --fixed-work')
    if (test_bridge or stop_file) and (not a.test or a.natural):
        parser.error('A suite requires an isolated scripted test')
    if a.partition=='sample' and (not a.bounces or a.gi<2):
        parser.error('sample requires --bounces and at least two GI paths')
    if a.partition!='bottom' and a.worker_percent!=50:
        parser.error('--worker-percent requires --partition bottom')
    if a.copy_segments is not None or a.full_primary or a.no_stream or a.direct_copy:
        if not a.test or a.natural or a.single or not (a.fixed_work or a.capture):
            parser.error('Transport controls require a scripted dual GPU test with --fixed-work or --capture')
        if (a.copy_segments is not None or a.full_primary or a.direct_copy) and a.partition!='bottom':
            parser.error('--copy-segments, --full-primary and --direct-copy require --partition bottom')
        if a.no_stream and a.partition!='adaptive':
            parser.error('--no-stream requires --partition adaptive')
    if a.single and a.partition!='adaptive':
        parser.error('--partition needs dual mode')
    if a.scene and (not a.test or a.natural):
        parser.error('--scene needs an isolated scripted test')
    if a.realtime and (a.fixed_work or a.capture or a.target):
        parser.error('--realtime requires uncapped rendering without capture or fixed-work')
    if a.fixed_work and (not a.test or a.natural or a.capture or a.target):
        parser.error('--fixed-work requires an uncapped scripted test without capture')
    if a.test is not None and (not re.fullmatch('[a-z0-9][a-z0-9-]+',a.test) or a.test=='host-live-play'):
        parser.error('Invalid test name')
    if not 1 <= a.ticks <= 1200000:
        parser.error('Test ticks must be between 1 and 1200000')
    if (a.natural or a.no_warmup) and not a.test:
        parser.error('Test controls require --test')
    if a.capture and not a.test:
        parser.error('Capture requires --test')
    if a.snapshot_gap is not None and (not a.test or a.natural or a.partition!='adaptive' or
                                       a.cycle_window or a.cycle_borderless or test_bridge or stop_file):
        parser.error('--snapshot-gap needs a scripted single or adaptive capture without window cycling')
    try:
        capture_ticks(a.ticks,a.capture,a.capture_start)
        check_snapshot_gap(a.snapshot_gap,a.ticks,a.capture,a.capture_start)
    except ValueError as error:
        parser.error(str(error))
    if a.single and (a.require_dual or a.probe_worker):
        parser.error('Cannot require or probe a worker in single GPU mode')
    if a.borderless or a.cycle_borderless:
        import ctypes
        user=ctypes.windll.user32
        user.SetProcessDPIAware()
        if (user.GetSystemMetrics(0),user.GetSystemMetrics(1))!=(a.width,a.width*9//16):
            parser.error('Borderless mode requires a matching primary display resolution')
    if a.reverse_pair or worker_pci is not None:
        master, worker, probe, pci = adapters(False,False,a.width,reverse_pair=a.reverse_pair,
                                              worker_pci=worker_pci)
    else:
        master, worker, probe, pci = adapters(a.single,not a.test and not a.require_dual,
                                              a.width if a.probe_worker else None)
    fallback = not a.single and worker is None
    a.single = worker is None
    folder = ROOT/'runs'/(a.test or 'host-live-play')
    folder.mkdir(exist_ok=not a.test)
    stage_options = {'material_pt': True} if a.material_pt else {}
    exe = test_bridge or stage_bridge(False, live=True, route=bool(a.test) and not a.natural, **stage_options)
    if a.material_pt and b'SM64RT_MATERIAL_PT_V1' not in exe.with_name('rt64lib.dll').read_bytes():
        raise ValueError('Rebuild the experimental rt64lib.dll before using --material-pt')
    if a.medium_debug and b'SM64RT_MEDIUM_V2' not in exe.with_name('rt64lib.dll').read_bytes():
        raise ValueError('This renderer does not support --medium-debug')
    requested = a.target
    target = 30 if a.capture else a.target or 0
    a.target = target
    height = a.width*9//16
    args = [exe,'--savepath',folder.as_posix(),'--configfile','host.txt','--windowed']
    cfg = dict(fullscreen='false',window_w=a.width,window_h=height,vsync='false',
               rt64_upscaler=0,rt64_res_scale=100,rt64_target_fps=target or 240,rt64_gi='true',
               rt64_sphere_lights='true',rt64_denoiser='true',rt64_max_lights=6)
    if a.test:
        if not a.natural:
            args.append('--skip-intro')
        cfg['master_volume']=0
    configure(folder/'host.txt',cfg,requested if not a.test else None)
    env = {k:v for k,v in os.environ.items() if not k.startswith(('SM64RT_', 'HOST_'))}
    extras = dict(HOST=1,LIVE=1,DENOISE=1,RUN=str(folder/'gpu'),SPLIT_PASS='gi',
                  MODE='single' if a.single else 'adaptive',MASTER=master,WIDTH=a.width,HEIGHT=height,
                  DI=1,GI=a.gi,BOUNCES=a.bounces or 0,REFLECTIONS=2,FRAMES=max(120,a.capture),CAPTURE_EVERY=a.capture,PRESENT='tearing')
    if a.glossy:
        extras['GLOSSY']=1
    if a.material_pt:
        extras['MATERIAL_PT']=1
        if a.medium_debug:
            extras['MEDIUM_DEBUG']=1
    if a.batch_history:
        extras['BATCH_HISTORY']=1
    if a.audit_import:
        extras['AUDIT_IMPORT']=1
    if a.audit_primary:
        extras['AUDIT_PRIMARY']=1
    if a.audit_filter:
        extras['AUDIT_FILTER']=1
    if a.audit_health:
        extras['AUDIT_HEALTH']=1
    if a.audit_history:
        extras['AUDIT_HISTORY']=1
    if a.audit_entry_history:
        extras['AUDIT_ENTRY_HISTORY']=1
    if a.audit_devices:
        extras['AUDIT_DEVICES']=1
    if a.audit_bindings:
        extras['AUDIT_SLOTS']=1
    if a.audit_camera:
        extras['AUDIT_CAMERA']=1
    if a.audit_textures:
        env['HOST_TEXTURE_TRACE']='1'
    if a.level_camera:
        extras['LEVEL_CAMERA']=1
    if a.packed_gi:
        extras['PACKED']=1
    if a.round_gi:
        extras['ROUND_GI']=1
    if a.fast_rebalance:
        extras['FAST_REBALANCE']=1
    if a.capture_start:
        extras['CAPTURE_START']=a.capture_start
    if worker:
        extras.update(WORKER=worker)
        if a.partition=='adaptive':
            extras.update(SPLIT=25,SEGMENTS=4,LOCAL_PRIMARY=1,WIDE=1,POSE=1,STREAM=int(not a.no_stream))
        elif a.partition.startswith('stripe'):
            extras.update(MODE='stripe',STRIPE=int(a.partition[6:]))
        elif a.partition=='bottom':
            extras.update(MODE='bottom',SPLIT=a.worker_percent,LOCAL_PRIMARY=int(not a.full_primary))
            if a.copy_segments is not None:
                extras['SEGMENTS']=a.copy_segments
            if a.direct_copy:
                extras['DIRECT_COPY']=1
        else:
            extras.update(MODE='sample')
    if a.window_width:
        extras['SCALED_WINDOW']=1
        env['HOST_WINDOW_WIDTH']=str(a.window_width)
        if a.cycle_window:
            env['HOST_CYCLE_WINDOW']='1'
    env.update({'SM64RT_'+k:str(v) for k,v in extras.items()})
    if not target:
        env['HOST_UNCAPPED']='1'
    if a.borderless:
        env['HOST_BORDERLESS']='1'
    if a.cycle_borderless:
        env['HOST_CYCLE_BORDERLESS']='1'
    if a.fixed_work:
        env['HOST_FIXED_WORK']='1'
    if a.realtime:
        env['HOST_REALTIME']='1'
        if a.test:
            env['HOST_LOGIC_TRACE']=str(folder/'logic.csv')
    if a.test:
        env.update(SDL_AUDIODRIVER='dummy',HOST_TRACE=str(folder/'frames.csv'),HOST_TICKS=str(a.ticks))
        if stop_file:
            env['HOST_TEST_STOP']=str(stop_file)
        if a.scene:
            env['HOST_SCENE']=a.scene
        if a.capture:
            env.update(HOST_LOCKSTEP='1')
            if a.audit_resources:
                env['HOST_RESOURCE_TRACE']=str(folder/'resources.csv')
            if a.audit_bindings:
                env['HOST_BINDING_TRACE']=str(folder/'bindings.csv')
        if a.snapshot_gap is not None:
            env.update(HOST_SNAPSHOT_GAP=str(a.snapshot_gap),HOST_LOGIC_TRACE=str(folder/'logic.csv'))
        if a.no_warmup:
            env.update(HOST_NO_WARMUP='1')
    info = dict(revision=REVISION,options=vars(a),config=cfg,experiment=extras,fallback=fallback,
                worker_probe=probe,adapter_pci=pci,
                binaries={p.name:hashlib.sha256(p.read_bytes()).hexdigest()
                          for p in (exe,exe.with_name('rt64lib.dll'),exe.parent/'res/base.zip')})
    if a.audit_resources:
        info['texture_probe'] = not a.no_warmup
    if a.audit_bindings:
        info['binding_trace_version'] = 2
    if not a.capture:
        info['entry_snapshot'] = 'current'
    if a.audit_camera:
        info['entry_view_trace'] = True
    if not a.fixed_work:
        info['entry_cut_trace'] = True
    (folder/'plan.json').write_text(json.dumps(info,indent=2))
    print(folder,master,worker,flush=True)
    with (folder/'out.log').open('wb') as stdout, (folder/'err.log').open('wb') as stderr:
        run = subprocess.run(args,cwd=exe.parent,env=env,stdout=stdout,stderr=stderr,
                             timeout=60+a.ticks*(0.6 if a.bounces else 1/12) if a.test else None)
    (folder/'exit.txt').write_text(str(run.returncode))
    run.check_returncode()


if __name__ == '__main__':
    main()

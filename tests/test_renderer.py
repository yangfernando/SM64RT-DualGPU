"""Contract tests across generated RT64, portable scheduling and report readers."""
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from tools.dev import run, prepare, smoke
from tools.validation.images import image_report
from tools.validation.performance import performance
from src.renderer import patch_rt64

ARGS = ['fixture', '--master', '00000000-00000001', '--worker', '00000000-00000002',
        '--width', '67', '--height', '135', '--warmup', '1', '--frames', '7']
ROOT = run.ROOT
FIXTURE = ROOT / 'build' / ('replay_fixture.exe' if os.name == 'nt' else 'replay_fixture')


class Replay(unittest.TestCase):
    def test_path_gi_applies_to_every_job_and_has_distinct_metadata(self):
        opts = ARGS+['--split-pass','gi','--gi','8','--modes','pose-stream','--capture-every','1']
        legacy = run.parse(opts)
        self.assertTrue(all('BOUNCES' not in job for _,_,job in run.plan(legacy)))
        self.assertNotIn('bounces',run.metadata(legacy,'v'))
        labels = {run.metadata(legacy,'v')['settings']}
        for depth in range(1,9):
            args = run.parse(opts+['--bounces',str(depth),'--audit-rows'])
            self.assertTrue(all(job['BOUNCES']==depth for _,_,job in run.plan(args)))
            meta = run.metadata(args,'v')
            self.assertEqual(meta['bounces'],depth)
            labels.add(meta['settings'])
        self.assertEqual(len(labels),9)

    def test_path_gi_rejections(self):
        with contextlib.redirect_stderr(io.StringIO()):
            for extra in ([],['--split-pass','gi','--bounces','9'],['--split-pass','gi','--bounces','0'],
                          ['--split-pass','gi','--gi','0'],['--split-pass','gi','--reference-run','old'],
                          ['--split-pass','gi','--capture-every','1','--client-run','old']):
                with self.assertRaises(SystemExit):
                    run.parse(ARGS+['--bounces','2']+extra)

    def test_row_replay_matches_across_modes_and_keeps_reference_unsplit(self):
        opts = ARGS+['--split-pass','gi','--capture-every','1','--modes','adaptive-full','adaptive-wide','stream']
        profile = '92,93,94,95,96,97,98,99'
        a = run.parse(opts+['--capture-splits',profile])
        jobs = run.plan(a)
        self.assertEqual(len(jobs),6)
        for _,name,cfg in jobs[:3]:
            self.assertNotIn('CAPTURE_SPLITS',cfg)
        for _,name,cfg in jobs[3:]:
            self.assertEqual(cfg['CAPTURE_SPLITS'],profile)
            self.assertEqual(cfg['SEGMENTS'],4)
            self.assertEqual(bool(cfg.get('LOCAL_PRIMARY')),name!='adaptive-full')
            self.assertEqual(bool(cfg.get('STREAM')),name=='stream')
        self.assertEqual(run.parse(opts+['--capture-splits','72']).capture_splits,[72]*8)
        self.assertNotIn('CAPTURE_SPLITS',run.plan(run.parse(opts))[-1][2])

    def test_row_audit(self):
        opts = ARGS+['--split-pass','gi','--capture-every','1','--modes','pose-stream','--audit-rows']
        jobs = run.plan(run.parse(opts))
        self.assertEqual([o.get('AUDIT_ROWS',0) for _,_,o in jobs],[0,0,0,1])
        pos = run.plan(run.parse(opts+['--audit-positions']))
        self.assertEqual([o.get('AUDIT_POSITIONS',0) for _,_,o in pos],[0,0,0,1])
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                run.parse(opts[:-1]+['--audit-positions'])
            for extra in (['--capture-every','0'],['--frames','13'],['--modes','bottom25fast'],
                          ['--reference-run','old'],['--client-run','old']):
                with self.assertRaises(SystemExit):
                    run.parse(opts+extra)

    def test_invalid_row_replay(self):
        options = ARGS+['--split-pass','gi','--capture-every','1','--modes','stream']
        with contextlib.redirect_stderr(io.StringIO()):
            for value in ('0','6','129','135','-1','1,2','12,','+27','42.0',''):
                with self.assertRaises(SystemExit):
                    run.parse(options+['--capture-splits',value])
            for extra in (['--capture-every','0'],['--capture-every','2'],['--frames','128'],
                          ['--modes','pose-stream'],['--reference-run','old'],['--client-run','old']):
                with self.assertRaises(SystemExit):
                    run.parse(options+['--capture-splits','90']+extra)

    def test_gi_plan(self):
        a = run.parse(ARGS+['--split-pass','gi','--present','tearing','--modes','fixed40','stripe64'])
        self.assertIn('split-gi-present-tearing', run.metadata(a,'fixture')['settings'])
        for _, _, opt in run.plan(a):
            self.assertEqual((opt['SPLIT_PASS'],opt['PRESENT']), ('gi','tearing'))
        with contextlib.redirect_stderr(io.StringIO()):
            for bad in (['--gi','0'],['--denoise'],['--modes','packed50'],['--modes','sample']):
                with self.assertRaises(SystemExit):
                    run.parse(ARGS+['--split-pass','gi']+bad)

    def test_choose_display(self):
        table = ('index,luid,primary_display,device8_fl12_1_dxr\n'
                 '1,00000000-00000001,0,1\n3,00000000-00000002,1,1\n')
        m,w = smoke.choose(table)
        self.assertEqual((m['index'],w['index']), ('3','1'))
        with self.assertRaises(ValueError):
            smoke.choose(table+'4,another,0,1\n')
        with self.assertRaises(ValueError):
            smoke.choose(table.replace(',1,1', ',0,1'))
        extra = table + '4,00000000-0000000A,0,1\n5,00000000-0000000B,0,0\n'
        m,w = smoke.choose(extra, ARGS[4], '00000000-0000000a')
        self.assertEqual((m['index'],w['index']), ('3','4'))
        for pair in [(ARGS[4], None), (ARGS[4], ARGS[4]), (ARGS[2], ARGS[4]),
                     (ARGS[4], '00000000-0000000B')]:
            with self.assertRaises(ValueError):
                smoke.choose(extra, *pair)

    def test_plan_and_rejections(self):
        plan = run.plan(run.parse(ARGS))
        self.assertEqual(len(plan), 6)
        self.assertEqual([x[1] for x in plan], ['display','other','other','display','display','other'])
        with contextlib.redirect_stderr(io.StringIO()):
            for bad in (['--master', ARGS[4]], ['--modes','sample','--di','1'],
                        ['--capture-every', '8'], ['--modes','fixed25','fixed25'],
                        ['--height','64','--modes','stripe64']):
                with self.assertRaises(SystemExit):
                    run.parse(ARGS+bad)
        modes = [m for m,x in run.MODES.items() if x['MODE']!='adaptive' and not x.get('LOCAL_PRIMARY')]
        with contextlib.redirect_stdout(io.StringIO()) as stdout:
            run.main(ARGS+['--dry-run','--modes',*modes])
        cfg = json.loads(stdout.getvalue())
        self.assertEqual(cfg['kind'], 'plan')
        self.assertEqual(len(cfg['jobs']), (len(modes)+2)*3)

    def test_adaptive_settings(self):
        with contextlib.redirect_stderr(io.StringIO()):
            for args in (['--motion','--sweep'],['--modes','adaptive'],['--modes','bottom25fast']):
                with self.assertRaises(SystemExit):
                    run.parse(ARGS+args)
        a = run.parse(ARGS+['--split-pass','gi','--sweep','--modes','adaptive','bottom25fast','adaptive-wide'])
        self.assertEqual(run.metadata(a,'x')['replay'],'sample-v1-sweep250')
        for _, name, options in run.plan(a):
            self.assertEqual(options['SWEEP'],1)
            if name in a.modes:
                self.assertEqual((options['LOCAL_PRIMARY'],options['SEGMENTS']),(1,4))
                self.assertEqual(bool(options.get('WIDE')),name=='adaptive-wide')

    def test_pose_stream_plan(self):
        a = run.parse(ARGS+['--split-pass','gi','--swing','--modes','pose','stream','pose-stream'])
        self.assertEqual(run.metadata(a,'x')['replay'],'sample-v1-swing200')
        for _, name, options in run.plan(a):
            self.assertEqual(options['SWING'],1)
            self.assertEqual(bool(options.get('POSE')),name in ('pose','pose-stream'))
            self.assertEqual(bool(options.get('STREAM')),name in ('stream','pose-stream'))
        with contextlib.redirect_stderr(io.StringIO()):
            for args in (['--sweep','--swing'],['--modes','pose-stream']):
                with self.assertRaises(SystemExit):
                    run.parse(ARGS+args)

    @unittest.skipUnless(FIXTURE.is_file(), 'make portable first')
    def test_adaptive_boundary(self):
        with tempfile.TemporaryDirectory(dir=ROOT/'build') as d:
            root = Path(d)
            self.simulate(root,'--split-pass','gi','--capture-every','1','--modes','adaptive','adaptive-wide')
            frames = json.loads((root/'adaptive-ppm.json').read_text())['frames']
            self.assertEqual([f['split_y'] for f in frames],list(range(99,86,-2)))
            self.assertTrue(image_report(root/'adaptive-rgba16f.json',max_rmse=0,
                                         max_seam_rmse=0,max_temporal_rmse=0)['summary']['passed'])
            wide = json.loads((root/'adaptive-wide-ppm.json').read_text())['frames']
            self.assertEqual([f['split_y'] for f in wide],[80,59,38,17,7,7,7])
            self.assertTrue(image_report(root/'adaptive-wide-rgba16f.json',max_rmse=0,
                                         max_seam_rmse=0,max_temporal_rmse=0)['summary']['passed'])

    def simulate(self, root, *extra):
        a = run.parse(ARGS+list(extra))
        jobs = run.plan(a)
        splits = {}
        for prefix, _, opt in jobs:
            subprocess.run([FIXTURE, root/prefix, opt['MODE'], str(opt.get('SPLIT',50)),
                            str(opt.get('STRIPE',64)), str(opt.get('SEGMENTS',1)),
                            str(a.capture_every),str(opt.get('WIDE',0))], check=True)
            splits[prefix] = run.validate_job(a,root,prefix,opt)
        meta = dict(run.metadata(a,'fixture'),kind='synthetic')
        run.manifests(a,root,meta,jobs,splits)
        return a,jobs

    @unittest.skipUnless(FIXTURE.is_file(), 'make portable first')
    def test_cpu_to_performance(self):
        with tempfile.TemporaryDirectory(dir=ROOT/'build') as d:
            root = Path(d)
            a, jobs = self.simulate(root,'--modes','fixed25','fixed50','fixed75','dynamic',
                                    'stripe64','stripe128','segments2','segments3','segments4')
            r = performance([root/'manifest.json'])
            self.assertEqual(r['kind'],'synthetic')
            self.assertEqual(set(r['worst_scene_by_mode']),set(a.modes))
            with self.assertRaises(ValueError):
                run.validate_job(a, root, jobs[-1][0], jobs[0][2])

    @unittest.skipUnless(FIXTURE.is_file(), 'make portable first')
    def test_cpu_to_images(self):
        with tempfile.TemporaryDirectory(dir=ROOT/'build') as d:
            root = Path(d)
            a,_ = self.simulate(root,'--capture-every','1','--modes','dynamic','stripe128','bottom25')
            self.assertFalse((root/'manifest.json').exists())
            for mode in ('repeat','other',*a.modes):
                for fmt in ('ppm','rgba16f'):
                    report = image_report(root/f'{mode}-{fmt}.json',max_rmse=0,max_temporal_rmse=0)
                    self.assertTrue(report['summary']['passed'])
                    self.assertEqual(report['summary']['consecutive_frame_pairs'],6)
                    self.assertEqual(report['summary']['seam_frames'],7 if mode in ('dynamic','bottom25') else 0)
            self.assertEqual(json.loads((root/'bottom25-ppm.json').read_text())['frames'][0]['split_y'], 101)


@unittest.skipUnless((prepare.source.SRC/'src/RT64.sln').is_file(), 'source checkout unavailable')
class Integration(unittest.TestCase):
    @unittest.skipUnless(os.name=='nt' and shutil.which('cl.exe'), 'requires the MSVC x64 environment')
    def test_tlas_upload_bytes(self):
        helper = prepare.source.SRC/'src/rt64lib/contrib/nv_helpers_dx12/TopLevelASGenerator.cpp'
        original = helper.read_text(encoding='utf-8')
        start = original.index('  // Copy the descriptors in the target descriptor buffer')
        end = original.index('  // If this in an update operation',start)
        body = original[start:end]
        with tempfile.TemporaryDirectory(dir=ROOT/'build') as d:
            tmp = Path(d)
            (tmp/'original.inc').write_text(body,encoding='utf-8')
            (tmp/'staged.inc').write_text(patch_rt64.tlas_cpp(body),encoding='utf-8')
            subprocess.run(['cl.exe','/nologo','/std:c++17','/EHsc','/utf-8','/O2','/I',tmp,
                            ROOT/'tests/tlas_upload.cpp'],cwd=tmp,check=True)
            subprocess.run([tmp/'tlas_upload.exe'],cwd=tmp,check=True)

    def test_patch_copy(self):
        src = prepare.source.SRC/'src'
        with self.assertRaises(ValueError):
            patch_rt64.apply(src)
        with tempfile.TemporaryDirectory(dir=ROOT/'build') as d:
            tmp = Path(d)
            for name in ['rt64lib/private', 'rt64lib/shaders','rt64lib/contrib/nv_helpers_dx12','sample']:
                (tmp/name).mkdir(parents=True)
                for f in (src/name).glob('*'):
                    if f.suffix in ('.h','.cpp','.hlsl','.hlsli') and f.is_file():
                        shutil.copyfile(f,tmp/name/f.name)
            patch_rt64.apply(tmp)
            lib = tmp/'rt64lib/private'
            view = (lib/'rt64_view.cpp').read_text()
            self.assertLess(view.index('srvDesc.RaytracingAccelerationStructure.Location ='),
                            view.index('devices.bvh('))
            self.assertLess(view.index('devices.bvh('),
                            view.index('CreateShaderResourceView(nullptr, &srvDesc, handle)'))
            self.assertLess(view.index('desc.HitGroupTable.StrideInBytes ='),
                            view.index('devices.dispatch('))
            self.assertLess(view.index('devices.dispatch('), view.index('DispatchRays(&desc)'))
            self.assertIn('XMMATRIX upper3x3 = inst.transform;',view)
            self.assertNotIn('XMMATRIX upper3x3 = current->',view)
            helper = tmp/'rt64lib/contrib/nv_helpers_dx12'
            tlas = (helper/'TopLevelASGenerator.cpp').read_text(encoding='utf-8')
            self.assertIn('m_cpuDescriptors;', (helper/'TopLevelASGenerator.h').read_text(encoding='utf-8'))
            order = ['m_cpuDescriptors.resize(', 'instanceDescs = m_cpuDescriptors.data()',
                     'instanceDescs[i].InstanceMask = 0xFF', 'updateOnly ? activeBytes',
                     'descriptorsBuffer->Map(0, &noRead', 'memcpy(upload, instanceDescs, activeBytes)',
                     'writtenBytes - activeBytes', 'descriptorsBuffer->Unmap(0, &written)',
                     'buildDesc.Inputs.InstanceDescs = descriptorsBuffer->GetGPUVirtualAddress()']
            self.assertEqual(sorted(order,key=tlas.index),order)
            self.assertEqual(tlas.count('descriptorsBuffer->Map('),1)
            self.assertNotIn('ZeroMemory(instanceDescs',tlas)
            device = (lib/'rt64_device.cpp').read_text()
            sample = (tmp/'sample/main.cpp').read_text()
            self.assertEqual(view.count('->DispatchRays(&desc);'),6)
            self.assertEqual(view.count('node.timer.begin(d3dCommandList,'),7)
            self.assertEqual(view.count('cpu.measure(cpu.instances,'),4)
            for name in ('tlas','heap','sbt','output'):
                self.assertEqual(view.count(f'cpu.measure(cpu.{name},'),1)
            for setting in ('upscalerQuality', 'upscalerResolutionOverride'):
                self.assertIn(f'{setting} = v;\n'
                              '        if (!mgpu::config().live || rtUpscaleMode != UpscaleMode::Bilinear || rtUpscaleActive)\n'
                              '            rtRecreateBuffers = true;', view)
            for trigger in ('resolutionScale = v;', 'rtUpscaleMode = v;'):
                self.assertIn(trigger + '\n\t\trtRecreateBuffers = true;', view)
            self.assertIn('void RT64::View::resize() {\n\trtRecreateBuffers = true;', view)
            self.assertIn('createOutputBuffers();\n\tcreateGlobalParamsBuffer();', view)
            draw = device[device.index('void RT64::Device::draw('):]
            markers = ['node.cpu.begin(', 'node.cpu.measure(node.cpu.rtpso,',
                       'experiment().begin(', 'scene->update();', 'node.cpu.record =',
                       'scene->render(deltaTimeMs);', 'postRender(vsyncInterval);']
            self.assertEqual(sorted(markers,key=draw.index),markers)
            self.assertIn('if (node.cpu.draw) node.cpu.execute = mgpu::qpc();',device)
            order = ['if (node.worker && cfg.localPrimary) desc.Height = split.worker_rows;',
                     'if (node.worker) experiment.workerPrimaryRows = desc.Height;',
                     'mgpu::Primary','experiment.capture_primary','mgpu::Direct','mgpu::Indirect','experiment.stage_prefix',
                     'continueAfterSubmit','experiment.submit_prefix','desc.Height = tailRows',
                     'experiment.export_light','mgpu::Refract','mgpu::Reflect','experiment.merge',
                     'experiment.capture_light','mgpu::Post','// Compose the output buffer.']
            self.assertEqual(sorted(order,key=view.index),order)
            primary = (tmp/'rt64lib/shaders/PrimaryRayGen.hlsl').read_text(encoding='utf-8')
            self.assertIn('getHitBufferIndex(hit, localIndex, DispatchRaysDimensions().xy)',primary)
            self.assertIn('uint2 launchDims = (uint2)resolution.xy;',primary)
            self.assertIn('mgpuGlobalRow(localIndex.y, DispatchRaysDimensions().y)',primary)
            self.assertIn('if (node.worker && cfg.localPrimary) desc.Height = split.worker_rows;',view)
            self.assertIn('if (!node.worker || !cfg.localPrimary) {',view)
            self.assertIn('globalParamsBufferData.mgpuAuditPrimary = experiment.audit_primary()',view)
            self.assertIn('if (mgpuAuditPrimary != 0u) gDepth[launchIndex] = resDepth;',primary)
            self.assertLess(view.index('experiment.capture_primary'), view.index('if (!node.worker || !cfg.localPrimary) {'))
            self.assertIn('mgpuIsWorker != 0u && DispatchRaysDimensions().y != launchDims.y',primary)
            self.assertIn('frame % 250u',sample)
            gi = (tmp/'rt64lib/shaders/IndirectRayGen.hlsl').read_text(encoding='utf-8')
            self.assertIn("globalParamsBufferData.mgpuBounces = cfg.active ? cfg.bounces : 0u",view)
            self.assertIn("bounce <= mgpuBounces",gi)
            self.assertIn("ptIntegrate(launchIndex, localIndex",gi)
            self.assertIn("getHitBufferIndex(h, localIndex, DispatchRaysDimensions().xy)",gi)
            self.assertIn("nextBeta /= survive",gi)
            self.assertIn("globalParamsBufferData.mgpuGlossy = cfg.glossy ? 1u : 0u",view)
            self.assertIn("ptDirect(p, n, id, lobe, nextDir, more, rng)",gi)
            self.assertIn("mgpuGlossy != 0u",gi)
            self.assertIn("gHitSpecular[index].rgb",gi)
            self.assertIn("getHitBufferIndex(hit, localIndex, launchDims)", gi)
            self.assertEqual(gi.count("gIndirectLightAccum[outputIndex]"), 3)
            self.assertIn("giReproject && mgpuWorkerRows == 0u",gi)
            self.assertIn("mgpuBatchHistory = cfg.batchHistory ? 1u : 0u",view)
            self.assertIn("giReproject && mgpuWorkerRows == 0u && mgpuBatchHistory == 0u",gi)
            self.assertLess(gi.index("mgpuLegacyGI(launchIndex, localIndex, outputIndex);"),
                            gi.index("pathHistory = mgpuBatchHistory != 0u && giReproject;"))
            self.assertIn("gNormal[launchIndex].xyz, gPrevNormal[p].xyz",gi)
            self.assertIn("!all(prior < resolution.xy)",gi)
            self.assertLess(view.index('experiment.merge'),view.index('experiment.capture_history'))
            self.assertLess(view.index('experiment.capture_light('),view.index('experiment.filterAudit.begin('))
            self.assertLess(view.index('experiment.filterAudit.begin('),view.index('experiment.filterAudit.dispatch('))
            self.assertLess(view.index('experiment.filterAudit.dispatch('),view.index('experiment.finish_filter('))
            self.assertLess(view.index('experiment.finish_filter('),view.index('// Compose the output buffer.'))
            self.assertEqual(view.count('filterAudit.descriptor('),2)
            self.assertEqual(view.count('filterAudit.composition('),1)
            self.assertLess(view.index('experiment.capture_history'),view.index('DispatchRays(&historyDesc)'))
            self.assertIn('rtIndirectLightAccum[rtSwap ? 0 : 1].Get(), rtFlow.Get()',view)
            self.assertLess(view.index('DispatchRays(&historyDesc)'),view.index('experiment.capture_light'))
            self.assertIn("rtSkipReprojection = true;",view)
            self.assertEqual((lib/'rt64_shader.cpp').read_text(encoding='utf-8').count("mgpuGlobalRow("),2)
            self.assertIn("DXGI_PRESENT_ALLOW_TEARING", device)
            self.assertIn("if (!mgpu::creating_worker())", device)
            self.assertIn("mgpuRowOffset = split.worker_rows ? split.global_y", view)
            self.assertIn("if (cfg.dual && experiment.measuring())", view)
            self.assertIn("pairedWorker->resetCommandList()", device)
            self.assertIn('!mgpu::number("SM64RT_HOST_FRAME"', device)
            self.assertIn("if (!node.worker || cfg.splitGI)", view)
            self.assertIn("if (!node.worker || !cfg.splitGI)", view)
            self.assertLess(device.index('experiment().send()'),device.index('->Present('))
            self.assertIn('if (node.worker && !d3dCommandListOpen)',device)
            self.assertEqual(sample.count('drawOne(frame);'),2)
            self.assertEqual(sample.count('RT64.lib.DrawDevice('),1)
            for f in [lib/'rt64_device.cpp',lib/'rt64_view.cpp',tmp/'sample/main.cpp',
                      *lib.glob('mgpu_pt_core/*.h'), *[lib/p.name for p in (ROOT/'src/renderer').glob('*.h')]]:
                self.assertNotIn(';\\n    ',f.read_text(),str(f))
            if os.name == 'posix':
                for header in ['Windows.h','windows.h']:
                    (tmp/header).write_text('#include "host_stubs.h"\n')
                subprocess.run([os.environ.get('CXX','g++'),'-std=c++17','-DNDEBUG','-fsyntax-only',
                                '-I',tmp,'-I',ROOT/'tests','-I',src/'sample/contrib',
                                '-I',src/'rt64lib/public',tmp/'sample/main.cpp'], check=True)
            with self.assertRaises(ValueError):
                patch_rt64.apply(tmp)

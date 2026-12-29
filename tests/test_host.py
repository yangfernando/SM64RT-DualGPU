import unittest
import contextlib
import io
from unittest.mock import patch
import json
import struct
import subprocess
import tempfile
from pathlib import Path
from tools.host.live import configure, select_adapters, capture_ticks, probe_transfer, adapters, check_snapshot_gap
from tools.host.run import summarize, stock_identity
from tools.host.check_live import verify, check_clock, check_realtime, check_window, check_quality, check_borderless
from tools.host.benchmark import ratio, windows, load_run, window_stats, window_timings
from tools.host.check_live import check_worker_probe, balance_report, check_pass, verify_gap, recovery_events
from tools.host.soak import validate as validate_soak, memory_summary, committed_lines, audit_pairs
from tools.host import live
from tools.host.check_live import check_batch_history


class BatchHistoryReference(unittest.TestCase):
    def test_legacy_script_only(self):
        opts = dict(test='fixture', single=True, capture=60, batch_history=True)
        exp = dict(MODE='single', BOUNCES=0, DENOISE=1, BATCH_HISTORY=1)
        check_batch_history(opts, exp)
        check_batch_history({}, {})
        for field,value in [('test',None),('single',False),('natural',True),('capture',0),
                            ('bounces',1),('batch_history',False),('batch_history',1)]:
            with self.assertRaises(ValueError):
                check_batch_history({**opts,field:value}, exp)
        for field,value in [('MODE','adaptive'),('BOUNCES',1),('DENOISE',0),
                            ('BATCH_HISTORY',0),('BATCH_HISTORY',True)]:
            with self.assertRaises(ValueError):
                check_batch_history(opts, {**exp,field:value})


COMPARATOR = Path(__file__).resolve().parents[1]/'build/compare.exe'


class StockIsolation(unittest.TestCase):
    def test_check_does_not_replace_mismatched_library(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            out = root/'build/us_pc'
            (out/'res').mkdir(parents=True)
            packaged = root/'lib/rt64/rt64lib.dll'
            packaged.parent.mkdir(parents=True)
            packaged.write_bytes(b'original')
            for name in ('host_probe.exe','sm64.us.f3dex2e.exe','rt64lib.dll','res/base.zip'):
                (out/name).write_bytes(b'original')
            baseline = stock_identity(out)
            self.assertEqual(len(baseline),4)
            (out/'res/base.zip').write_bytes(b'changed')
            self.assertNotEqual(stock_identity(out),baseline)
            (out/'rt64lib.dll').write_bytes(b'experiment')
            with self.assertRaisesRegex(ValueError,'Stock DLL differs'):
                stock_identity(out)
            self.assertEqual((out/'rt64lib.dll').read_bytes(),b'experiment')
            self.assertEqual(packaged.read_bytes(),b'original')


@unittest.skipUnless(COMPARATOR.exists(),'Windows host image comparator is not built')
class TemporalComparison(unittest.TestCase):
    def compare_gi(self,reference,test):
        self.assertEqual(len(reference),len(test))
        with tempfile.TemporaryDirectory() as tmp:
            def write(name,pixels):
                path=Path(tmp)/name
                path.with_suffix('.ppm').write_bytes(
                    f'P6\n{len(pixels)} 1\n255\n'.encode()+bytes(3*len(pixels)))
                path.with_suffix('.rgba16f').write_bytes(
                    b''.join(struct.pack('<4e',*rgb,4) for rgb in pixels))
                return path
            args=[COMPARATOR,write('ref',reference),write('test',test),str(len(reference)),'1','0','2']
            return json.loads(subprocess.check_output(args))

    def test_hdr_counts_pixels_and_measures_all_reference_highlight_channels(self):
        ref=[(2,.5,-.5),(1,-.5,-.25),(1,1,1.5),(0,-0.,1)]
        test=[(1,0,.5),(5,-.25,-.25),(0,2,1.25),(-1,-2,1)]
        m=self.compare_gi(ref,test)
        self.assertEqual((m['gi_ref_peak'],m['gi_test_peak']),(2,5))
        self.assertEqual((m['gi_negative_ref_pixels'],m['gi_negative_test_pixels']),(2,2))
        self.assertEqual((m['gi_hdr_pixels'],m['gi_hdr_lost'],m['gi_hdr_gained']),(2,1,1))
        # Only pixels 0 and 2 qualify. The largest error is outside that mask.
        self.assertAlmostEqual(m['gi_hdr_rmse'],((2.25+2.0625)/6)**.5)
        self.assertEqual((m['gi_hdr_max'],m['gi_max']),(1,4))

    def test_hdr_strict_boundary_and_empty_reference_mask(self):
        one=[(1,1,1)]
        bright=[(1,1,1+1/1024)]
        m=self.compare_gi(one,bright)
        self.assertEqual((m['gi_hdr_pixels'],m['gi_hdr_lost'],m['gi_hdr_gained']),(0,0,1))
        self.assertIsNone(m['gi_hdr_rmse'])
        self.assertIsNone(m['gi_hdr_max'])
        self.assertAlmostEqual(m['gi_luma_bias'],.0722/1024)
        self.assertIsNone(m['gi_hdr_luma_bias'])
        self.assertIsNone(m['gi_hdr_ref_luma'])
        self.assertEqual((m['gi_hdr_darker'],m['gi_hdr_brighter']),(0,0))
        self.assertEqual(m['gi_max'],1/1024)
        m=self.compare_gi(bright,one)
        self.assertEqual((m['gi_hdr_pixels'],m['gi_hdr_lost'],m['gi_hdr_gained']),(1,1,0))
        self.assertAlmostEqual(m['gi_hdr_luma_bias'],-.0722/1024)
        self.assertAlmostEqual(m['gi_hdr_ref_luma'],1+.0722/1024)
        self.assertEqual((m['gi_hdr_darker'],m['gi_hdr_brighter']),(1,0))
        self.assertEqual(m['gi_hdr_max'],1/1024)
        m=self.compare_gi(bright,bright)
        self.assertEqual((m['gi_hdr_rmse'],m['gi_hdr_max']),(0,0))

    def test_linear_luma_bias_is_dual_minus_reference(self):
        ref=[(2,0,0),(0,2,0),(0,0,2),(1,1,1)]
        test=[(1,0,0),(0,2.5,0),(0,0,2),(0,0,0)]
        m=self.compare_gi(ref,test)
        # A lost red highlight and brighter green highlight give a positive
        # highlight bias. The fourth pixel reverses the full-frame sign.
        self.assertAlmostEqual(m['gi_luma_bias'],(-.2126+.5*.7152-1)/4)
        self.assertAlmostEqual(m['gi_hdr_luma_bias'],(-.2126+.5*.7152)/3)
        self.assertAlmostEqual(m['gi_hdr_ref_luma'],2/3)
        self.assertEqual((m['gi_hdr_darker'],m['gi_hdr_brighter']),(1,1))

    def test_equal_brightness_with_different_colors_counts_neither_direction(self):
        m=self.compare_gi([(361,0,0)],[(0,0,1063)])
        self.assertEqual(m['gi_hdr_pixels'],1)
        self.assertEqual((m['gi_hdr_darker'],m['gi_hdr_brighter']),(0,0))
        self.assertEqual((m['gi_luma_bias'],m['gi_hdr_luma_bias']),(0,0))
        self.assertAlmostEqual(m['gi_hdr_ref_luma'],361*.2126)

    def test_gi_maxima_for_negative_only_images_are_signed(self):
        m=self.compare_gi([(-3,-1,-2)],[(-5,-4,-6)])
        self.assertEqual((m['gi_ref_peak'],m['gi_test_peak']),(-1,-4))
        self.assertEqual((m['gi_negative_ref_pixels'],m['gi_negative_test_pixels']),(1,1))
        self.assertEqual(m['gi_max'],4)
        self.assertIsNone(m['gi_hdr_rmse'])

    def test_motion_cancels_but_moving_seam_error_does_not(self):
        # 96 rows. Previous boundary at 16, current at 80. The only error
        # occurs at row 10, which is covered solely by the previous seam.
        with tempfile.TemporaryDirectory() as tmp:
            def write(name,color,offset):
                path=Path(tmp)/name
                rgb=bytearray([color]*96*8*3)
                rgb[10*8*3]+=offset
                path.with_suffix('.ppm').write_bytes(b'P6\n8 96\n255\n'+rgb)
                path.with_suffix('.rgba16f').write_bytes(struct.pack('<eeee',.1,.2,.3,4)*96*8)
                return path
            a,b=write('a',100,0),write('b',100,0)
            c,d=write('c',30,0),write('d',30,2)
            args=[COMPARATOR,a,b,'8','96','80','2','0',c,d,'16']
            m=json.loads(subprocess.check_output(args))
            self.assertEqual(m['rgb_max'],0)
            self.assertEqual(m['history_max'],0)
            self.assertAlmostEqual(m['temporal_rmse'],2/(8*96*3)**.5)
            self.assertAlmostEqual(m['seam_temporal_rmse'],2/(8*64*3)**.5)
            self.assertEqual(m['gi_temporal_rmse'],0)
            args[-2]=c
            self.assertEqual(json.loads(subprocess.check_output(args))['temporal_rmse'],0)


class LiveTrace(unittest.TestCase):
    def test_worker_probe_plan_matches_launch(self):
        opts=dict(single=False,probe_worker=True,width=3840)
        record=dict(ok=True,master='a',worker='b',frames=4,segments=4,case='4k')
        plan=dict(options=opts,experiment=dict(MASTER='a',WORKER='b'),worker_probe=record)
        check_worker_probe(plan)
        for key,bad in [('case','1080p'),('worker','a'),('ok',False),('segments',1),('frames',3)]:
            with self.assertRaises(ValueError):
                check_worker_probe(dict(plan,worker_probe={**record,key:bad}))


    def test_worker_probe_failure_never_changes_benchmark_device(self):
        table='index,luid,primary_display,device8_fl12_1_dxr\n0,a,1,1\n2,b,0,1\n'
        inventory='luid,name,render_pci\na,gpu,01:00.0\nb,gpu,03:00.0\n'
        with patch('tools.host.live.subprocess.check_output',side_effect=[table,inventory]*3), \
                patch('tools.host.live.probe_transfer',side_effect=subprocess.TimeoutExpired('probe',30)) as probe:
            with self.assertRaisesRegex(RuntimeError,'preflight failed'):
                adapters(False,False,1920)
            master,worker,log,pci=adapters(False,True,1920)
            self.assertEqual((master,worker,log['ok'],log['worker']),('a',None,False,'b'))
            self.assertEqual(pci,dict(master='01:00.0',worker=None))
            self.assertEqual(adapters(False,True)[1:3],('b',None))
            self.assertEqual(probe.call_count,2)

    def test_transfer_probe_checks_slot_wrap_and_identity(self):
        headers='case,mode,master_luid,worker_luid,frame,slot,format,segments,width,height,rows,verified\n'
        base=headers+''.join(f'1080p,verify,a,b,{i+4},{i%3},rgba16f,4,1920,1080,540,1\n' for i in range(4))
        active=dict(a=dict(index='0'),b=dict(index='2'))
        with patch('tools.host.live.subprocess.run') as run:
            run.return_value=subprocess.CompletedProcess([],0,stdout=base)
            self.assertEqual(probe_transfer(active,'a','b',1920)['frames'],4)
            buses=dict(a=dict(index='0',render_pci='01:00.0'),b=dict(index='2',render_pci='03:00.0'))
            with self.assertRaises(ValueError):
                probe_transfer(dict(buses,b=active['b']),'a','b',1920)
            with self.assertRaises(ValueError):
                probe_transfer(buses,'a','b',1920)
            extended=base.replace('verified\n','verified,master_pci,worker_pci\n').replace('540,1\n','540,1,01:00.0,03:00.0\n')
            run.return_value=subprocess.CompletedProcess([],0,stdout=extended)
            self.assertEqual(probe_transfer(buses,'a','b',1920)['frames'],4)
            run.return_value=subprocess.CompletedProcess([],0,stdout=extended.replace('03:00.0','01:00.0'))
            with self.assertRaises(ValueError):
                probe_transfer(buses,'a','b',1920)
            for bad in [base.replace('7,0','7,1'),base.replace('a,b','b,a'),
                        base.replace('540,1','540,0'),base.splitlines()[0]]:
                run.return_value=subprocess.CompletedProcess([],0,stdout=bad)
                with self.assertRaises(ValueError):
                    probe_transfer(active,'a','b',1920)

    def test_borderless_transitions(self):
        opts = dict(width=3840,borderless=False)
        log = ('Host borderless tick=245 before=0 after=1 width=3840 height=2160 ok=1\n'
               'Host borderless tick=300 before=1 after=0 width=3840 height=2160 ok=1\n')
        self.assertEqual([e['after'] for e in check_borderless(log,opts)],[1,0])
        for bad in [log+log,log.splitlines()[0],log.replace('3840','1920'),
                    log.replace('ok=1','ok=0'),log.replace('tick=245','tick=246')]:
            with self.assertRaises(ValueError):
                check_borderless(bad,opts)
        with self.assertRaises(ValueError):
            check_borderless(log,dict(opts,borderless=True))

    def test_quality_rejects_bad_frame_despite_correct_gi(self):
        frame=dict(tick=240,ssim=1.,rgb_max=0,gi_rmse=0.,history_max=0)
        check_quality([frame],exact=True)
        check_quality([dict(frame,ssim=.9998,rgb_max=1)])
        for value in [.12,float('nan')]:
            with self.assertRaises(ValueError):
                check_quality([frame,dict(frame,tick=360,ssim=value)])
        for field in ['rgb_max','gi_rmse','history_max']:
            with self.assertRaises(ValueError):
                check_quality([{**frame,field:.0001}],exact=True)


    def test_transport_comparisons_reject_uncontrolled_inputs(self):
        fixed = ['--test','test-transport','--fixed-work']
        bottom = ['--partition','bottom']
        invalid = [['--no-stream'], ['--test','test-transport','--no-stream'],
                   ['--direct-copy'],fixed+['--direct-copy'],bottom+['--test','test-transport','--direct-copy'],
                   fixed+['--full-primary'],fixed+['--copy-segments','4'],
                   fixed+bottom+['--no-stream'],fixed+bottom+['--copy-segments','2'],
                   fixed+['--single','--no-stream'],['--test','test-transport','--natural',
                                                       '--capture','60','--no-stream']]
        with patch.object(live,'adapters',side_effect=AssertionError('unexpected GPU access')):
            for args in invalid:
                with self.subTest(args=args), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                    live.main(args)

    def test_primary_audit_needs_scripted_dual_capture(self):
        option = ['--audit-primary']
        capture = option+['--capture','60']
        test = ['--test','test-primary']
        invalid = [capture,test+option,test+capture+['--natural'],test+capture+['--single'],
                   test+capture+['--partition','bottom','--bounces','4','--packed-gi']]
        with patch.object(live,'adapters',side_effect=AssertionError('unexpected GPU access')):
            for args in invalid:
                with self.subTest(args=args), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                    live.main(args)

    def test_import_audit_needs_scripted_dual_path_capture(self):
        capture = ['--audit-import','--capture','60','--bounces','4']
        test = ['--test','test-import']
        invalid = [capture, test+capture+['--natural'], test+capture+['--single'],
                   test+['--audit-import','--capture','60'],test+['--audit-import','--bounces','4']]
        with patch.object(live,'adapters',side_effect=AssertionError('unexpected GPU access')):
            for args in invalid:
                with self.subTest(args=args), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                    live.main(args)

    def test_packed_gi_excludes_unverified_paths(self):
        test = ['--test','test-pack','--packed-gi']
        bottom = ['--partition','bottom']
        capture = ['--capture','60','--bounces','4']
        valid = test+bottom+capture
        invalid = [test[:2]+bottom+capture+['--round-gi'],
                   test+capture, test+capture+['--partition','sample'],valid+['--audit-import'],
                   valid+['--natural'],valid+['--single'],test+bottom+['--fixed-work'],
                   test+bottom+['--bounces','4'],['--packed-gi']+bottom+capture]
        with patch.object(live,'adapters',side_effect=AssertionError('unexpected GPU access')):
            for args in invalid:
                with self.subTest(args=args), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                    live.main(args)

    def test_lockstep_capture_range(self):
        self.assertEqual(list(capture_ticks(552,90)),[90,180,270,360,450,540])
        self.assertEqual(list(capture_ticks(552,1,529)),list(range(529,553)))
        self.assertEqual(list(capture_ticks(552,5,531)),[531,536,541,546,551])
        for step,first in [(1,528),(0,530),(5,553),(-1,500),(1,0)]:
            with self.assertRaises(ValueError):
                capture_ticks(552,step,first)
    def test_soak_status_ignores_startup_and_partial_writes(self):
        samples=[dict(unix_s=i,used_mib=(200 if i<60 else 800 if i<120 else 832),
                      temp_c=48) for i in range(0,211,15)]
        self.assertIsNone(memory_summary(samples[:9])['delta_mib'])
        self.assertEqual(memory_summary(samples)['delta_mib'],32)
        self.assertEqual(list(committed_lines(['ok\n','partial'])),['ok\n'])

    def test_scaled_client_tracks_the_actual_cycle(self):
        opts = dict(width=3840,window_width=1280,cycle_window=True)
        rows = [dict(width=w,height=w*9//16) for w in (1280,1280,1920,1280)]
        self.assertEqual(check_window(rows,opts),[1280,1920,1280])
        with self.assertRaises(ValueError):
            check_window(rows[:-1],opts)
        rows[1]['height']=721
        with self.assertRaises(ValueError):
            check_window(rows,opts)

    def test_soak_clock_and_duration(self):
        run = dict(clock=dict(hz=30,missing_updates=0),temporal=7000,
                   held_scene=dict(name='bob',continuous_s=1800,duration_s=1840,
                                   fps=60,p99_ms=23,max_ms=68))
        self.assertEqual(validate_soak(run,'bob',1800)['held_s'],1800)
        for scene, length in [('jrb',1800),('bob',1801)]:
            with self.assertRaises(ValueError):
                validate_soak(run,scene,length)
        run['clock']['hz']=29.9
        with self.assertRaises(ValueError):
            validate_soak(run,'bob',1800)

    def test_worker_fallback_is_explicit(self):
        active={k:dict(primary_display='1' if k=='a' else '0') for k in 'abc'}
        cards=[dict(name='card',luid=k,render_pci=bus) for k,bus in zip('abc',['01','01','03'])]
        self.assertEqual(select_adapters(active,cards,False),('a','c'))
        self.assertEqual(select_adapters(active,cards[:2],False,True),('a',None))
        with self.assertRaises(RuntimeError):
            select_adapters(active,cards[:2],False)
        active['c']['primary_display']='1'
        with self.assertRaises(RuntimeError):
            select_adapters(active,cards,False,True)

    def test_realtime_mailbox(self):
        logic=[dict(tick=i,logic_ms=i*1000/30,level=6,area=1,in_level=i) for i in range(1,7)]
        rows=[dict(logic[i],sub=0,target=0,alpha=1) for i in (0,1,4,5)]
        report=check_realtime(rows,logic,6)
        self.assertAlmostEqual(report['hz'],30)
        self.assertEqual(report['replaced_snapshots'],2)
        self.assertEqual(report['snapshot_gaps'],dict(events=1,
                         longest=[dict(first=3,last=4,count=2)],
                         by_scene=[dict(level=6,area=1,count=2)]))
        with self.assertRaises(ValueError):
            check_realtime(rows,logic[1:],6)
        rows[1]['level']=16
        with self.assertRaises(ValueError):
            check_realtime(rows,logic,6)

    def test_realtime_gap_crosses_load_and_includes_initial_updates(self):
        scenes=[(0,0),(16,1),(16,2),(0,0),(6,1),(6,2)]
        logic=[dict(tick=i,logic_ms=i*1000/30,level=l,area=a,in_level=int(l!=0))
               for i,(l,a) in enumerate(scenes,1)]
        frames=[dict(t,sub=0,target=0,alpha=1) for t in logic]
        rows=[dict(frames[1],alpha=.5),dict(frames[1],sub=1),frames[-1]]
        report=check_realtime(rows,logic,6)
        self.assertEqual(report['replaced_snapshots'],4)
        self.assertEqual(report['missing_updates'],0)
        self.assertEqual(report['snapshot_gaps'],dict(events=2,
                         longest=[dict(first=3,last=5,count=3),dict(first=1,last=1,count=1)],
                         by_scene=[dict(level=0,area=0,count=2),dict(level=6,area=1,count=1),
                                   dict(level=16,area=2,count=1)]))
        self.assertEqual(check_realtime(frames,logic,6)['snapshot_gaps'],
                         dict(events=0,longest=[],by_scene=[]))
        with self.assertRaisesRegex(ValueError,'out-of-order'):
            check_realtime([frames[3],frames[1],frames[-1]],logic,6)

    def test_realtime_gap_count_is_not_limited_to_longest_five(self):
        logic=[dict(tick=i,logic_ms=i*1000/30,level=6,area=1,in_level=i) for i in range(1,15)]
        rows=[dict(t,sub=0,target=0,alpha=1) for t in logic[1::2]]
        gaps=check_realtime(rows,logic,14)['snapshot_gaps']
        self.assertEqual(gaps['events'],7)
        self.assertEqual([x['first'] for x in gaps['longest']],[1,3,5,7,9])
        self.assertEqual(gaps['by_scene'][0]['count'],7)

    def test_existing_play_config(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'host.txt'
            original = b'key_a 123\r\nrt64_target_fps 120\r\nmaster_volume 89\r\n'
            path.write_bytes(original)
            configure(path,{},None)
            self.assertEqual(path.read_bytes(),original)
            configure(path,{},240)
            self.assertEqual(path.read_bytes(),original.replace(b'120',b'240'))

    def setUp(self):
        self.opts = dict(width=3840, ticks=4, target=120, natural=False, capture=0, single=False)
        self.rows = [dict(frame=i,tick=i+1,key=8*(i+1),sub=0,in_level=20+i,level=16 if i<2 else 6,
                          area=1,reset=str(int(i%2==0)),width=3840,height=2160,target=120,demo=0,
                          interval_ms=10,draw_ms=8) for i in range(4)]
        self.gpu = [dict(key=r['key'],reset=r['reset'],temporal=str(i%2),resolve=str(i%2),
                         filter='1',gi_ms=4,worker_gi_ms=4,merge_ms=.03,copy_out_ms=.6,
                         copy_in_ms=.7,split_y=1200+i) for i,r in enumerate(self.rows)]

    def test_cross_level(self):
        r = verify(self.rows,self.gpu,self.opts)
        self.assertEqual(r['temporal'],2)
        self.assertEqual(r['split_range'],[1200,1203])
        self.assertEqual(r['gameplay']['fps'],100)
        self.assertEqual(len(r['entries']),2)
        self.assertEqual(r['pacing']['renders_per_update'],{1:4})

    def test_slow_entries_stay_in_active_and_keep_paired_timings(self):
        self.rows[0]['interval_ms']=130
        self.gpu[0]['worker_gi_ms']=51
        report=verify(self.rows,self.gpu,self.opts)
        self.assertEqual(report['active']['frames'],4)
        self.assertEqual(report['active']['max_ms'],130)
        self.assertEqual(report['after_entry']['frames'],2)
        self.assertEqual(report['after_entry']['max_ms'],10)
        self.assertEqual([e['frame'] for e in report['entries']],[0,2])
        self.assertEqual([e['gpu']['worker_gi_ms'] for e in report['entries']],[51,4])
        self.assertNotIn('pack_ms',report['entries'][0]['gpu'])

    def test_rate_recovery_matches_one_prior_sample_and_consumes_it(self):
        def gpu(gi,out,size,event='0'):
            return dict(worker_gi_ms=gi,copy_out_ms=out,payload_bytes=size,rate_recovered=event,
                        split_y=100,master_ready_ms=24,worker_ready_ms=10,pose_cut='0',reset='0')
        passes=[gpu(12,6,100),gpu(12,1,100),gpu(8,2,200,'1'),gpu(8,2,200)]
        active=[dict(tick=i) for i in range(10,14)]
        events=recovery_events(active,passes)
        self.assertEqual(events,[dict(tick=12,reference_tick=10,gi_rate_ratio=3,export_rate_ratio=6,
                                      split_y=100,next_split_y=100,next_gap_ms=14)])
        for i,changes in [(0,dict(worker_gi_ms=5)),(1,dict(pose_cut='1')),(1,dict(reset='1')),
                          (2,dict(worker_ready_ms=15)),(3,dict(rate_recovered='1'))]:
            invalid=passes.copy()
            invalid[i]=dict(passes[i],**changes)
            with self.assertRaisesRegex(ValueError,'Unsubstantiated fast rebalance'):
                recovery_events(active,invalid)
        passes[3]['reset']='1'
        self.assertNotIn('next_split_y',recovery_events(active,passes)[0])

    def test_rate_recovery_requires_matching_trace_and_no_reset(self):
        opts = dict(self.opts,partition='adaptive',fast_rebalance=True)
        passes = [dict(p,master_ready_ms='20',worker_ready_ms='7',serial=i+3,pose_cut='0',
                       payload_bytes=540*3840*8,pack_ms=0,worker_gi_ms=(1 if i==1 else 4),
                       copy_out_ms=(.1 if i==1 else .6),
                       split_y=1620,fast_rebalance='1',rate_recovered=str(int(i==1)))
                  for i,p in enumerate(self.gpu)]
        verify(self.rows,passes,opts)
        self.assertEqual(balance_report(self.rows,passes)['rate_recovery_ticks'],[2])
        for row,change in [(0,dict(rate_recovered='1')),(1,dict(pose_cut='1')),
                           (1,dict(rate_recovered='2')),(1,dict(fast_rebalance='0'))]:
            invalid=passes.copy()
            invalid[row]=dict(passes[row],**change)
            with self.assertRaisesRegex(ValueError,'fast rebalance'):
                verify(self.rows,invalid,opts)
        with self.assertRaisesRegex(ValueError,'fast rebalance'):
            verify(self.rows,passes,dict(opts,fast_rebalance=False))
        with self.assertRaisesRegex(ValueError,'fast rebalance'):
            verify(self.rows,self.gpu,opts)
        del passes[1]['payload_bytes']
        with self.assertRaisesRegex(ValueError,'fast rebalance'):
            verify(self.rows,passes,opts)

    def test_calibrated_gpu_readiness(self):
        opts = dict(self.opts,partition='adaptive')
        passes = [dict(p,master_ready_ms='8.5',worker_ready_ms='8.7',
                       split_y=1620,pose_cut=str(i%2)) for i,p in enumerate(self.gpu)]
        verify(self.rows,passes,opts)
        report = balance_report(self.rows,[dict(p,serial=i+3) for i,p in enumerate(passes)])
        self.assertEqual(report['reset']['converged_cuts'],0)
        self.assertEqual(report['pose_cut']['cut_count'],2)
        self.assertEqual([e['level'] for e in report['pose_cut']['events']],[16,6])
        self.assertEqual(report['pose_cut']['events'][0]['termination'],'reset')
        for field,value in [('worker_ready_ms','nan'),('master_ready_ms','0'),
                            ('worker_ready_ms',None),('pose_cut','1'),('pose_cut','-1')]:
            with self.subTest(field=field,value=value), self.assertRaises(ValueError):
                verify(self.rows,[{**passes[0],field:value},*passes[1:]],opts)
        del passes[1]['pose_cut']
        with self.assertRaises(ValueError):
            verify(self.rows,passes,opts)

    def test_live_snapshot_gap_preserves_split_without_reusing_history(self):
        opts = dict(self.opts,partition='adaptive',realtime=True,target=0)
        row = dict(self.rows[1],tick=4,key=9,target=0,reset='1')
        gpu = dict(self.gpu[0],key=9,master_ready_ms='8.5',worker_ready_ms='8.7',
                   split_y=1072,pose_cut='0',keep_split='1')
        check_pass(row,gpu,self.rows[0],opts)
        for r,p,o in [(dict(row,tick=3),gpu,opts),(dict(row,level=6),gpu,opts),
                      (row,dict(gpu,keep_split='0'),opts),(row,gpu,dict(opts,realtime=False)),
                      (row,dict(gpu,temporal='1',resolve='1'),opts)]:
            with self.assertRaises(ValueError):
                check_pass(r,p,self.rows[0],o)

    def test_snapshot_gap_requires_two_adjacent_pairs(self):
        check_snapshot_gap(4,7,1,2)
        for args in [(4,6,1,2),(4,7,1,3),(4,7,2,2),(4,7,1,None),(0,7,1,1)]:
            with self.subTest(args=args), self.assertRaises(ValueError):
                check_snapshot_gap(*args)

    def test_snapshot_gap_matches_draws_and_preserves_every_logic_update(self):
        opts = dict(self.opts,partition='adaptive',target=30,ticks=7,capture=1,capture_start=2,snapshot_gap=4)
        logic = [dict(tick=i,logic_ms=i*33,level=16,area=1,in_level=i) for i in range(1,8)]
        rows = [dict(t,sub=0,target=30,alpha=1) for t in logic if t['tick'] not in (4,5)]
        passes = [dict(key=r['tick']*8,temporal=str(int(r['tick']!=6)),
                       reset=str(int(r['tick']==6)),resolve='0',split_y=1130,
                       keep_split=str(int(r['tick']==6))) for r in rows]
        result = verify_gap(rows,passes,opts,logic)
        self.assertEqual((result['updates'],result['draws'],result['resumed']),(7,5,6))
        for field in ('keep_split','temporal','reset','resolve'):
            bad = [dict(p) for p in passes]
            bad[3][field] = str(1-int(bad[3][field]))
            with self.subTest(field=field), self.assertRaises(ValueError):
                verify_gap(rows,bad,opts,logic)
        for faulty in [logic[:3]+logic[4:],logic[:3]+[dict(logic[3],area=2)]+logic[4:]]:
            with self.assertRaises(ValueError):
                verify_gap(rows,passes,opts,faulty)
        with self.assertRaises(ValueError):
            verify_gap(rows[:-1],passes,opts,logic)

    def test_partial_and_closed_audit(self):
        opts = dict(self.opts,scene='lobby',no_warmup=True)
        passes = [dict(p,serial=i+1) for i,p in enumerate(self.gpu)]
        rows = [dict(r,interval_ms=60000) for r in self.rows]
        result = audit_pairs(rows,passes,opts,closed=True)
        self.assertEqual(result['paired'],4)
        self.assertEqual(len(result['minutes']),1)
        self.assertEqual(result['minutes'][0]['end_tick'],4)
        self.assertEqual(result['minutes'][0]['frames'],1)
        self.assertEqual(audit_pairs(rows,passes[:3],opts)['paired'],3)
        with self.assertRaises(ValueError):
            audit_pairs(rows,passes[:3],opts,closed=True)
        with self.assertRaises(ValueError):
            audit_pairs(rows[:3],passes,opts,closed=True)
        for field,value in [('serial',1),('temporal','2'),('worker_gi_ms','nan'),('filter','0')]:
            with self.assertRaises(ValueError):
                audit_pairs(rows,passes[:3]+[{**passes[-1],field:value}],opts)

    def test_logic_clock_reports_stall_even_when_rate_recovers(self):
        rows = [dict(tick=i+1,sub=0,target=0,alpha=1,logic_ms=v)
                for i,v in enumerate([0,33,96,100])]
        clock = check_clock(rows,4)
        self.assertEqual(clock['hz'],30)
        self.assertEqual(clock['longest_tick_ending_at'],3)
        self.assertEqual(clock['ticks_over50'],1)
        self.assertEqual(clock['p99_tick_ms'],63)

    def test_fixed_work_rejects_interpolation(self):
        opts = dict(self.opts, fixed_work=True)
        rows = [dict(r,alpha=1) for r in self.rows]
        verify(rows,self.gpu,opts)
        rows[1]['alpha']=.5
        with self.assertRaisesRegex(ValueError,'one complete render'):
            verify(rows,self.gpu,opts)

    def test_slow_clock_only_allowed_for_fixed_work(self):
        opts = dict(self.opts,target=0,no_warmup=False,fixed_work=False)
        cfg = dict(MODE='adaptive',PRESENT='tearing',DENOISE=1,MASTER='display',WIDTH=3840,
                   HEIGHT=2160,DI=1,GI=8,REFLECTIONS=2,SPLIT_PASS='gi',BOUNCES=8)
        plan = dict(options=opts,experiment=cfg,revision='fixture',binaries={},config=dict(vsync='false'))
        rows = [dict(r,sub='0',static='2',dynamic='4',lights='1') for r in self.rows]
        report = dict(clock=dict(hz=18.),close_subframes=0,active={},levels={},
                      gameplay=dict(frames=4),active_draw_ms=5)
        with tempfile.TemporaryDirectory() as d, patch('tools.host.benchmark.inspect',
                return_value=(plan,rows,self.gpu)):
            folder=Path(d)
            (folder/'report.json').write_text(json.dumps(report))
            with self.assertRaisesRegex(ValueError,'Clock drift'):
                load_run(folder,False)
            opts['fixed_work']=True
            signature=load_run(folder,False)[0]
            self.assertTrue(signature.fixed)
            self.assertEqual(signature.depth,8)
            opts['borderless']=True
            self.assertNotEqual(signature,load_run(folder,False)[0])
            opts['borderless']=False
            opts['cycle_borderless']=True
            with self.assertRaisesRegex(ValueError,'uncapped scripted'):
                load_run(folder,False)
            opts['cycle_borderless']=False
            cfg['BOUNCES']=2
            self.assertNotEqual(signature,load_run(folder,False)[0])

    def test_unlimited_render_ids_and_clock(self):
        rows, passes = [], []
        for r,p in zip(self.rows,self.gpu):
            for sub in range(13):
                frame=len(rows)
                reset=r['reset']=='1' and sub==0
                rows.append(dict(r,frame=frame,sub=sub,key=frame+8,reset=str(int(reset)),target=0,
                                 logic_ms=1000*r['tick']/30,alpha=(sub+1)/13))
                passes.append(dict(p,key=frame+8,reset=str(int(reset)),
                                   temporal=str(int(not reset)),resolve=str(int(not reset))))
        result=verify(rows,passes,dict(self.opts,target=0))
        self.assertAlmostEqual(result['clock']['hz'],30)
        self.assertEqual(result['clock']['max_subframes'],13)
        self.assertEqual(result['filtered'],52)
        for field,value in [('alpha',0),('logic_ms',10),('target',240),('sub',5),('tick',4)]:
            broken = rows.copy()
            broken[3] = {**broken[3],field:value}
            with self.assertRaises(ValueError):
                check_clock(broken,4)
        with self.assertRaises(ValueError):
            check_clock(rows[13:],4)

    def test_benchmark_excludes_blank_transitions(self):
        a = dict(levels={'6':dict(fps=40)},active=dict(fps=40),gameplay=dict(fps=80))
        b = dict(levels={'6':dict(fps=64)},active=dict(fps=64),gameplay=dict(fps=160))
        self.assertEqual(ratio(a,b)['speedup'],1.6)
        self.assertEqual(ratio(a,b)['by_level']['6'],1.6)

    def test_window_stats_preserve_runs_and_strict_threshold(self):
        self.assertIsNone(window_stats([dict(windows=[])]))
        pairs=[dict(dual=dict(name=name),windows=[
                   dict(level='16',tick=199,speedup=courtyard),
                   dict(level='6',tick=430,speedup=lobby)])
               for name,courtyard,lobby in [('first',1.8,1.9),('next',1.6,2.)]]
        report=window_stats(pairs)
        self.assertEqual((report['count'],report['above_1_8']),(4,2))
        self.assertEqual((report['worst_run'],report['worst_tick']),('next',199))
        self.assertAlmostEqual(report['median'],1.85)
        self.assertEqual(report['by_level']['16']['above_1_8'],0)
        self.assertAlmostEqual(report['by_level']['16']['median'],1.7)
        self.assertEqual(report['by_level']['6']['worst_run'],'first')

    def test_window_timings_count_only_worker_late_frames_as_master_wait(self):
        rows=[dict(tick=i+100,key=i*8,level='16',in_level=i) for i in range(1,38)]
        passes=[dict(key=str(r['key']),master_ready_ms=10,
                     worker_ready_ms=12 if i%2 else 6) for i,r in enumerate(rows)]
        self.assertEqual(window_timings(rows,passes),
                         {'106':dict(level='16',ready_gap_ms=3.,master_wait_ms=1.)})
        del rows[8]
        self.assertEqual(window_timings(rows,passes),{})

    def test_exact_short_windows(self):
        rows = [dict(tick=n+100,level='16',in_level=n,interval_ms=10) for n in range(1,66)]
        self.assertEqual(windows(rows),{(106,'16'):100,(136,'16'):100})
        del rows[9]
        self.assertEqual(windows(rows),{(136,'16'):100})

    def test_reject_broken_pairing_or_history(self):
        for field,value in [('key',7),('temporal','1'),('filter','0'),('merge_ms',0),('split_y',2160)]:
            broken = [*self.gpu]
            broken[2] = {**broken[2],field:value}
            with self.assertRaises(ValueError):
                verify(self.rows,broken,self.opts)
        self.rows[2]['reset']=self.gpu[2]['reset']='0'
        with self.assertRaises(ValueError):
            verify(self.rows,self.gpu,self.opts)


class HostTrace(unittest.TestCase):
    def setUp(self):
        self.rows = [dict(frame=i, tick=1000+i, in_level=i, level='30', area='1', demo='1',
                          sub=0, width=1920, height=1080, target=30, static=80, dynamic=10,
                          lights=4, draw_ms=5, interval_ms=1000/30) for i in range(302)]

    def report(self):
        return summarize(self.rows, 1920, 1080, 30)

    def test_select_demo(self):
        self.rows[60]['interval_ms'] = self.rows[301]['interval_ms'] = 999
        report = self.report()
        self.assertAlmostEqual(report['fps'], 30)
        self.assertEqual(report['renders'], 240)
        self.assertEqual(report['ticks'], 240)
        self.assertEqual(report['draw_ms']['mean'], 5)

    def test_wrong_window_scene_or_clock(self):
        initial = self.rows[70].copy()
        for key, value in [('height', 720), ('level', '0'), ('area', '0'), ('demo', '0'),
                           ('frame', 3), ('interval_ms', float('nan')), ('draw_ms', -1)]:
            with self.subTest(key=key):
                self.rows[70] = {**initial, key: value}
                with self.assertRaises(ValueError):
                    self.report()

    def test_partial(self):
        self.rows = self.rows[:180]
        with self.assertRaises(ValueError):
            self.report()

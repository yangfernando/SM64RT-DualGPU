import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from subprocess import CompletedProcess
from unittest.mock import patch

from tools.host import check_live


def frame(tick=1, **values):
    return dict(dict(tick=tick, ssim=1, rgb_max=0, gi_rmse=.0001, history_max=0,
                     partition='adaptive', split_y=4), **values)


class QualityGate(unittest.TestCase):
    def test_packed_history_must_match_even_when_rgb_is_lossy(self):
        check_live.check_quality([frame(rgb_max=2)],packed_gi=True)
        for value in (1,float('nan'),None):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError,'packed GI history'):
                check_live.check_quality([frame(history_max=value)],packed_gi=True)

    def test_hdr_gate_requires_highlights_and_uses_per_frame_error(self):
        empty=frame(gi_hdr_pixels=0,gi_hdr_rmse=None)
        lit=frame(2,gi_hdr_pixels=2,gi_hdr_rmse=.01)
        check_live.check_quality([empty,lit],max_gi_hdr_rmse=.01)
        for frames,limit,error in [([lit],.009,'exceeds'),([empty],1,'above one'),
                                   ([frame()],1,'gi_hdr_pixels'),([lit],-1,'nonnegative'),
                                   ([dict(empty,gi_hdr_rmse=0)],1,'empty reference'),
                                   ([dict(lit,gi_hdr_rmse=None)],1,'invalid gi_hdr_rmse')]:
            with self.subTest(frames=frames,limit=limit),self.assertRaisesRegex(ValueError,error):
                check_live.check_quality(frames,max_gi_hdr_rmse=limit)

    def test_raw_gi_uses_inclusive_limit_on_each_frame(self):
        check_live.check_quality([frame()], max_gi_rmse=.0001)
        with self.assertRaisesRegex(ValueError, 'Tick 2 gi_rmse .* exceeds'):
            check_live.check_quality([frame(), frame(2, gi_rmse=.0002)], max_gi_rmse=.0001)

    def test_each_temporal_limit_uses_its_own_metric(self):
        m = [frame(), frame(2, previous_tick=1, gi_temporal_rmse=.0001, gi_seam_temporal_rmse=.0002)]
        check_live.check_quality(m, max_gi_temporal_rmse=.0001, max_gi_seam_temporal_rmse=.0002)
        with self.assertRaisesRegex(ValueError, 'gi_temporal_rmse .* exceeds'):
            check_live.check_quality(m, max_gi_temporal_rmse=.00009)
        with self.assertRaisesRegex(ValueError, 'gi_seam_temporal_rmse .* exceeds'):
            check_live.check_quality(m, max_gi_seam_temporal_rmse=.0001)

    def test_missing_and_gapped_temporal_capture_fails(self):
        for metrics, message in [
                ([frame()], 'at least one adjacent'),
                ([frame(), frame(2)], 'missing adjacent capture metrics'),
                ([frame(), frame(2, previous_tick=1)], 'missing or invalid gi_temporal_rmse'),
                ([frame(), frame(2, previous_tick=1, gi_temporal_rmse=0), frame(4, reset=True)],
                 'requires consecutive captures')]:
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                check_live.check_quality(metrics, max_gi_temporal_rmse=0)

    def test_history_reset_exempts_one_transition(self):
        metrics = [frame(), frame(2, reset=True), frame(3, previous_tick=2, gi_temporal_rmse=0)]
        check_live.check_quality(metrics, max_gi_temporal_rmse=0)
        with self.assertRaisesRegex(ValueError, 'at least one adjacent'):
            check_live.check_quality(metrics[:2], max_gi_temporal_rmse=0)

    def test_sample_partition_accepts_whole_image_limit_and_rejects_seam_limit(self):
        metrics = [frame(partition='sample', split_y=0),
                   frame(2, partition='sample', split_y=0, previous_tick=1, gi_temporal_rmse=0)]
        check_live.check_quality(metrics, max_gi_temporal_rmse=0)
        with self.assertRaisesRegex(ValueError, 'requires a spatial partition'):
            check_live.check_quality(metrics, max_gi_seam_temporal_rmse=0)

    def test_invalid_limits_and_metrics_fail(self):
        for name in ('gi_rmse', 'gi_temporal_rmse', 'gi_seam_temporal_rmse'):
            for value in (float('nan'), float('inf'), -1):
                with self.subTest(name=name, limit=value), self.assertRaisesRegex(ValueError, 'finite and nonnegative'):
                    check_live.check_quality([frame()], **{f'max_{name}': value})
            for value in (float('nan'), float('inf'), -1, None):
                with self.subTest(name=name, metric=value), self.assertRaisesRegex(ValueError, 'missing or invalid'):
                    metrics = [frame(), frame(2, previous_tick=1, **{name: value})]
                    check_live.check_quality(metrics, **{f'max_{name}': 1})

    def test_reports_remain_on_quality_failure(self):
        settings = {key: 1 for key in ('MASTER', 'DI', 'GI', 'DENOISE', 'WIDTH', 'HEIGHT',
                                       'REFLECTIONS', 'SPLIT_PASS', 'PRESENT')}
        plan = dict(experiment=settings, revision='same', config={}, binaries={})
        opts = dict(capture=1, gi=2, ticks=2, width=16, single=False)
        rows = [dict(tick=i, key=i*8, level=16, area=1, static=0, dynamic=0, lights=0, reset='0')
                for i in range(1, 3)]
        passes = [dict(key=i*8, split_y='4', reset='0') for i in range(1, 3)]
        first = dict(ssim=1, rgb_rmse=0, gi_rmse=.005, worker_reused=1, master_reused=1)
        second = dict(first, gi_temporal_rmse=.001)
        with tempfile.TemporaryDirectory() as temp:
            folder, ref = Path(temp)/'dual', Path(temp)/'single'
            for directory in (folder, ref):
                directory.mkdir()
                for tick in range(1, 3):
                    (directory/f'gpu-{tick}.ppm').write_bytes(b'P6\n16 9\n255\n' + bytes(3*16*9))
                    (directory/f'gpu-{tick}.rgba16f').write_bytes(bytes(8*16*9))
            with (patch.object(check_live, 'inspect', side_effect=[
                      (dict(plan, options=opts, experiment=dict(settings,PACKED=1)), rows, passes, {}),
                      (dict(plan, options=dict(opts, single=True)), rows, passes)]),
                  patch.object(check_live.subprocess, 'check_output',
                               side_effect=[json.dumps(first), json.dumps(second)]),
                  contextlib.redirect_stdout(io.StringIO()),
                  self.assertRaisesRegex(ValueError, 'gi_temporal_rmse .* exceeds')):
                check_live.compare(folder, ref, max_gi_temporal_rmse=.0001)
            saved = json.loads((folder/'quality.json').read_text())
            self.assertEqual(len(saved), 2)
            self.assertAlmostEqual(saved[0]['gi_psnr_unit_db'],46.02059991328)
            self.assertEqual(saved[1]['previous_tick'], 1)
            self.assertEqual(saved[1]['gi_temporal_rmse'], .001)

    def test_cli_accepts_limits_only_with_same_setting_reference(self):
        for option in ('--depth-reference', '--material-reference'):
            error = io.StringIO()
            with self.subTest(option=option), contextlib.redirect_stderr(error), self.assertRaises(SystemExit):
                check_live.main(['dual', option, 'ref', '--max-gi-rmse', '0'])
            self.assertIn('Quality thresholds require --reference', error.getvalue())
        with patch.object(check_live, 'compare') as compare:
            check_live.main(['dual', '--reference', 'single', '--max-gi-rmse', '0.001',
                             '--max-gi-hdr-rmse', '0.004',
                             '--max-gi-temporal-rmse', '0.002', '--max-gi-seam-temporal-rmse', '0.003'])
            compare.assert_called_once_with(Path('dual'), Path('single'), min_ssim=.995, exact=False,
                                            max_gi_rmse=.001, max_gi_temporal_rmse=.002,
                                            max_gi_seam_temporal_rmse=.003, max_gi_hdr_rmse=.004)


class PartitionTrace(unittest.TestCase):
    def setUp(self):
        opts = dict(width=3840, gi=2, bounces=4, single=False, partition='adaptive')
        experiment = dict(MODE='adaptive', SPLIT_PASS='gi', WIDTH=3840, HEIGHT=2160, GI=2,
                          MASTER='00000000-000161A5', WORKER='00000000-0001977E',
                          SPLIT=25, SEGMENTS=4, LOCAL_PRIMARY=1, WIDE=1, POSE=1, STREAM=1)
        self.plan = dict(options=opts, experiment=experiment,
                         adapter_pci=dict(master='0A:00.0', worker='03:00.0'))

    def test_exact_bottom_percentage_rounding_and_clamping(self):
        opts = dict(self.plan['options'], width=160, partition='bottom', worker_percent=35)
        check_live.check_split(58, opts)
        with self.assertRaisesRegex(ValueError, 'does not match bottom'):
            check_live.check_split(59, opts)
        check_live.check_split(8, dict(opts, width=16, worker_percent=1))
        check_live.check_split(1, dict(opts, width=16, worker_percent=99))

    def test_stripe_coverage_uses_worker_tail_and_total_master_rows(self):
        for stripe, width, split in [('stripe64', 3840, 1072), ('stripe128', 3840, 1024),
                                     ('stripe64', 920, 256), ('stripe128', 920, 256),
                                     ('stripe64', 80, 22)]:
            with self.subTest(stripe=stripe, width=width):
                opts = dict(self.plan['options'], width=width, partition=stripe)
                check_live.check_split(split, opts)
                with self.assertRaisesRegex(ValueError, 'does not match stripe'):
                    check_live.check_split(split+1, opts)

    def test_adaptive_checks_reset_boundaries_and_accepts_dynamic_splits(self):
        opts = self.plan['options']
        for split in (108,500,1400,2052):
            check_live.check_split(split, opts)
        check_live.check_split(1620, opts, reset=True)
        check_live.check_split(2052, opts, reset=True)
        check_live.check_split(1901, dict(opts, gi=4), reset=True)
        for split, reset in [(107,False),(2053,False),(1080,True)]:
            with self.assertRaisesRegex(ValueError, 'does not match adaptive'):
                check_live.check_split(split, opts, reset)

    def test_sample_and_single_report_distinct_split_values(self):
        opts = self.plan['options']
        check_live.check_split(0, dict(opts, partition='sample'))
        with self.assertRaisesRegex(ValueError, 'does not match sample'):
            check_live.check_split(1, dict(opts, partition='sample'))
        with self.assertRaisesRegex(ValueError, 'requires path GI'):
            check_live.check_split(0, dict(opts, partition='sample', gi=1))
        check_live.check_split(2160, dict(opts, single=True))
        with self.assertRaisesRegex(ValueError, 'does not match single'):
            check_live.check_split(2159, dict(opts, single=True))

    def test_plan_rejects_strategy_and_control_mismatches(self):
        check_live.check_partition_plan(self.plan)
        for field,value in [('MODE','bottom'),('WIDTH',1920),('GI',3),('SPLIT_PASS','di'),
                            ('SPLIT',50),('SEGMENTS',1),('POSE',0),('STRIPE',64)]:
            with self.subTest(field=field), self.assertRaises(ValueError):
                plan = dict(self.plan, experiment=dict(self.plan['experiment'],**{field:value}))
                check_live.check_partition_plan(plan)

    def test_rejects_duplicate_luid_and_physical_bus(self):
        experiment = dict(self.plan['experiment'],WORKER='00000000-000161a5')
        with self.assertRaisesRegex(ValueError, 'LUIDs must be distinct'):
            check_live.check_partition_plan(dict(self.plan,experiment=experiment))
        with self.assertRaisesRegex(ValueError, 'share a physical render PCI address'):
            check_live.check_partition_plan(dict(self.plan,adapter_pci=dict(master='0A:00.0',worker='0a:00.0')))

    def test_legacy_plan_uses_luid_and_default_adaptive(self):
        del self.plan['options']['partition']
        del self.plan['adapter_pci']
        check_live.check_partition_plan(self.plan)
        self.plan['experiment']['MODE'] = 'stripe'
        with self.assertRaisesRegex(ValueError, 'plan disagree'):
            check_live.check_partition_plan(self.plan)


class TransportTrace(unittest.TestCase):
    def setUp(self):
        self.opts = dict(width=3840,gi=4,bounces=4,single=False,partition='adaptive',
                         test='test-transfer',fixed_work=True,capture=0)
        self.frame = dict(key='16',split_y='1620',worker_primary_rows='540',worker_primary_ms='.3',
                          copy_segments='4',tail_rows='78',worker_gi_end_ms='10',
                          export_begin_ms='9.8',early_export_ms='.1',early_import_ms='.08',
                          copy_out_ms='.5',copy_in_ms='.4')

    def plan(self, partition, **changes):
        opts = dict(self.opts,**dict(partition=partition,**changes))
        experiment = dict(MODE=partition,SPLIT_PASS='gi',WIDTH=3840,HEIGHT=2160,GI=4,
                          MASTER='00000000-000161A5',WORKER='00000000-0001977E')
        return dict(options=opts,experiment=experiment)

    def test_transfer_queue_must_match_plan_and_each_dispatch(self):
        plan = self.plan('bottom',direct_copy=True,copy_segments=4)
        plan['experiment'].update(SPLIT=50,SEGMENTS=4,LOCAL_PRIMARY=1,DIRECT_COPY=1)
        check_live.check_partition_plan(plan)
        record = dict(self.frame,split_y='1080',worker_primary_rows='1080',tail_rows='0',direct_copy='1')
        check_live.check_transport_pass(record,plan['options'])
        self.assertEqual(check_live.transport_report([record])['queue'],'DIRECT')
        del plan['experiment']['DIRECT_COPY']
        with self.assertRaisesRegex(ValueError,'Inconsistent controls'):
            check_live.check_partition_plan(plan)
        record['direct_copy']='0'
        with self.assertRaisesRegex(ValueError,'queue mismatch'):
            check_live.check_transport_pass(record,plan['options'])
        self.assertEqual(check_live.transport_report([record])['queue'],'COPY')
        del record['direct_copy']
        with self.assertRaisesRegex(ValueError,'queue mismatch'):
            check_live.check_transport_pass(record,plan['options'])
        with self.assertRaises(ValueError):
            check_live.check_partition_plan(self.plan('adaptive',direct_copy=True))

    def test_partition_plan_matches_requested_controls(self):
        for segments in (1,4):
            with self.subTest(segments=segments):
                plan = self.plan('bottom',copy_segments=segments,full_primary=True)
                plan['experiment'].update(SPLIT=50,SEGMENTS=segments,LOCAL_PRIMARY=0)
                check_live.check_partition_plan(plan)
                plan['experiment']['LOCAL_PRIMARY'] = 1
                with self.assertRaisesRegex(ValueError,'Inconsistent controls'):
                    check_live.check_partition_plan(plan)
        plan = self.plan('adaptive',fixed_work=False,capture=30,no_stream=True)
        plan['experiment'].update(SPLIT=25,SEGMENTS=4,LOCAL_PRIMARY=1,WIDE=1,POSE=1,STREAM=0)
        check_live.check_partition_plan(plan)
        plan['experiment']['STREAM'] = 1
        with self.assertRaisesRegex(ValueError,'Inconsistent controls'):
            check_live.check_partition_plan(plan)

    def test_only_scripted_dual_fixed_work_or_capture_accepts_controls(self):
        for changes in (dict(test=None),dict(fixed_work=False),dict(natural=True),
                        dict(single=True),dict(realtime=True)):
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError,'scripted dual GPU'):
                plan = self.plan('bottom',full_primary=True,**changes)
                check_live.check_partition_plan(plan)
        for mode,changes in [('adaptive',dict(copy_segments=4)),('bottom',dict(no_stream=True)),
                             ('bottom',dict(copy_segments=2)),('bottom',dict(copy_segments=True))]:
            with self.subTest(mode=mode,changes=changes), self.assertRaises(ValueError):
                check_live.check_partition_plan(self.plan(mode,**changes))

    def test_layout_checks_primary_coverage_and_streaming_tail(self):
        check_live.check_transport_pass(self.frame,self.opts)
        large_worker = dict(self.frame,split_y='108',worker_primary_rows='2052',tail_rows='432')
        check_live.check_transport_pass(large_worker,self.opts)
        for key,value in [('worker_primary_rows','2160'),('copy_segments','1'),('tail_rows','77')]:
            with self.subTest(key=key), self.assertRaisesRegex(ValueError,'Unexpected worker Primary'):
                check_live.check_transport_pass(dict(self.frame,**{key:value}),self.opts)
        disabled = dict(self.opts,no_stream=True)
        check_live.check_transport_pass(dict(self.frame,tail_rows='0',early_export_ms='.012'),disabled)
        with self.assertRaisesRegex(ValueError,'Unexpected worker Primary'):
            check_live.check_transport_pass(self.frame,disabled)

    def test_bottom_full_primary_and_stripe_use_correct_rows(self):
        bottom = dict(self.opts,partition='bottom')
        record = dict(self.frame,split_y='1080',worker_primary_rows='1080',copy_segments='1',tail_rows='0')
        check_live.check_transport_pass(record,bottom)
        fullscreen = dict(record,worker_primary_rows='2160',copy_segments='4')
        check_live.check_transport_pass(fullscreen,dict(bottom,full_primary=True,copy_segments=4))
        compact = dict(bottom,width=16,worker_percent=1,copy_segments=4)
        check_live.check_transport_pass(dict(record,split_y='8',worker_primary_rows='1'),compact)
        stripe = dict(record,split_y='1072',worker_primary_rows='2160')
        check_live.check_transport_pass(stripe,dict(self.opts,partition='stripe64'))
        with self.assertRaisesRegex(ValueError,'Unexpected worker Primary'):
            check_live.check_transport_pass(record,dict(bottom,full_primary=True))

    def test_rejects_partial_and_missing_ablation_telemetry(self):
        old = {k:v for k,v in self.frame.items() if k not in check_live.TRANSPORT_COLUMNS}
        check_live.check_transport_pass(old,self.opts)
        with self.assertRaisesRegex(ValueError,'Incomplete GPU transport'):
            check_live.check_transport_pass(old,dict(self.opts,no_stream=True))
        with self.assertRaisesRegex(ValueError,'Incomplete GPU transport'):
            check_live.check_transport_pass(dict(old,worker_primary_ms='.5'),self.opts)
        with self.assertRaisesRegex(ValueError,'Incomplete GPU transport'):
            check_live.check_transport_pass(dict(self.frame,worker_primary_ms=None),self.opts)

    def test_checks_transfer_clock_tolerance_and_single_gpu_zeroes(self):
        check_live.check_transport_pass(dict(self.frame,early_export_ms='.515'),self.opts)
        for key,value in [('early_import_ms','.5'),('early_export_ms','.55'),
                          ('early_export_ms','nan'),('worker_gi_end_ms','inf'),
                          ('export_begin_ms','-1'),('worker_primary_ms','0')]:
            with self.subTest(key=key), self.assertRaises(ValueError):
                check_live.check_transport_pass(dict(self.frame,**{key:value}),self.opts)
        single = dict(self.opts,single=True)
        zero = dict(key='16',split_y='2160',copy_out_ms='0',copy_in_ms='0',
                    **{k:'0' for k in check_live.TRANSPORT_COLUMNS})
        check_live.check_transport_pass(zero,single)
        with self.assertRaisesRegex(ValueError,'single GPU trace'):
            check_live.check_transport_pass(dict(zero,worker_primary_rows='1'),single)
        report = check_live.transport_report([zero])
        self.assertIsNone(report['early_export_fraction'])

    def test_return_tail_starts_after_both_branches_and_never_goes_negative(self):
        passes = [dict(self.frame,master_ready_ms=main,worker_gi_end_ms=gi,worker_ready_ms=ready)
                  for main,gi,ready in [(9,11,12),(12,9,12.5),(13,9,12),(9,9,12)]]
        tail = check_live.transport_report(passes)['post_gi_wait']
        self.assertEqual(tail,dict(mean_ms=1.125,p50_ms=.75,p95_ms=3,frames=3))

    def test_transport_report_uses_active_copy_time_to_weight_overlap(self):
        second = dict(self.frame,worker_primary_rows='700',worker_primary_ms='.5',tail_rows='100',
                      copy_out_ms='1.5',early_export_ms='.9',copy_in_ms='1.6',early_import_ms='.5')
        report = check_live.transport_report([self.frame,second])
        self.assertEqual(report['frames'],2)
        self.assertEqual(report['worker_primary_rows_range'],[540,700])
        self.assertEqual(report['mean_worker_primary_ms'],.4)
        self.assertEqual(report['copy_segments_range'],[4,4])
        self.assertEqual(report['tail_rows_range'],[78,100])
        self.assertAlmostEqual(report['early_export_fraction'],.5)
        self.assertAlmostEqual(report['early_import_fraction'],.29)


class ImportAudit(unittest.TestCase):
    def setUp(self):
        self.opts = dict(width=16,gi=3,ticks=9,capture=1,capture_start=4,snapshot_gap=6,single=False)

    def capture(self, folder, tick, rows):
        pixels = self.opts['width']*rows
        (folder/f'gpu-{tick}-import.rgba16f').write_bytes(bytes(pixels*8))
        (folder/f'gpu-{tick}-hits.r32s').write_bytes(bytes(pixels*4))

    @staticmethod
    def result(width, rows, status=0, **changes):
        pixels = width*rows
        report = dict(width=width,height=rows,files=1,pixels=pixels,hits=pixels-1,misses=1,
                      alpha_mismatches=0,nonfinite_pixels=0,first_mismatch_index=None,
                      negative_pixels=2,above_one_pixels=3,rgb_max=[.9,1.5,2.1],
                      r11g11b10_rgb_rmse=.002,r11g11b10_rgb_max_abs_error=.005)
        report.update(changes)
        return CompletedProcess([],status,json.dumps(report),'')

    def test_audits_every_active_capture_tick_even_on_both_sides_of_gap(self):
        passes = [dict(key=str(tick*8),split_y=str(split))
                  for tick,split in [(3,4),(4,4),(5,5),(8,2),(9,0)]]
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            for tick,rows in [(4,5),(5,4),(8,7),(9,9)]:
                self.capture(folder,tick,rows)
            with patch.object(check_live.subprocess,'run',side_effect=[
                    self.result(16,5),self.result(16,4),self.result(16,7),self.result(16,9)]) as process:
                audit = check_live.audit_import(folder,passes,self.opts)
            self.assertEqual(audit['frame_count'],4)
            self.assertEqual([(r['tick'],r['rows']) for r in audit['frames']],[(4,5),(5,4),(8,7),(9,9)])
            self.assertEqual(audit['hits']+audit['misses'],25*16)
            self.assertEqual(audit['pixels'],25*16)
            self.assertEqual(audit['negative_pixels'],8)
            self.assertEqual(audit['above_one_pixels'],12)
            self.assertEqual(audit['rgb_max'],[.9,1.5,2.1])
            self.assertEqual(audit['max_r11g11b10_rgb_rmse'],.002)
            self.assertEqual(audit['max_r11g11b10_rgb_max_abs_error'],.005)
            calls = [call.args[0] for call in process.call_args_list]
            self.assertEqual(calls[-1],[check_live.ROOT/'build/gi_range.exe','16','9','--verify-alpha','3',
                                       folder/'gpu-9-import.rgba16f',folder/'gpu-9-hits.r32s'])

    def test_rejects_bad_file_sizes_before_running_helper(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            self.capture(folder,4,5)
            (folder/'gpu-4-hits.r32s').write_bytes(bytes(4))
            with (patch.object(check_live.subprocess,'run') as process,
                  self.assertRaisesRegex(ValueError,'Tick 4 .*byte count mismatch.*hits')):
                check_live.audit_import_frame(folder,4,4,16,9,3)
            process.assert_not_called()

    def test_checks_dimensions_hit_counts_and_finite_rgb_statistics(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            self.capture(folder,4,5)
            for changes, message in [(dict(pixels=79),'pixel count mismatch'),
                                     (dict(misses=2),'hit, miss or error counts'),
                                     (dict(nonfinite_pixels=1),'nonfinite_pixels=1'),
                                     (dict(r11g11b10_rgb_rmse=float('nan')),'invalid gi_range'),
                                     (dict(alpha_mismatches=1,first_mismatch_index=80),'invalid gi_range first mismatch')]:
                with (self.subTest(changes=changes),
                      patch.object(check_live.subprocess,'run',return_value=self.result(16,5,**changes)),
                      self.assertRaisesRegex(ValueError,message)):
                    check_live.audit_import_frame(folder,4,4,16,9,3)

    def test_rejects_no_active_capture_or_duplicate_active_capture(self):
        folder = Path('unused')
        with self.assertRaisesRegex(ValueError,'no active GPU frames'):
            check_live.audit_import(folder,[dict(key='24',split_y='4')],self.opts)
        with self.assertRaisesRegex(ValueError,'duplicate import audit capture keys'):
            check_live.audit_import(folder,[dict(key='32',split_y='4')]*2,self.opts)
        with self.assertRaisesRegex(ValueError,'requires a dual GPU capture'):
            check_live.audit_import(folder,[],dict(self.opts,single=True))

    def test_inspect_leaves_prior_report_on_failure_and_in_read_only_mode(self):
        opts = dict(self.opts,test='import-audit',no_warmup=True,audit_import=True,snapshot_gap=None,target=30,bounces=4)
        experiment = dict(BOUNCES=4,CAPTURE_START=4,CAPTURE_EVERY=1,AUDIT_IMPORT=1)
        plan = dict(options=opts,experiment=experiment)
        rows = [dict(tick=9,sub=0)]
        passes = [dict(serial='1',key='72',split_y='4')]
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            (folder/'plan.json').write_text(json.dumps(plan),encoding='utf-8')
            (folder/'exit.txt').write_text('0',encoding='utf-8')
            (folder/'out.log').write_text('Render buffer: 16X9\n'*2,encoding='utf-8')
            (folder/'err.log').write_text('',encoding='utf-8')
            prior = folder/'report.json'
            prior.write_bytes(b'old report')
            self.capture(folder,9,5)
            with (patch.object(check_live,'check_partition_plan'),
                  patch.object(check_live,'read',side_effect=[rows,passes,rows,passes]),
                  patch.object(check_live,'verify',side_effect=[{},{}]),
                  patch.object(check_live.subprocess,'run',side_effect=[
                      self.result(16,5,status=3,alpha_mismatches=1,first_mismatch_index=0),
                      self.result(16,5)])):
                with self.assertRaisesRegex(ValueError,'Tick 9 .*first_mismatch_index=0'):
                    check_live.inspect(folder)
                self.assertEqual(prior.read_bytes(),b'old report')
                _,_,_,report = check_live.inspect(folder,write_report=False,include_report=True)
            self.assertEqual(report['import_audit']['frames'][0]['tick'],9)
            self.assertEqual(prior.read_bytes(),b'old report')
            del experiment['AUDIT_IMPORT']
            (folder/'plan.json').write_text(json.dumps(plan),encoding='utf-8')
            with (patch.object(check_live,'check_partition_plan'),
                  self.assertRaisesRegex(ValueError,'Inconsistent import audit settings')):
                check_live.inspect(folder)
            self.assertEqual(prior.read_bytes(),b'old report')


class PrimaryAudit(unittest.TestCase):
    def setUp(self):
        self.opts = dict(test='primary-audit',width=16,gi=3,ticks=9,capture=1,capture_start=4,
                         single=False,partition='adaptive',audit_primary=True)

    @staticmethod
    def capture(folder, tick, rows):
        for card in ('master','worker'):
            for suffix,stride in (('id.r32s',4),('depth.r32f',4),('normal.rgba16f',8)):
                (folder/f'gpu-{tick}-{card}-{suffix}').write_bytes(bytes(16*rows*stride))

    @staticmethod
    def result(rows, status=0, **changes):
        pixels = 16*rows
        metric = dict(width=16,rows=rows,pixels=pixels,hits=pixels-1,misses=1,id_mismatches=0,
                      depth_mismatches=0,normal_mismatches=0,nonfinite_pixels=0,first_mismatch_index=None,
                      max_depth_abs=0,max_normal_abs=0)
        metric.update(changes)
        return CompletedProcess([],status,json.dumps(metric),'')

    def test_primary_plan_requires_exact_flag_and_compatible_capture(self):
        self.assertTrue(check_live.check_primary_audit_setting(dict(self.opts,audit_import=True),dict(AUDIT_PRIMARY=1)))
        self.assertFalse(check_live.check_primary_audit_setting({},{}))
        for replacement in (dict(test=None),dict(natural=True),dict(single=True),
                            dict(capture=0),dict(packed_gi=True)):
            with self.subTest(replacement=replacement), self.assertRaisesRegex(ValueError,'unpacked scripted dual'):
                check_live.check_primary_audit_setting(dict(self.opts,**replacement),dict(AUDIT_PRIMARY=1))
        for enabled,experiment in [(True,{}),(True,dict(AUDIT_PRIMARY=True)),(False,dict(AUDIT_PRIMARY=0))]:
            with self.subTest(enabled=enabled,experiment=experiment), self.assertRaisesRegex(
                    ValueError,'Inconsistent Primary audit settings'):
                check_live.check_primary_audit_setting(dict(self.opts,audit_primary=enabled),experiment)

    def test_only_local_primary_audits_cropped_rows(self):
        for mode,full,rows,global_y in [('adaptive',False,5,4),('bottom',False,5,4),('bottom',True,9,0),
                                       ('stripe64',False,9,0),('stripe128',False,9,0),('sample',False,9,0)]:
            with self.subTest(mode=mode,full=full), tempfile.TemporaryDirectory() as temp:
                folder = Path(temp)
                self.capture(folder,4,rows)
                opts = dict(self.opts,partition=mode,full_primary=full,bounces=4)
                with patch.object(check_live.subprocess,'run',return_value=self.result(rows)) as process:
                    audit = check_live.audit_primary(folder,[dict(key='32',split_y='4')],opts)
                self.assertEqual(audit['frames'][0]['global_y'],global_y)
                self.assertEqual(audit['frames'][0]['rows'],rows)
                self.assertEqual(audit['hits']+audit['misses'],16*rows)
                self.assertEqual(process.call_args.args[0],[
                    check_live.ROOT/'build/primary_diff.exe','16',str(rows),
                    folder/'gpu-4-master',folder/'gpu-4-worker'])

    def test_primary_slot_histogram_requires_all_hits_and_zero_count_slots(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            self.capture(folder,4,5)
            def audit(histogram):
                result = self.result(5,slot_hits=histogram)
                with patch.object(check_live.subprocess,'run',return_value=result) as process:
                    frame = check_live.audit_primary_frame(folder,4,16,5,4,slot_count=3)
                    self.assertEqual(process.call_args.args[0][-2:],['--slots','3'])
                    return frame['slot_hits']
            self.assertEqual(audit([19,0,60]),[19,0,60])
            for bad in (None,[19,60],[19,1,60],[20,-1,60],[19,False,60]):
                with self.subTest(bad=bad), self.assertRaisesRegex(ValueError,'slot hit counts'):
                    audit(bad)

    def test_primary_audits_all_effective_ticks_with_snapshot_gap(self):
        passes = [dict(key=str(tick*8),split_y='4') for tick in (3,4,5,8,9)]
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            for tick in (4,5,8,9):
                self.capture(folder,tick,5)
            with patch.object(check_live.subprocess,'run',return_value=self.result(5)) as process:
                audit = check_live.audit_primary(folder,passes,dict(self.opts,snapshot_gap=6))
            self.assertEqual([f['tick'] for f in audit['frames']],[4,5,8,9])
            self.assertEqual(audit['pixels'],4*16*5)
            self.assertEqual(process.call_count,4)

    def test_primary_rejects_bad_file_length_and_malformed_stats(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            self.capture(folder,4,5)
            (folder/'gpu-4-worker-normal.rgba16f').write_bytes(bytes(1))
            with (patch.object(check_live.subprocess,'run') as process,
                  self.assertRaisesRegex(ValueError,'Tick 4 .*byte count mismatch.*worker-normal')):
                check_live.audit_primary_frame(folder,4,16,5,4)
            process.assert_not_called()
            self.capture(folder,4,5)
            for values,message in [(dict(pixels=79),'pixel count mismatch'),
                                   (dict(hits=1),'invalid primary_diff counts'),
                                   (dict(max_normal_abs=float('nan')),'invalid primary_diff error range'),
                                   (dict(depth_mismatches=1),'invalid primary_diff first mismatch index')]:
                with (self.subTest(values=values),
                      patch.object(check_live.subprocess,'run',return_value=self.result(5,**values)),
                      self.assertRaisesRegex(ValueError,message)):
                    check_live.audit_primary_frame(folder,4,16,5,4)

    def test_primary_and_import_can_run_together_and_primary_failure_keeps_prior_report(self):
        opts = dict(self.opts,audit_import=True,capture_start=9,target=30,bounces=4,no_warmup=True)
        plan = dict(options=opts,experiment=dict(BOUNCES=4,CAPTURE_START=9,CAPTURE_EVERY=1,
                                                AUDIT_IMPORT=1,AUDIT_PRIMARY=1))
        rows = [dict(tick=9,sub=0)]
        passes = [dict(serial='1',key='72',split_y='4')]
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            (folder/'plan.json').write_text(json.dumps(plan),encoding='utf-8')
            (folder/'exit.txt').write_text('0',encoding='utf-8')
            (folder/'out.log').write_text('Render buffer: 16X9\n'*2,encoding='utf-8')
            (folder/'err.log').write_text('',encoding='utf-8')
            prior = folder/'report.json'
            prior.write_bytes(b'old report')
            self.capture(folder,9,5)
            with (patch.object(check_live,'check_partition_plan'),
                  patch.object(check_live,'read',side_effect=[rows,passes,rows,passes]),
                  patch.object(check_live,'verify',side_effect=[{},{}]),
                  patch.object(check_live,'audit_import',return_value=dict(frame_count=1)),
                  patch.object(check_live.subprocess,'run',side_effect=[
                      self.result(5,status=3,depth_mismatches=1,first_mismatch_index=19,max_depth_abs=.5),
                      self.result(5)])):
                with self.assertRaisesRegex(ValueError,r'Tick 9 .*depth_mismatches=1.*x=3, y=5'):
                    check_live.inspect(folder)
                self.assertEqual(prior.read_bytes(),b'old report')
                _,_,_,report = check_live.inspect(folder,write_report=False,include_report=True)
            self.assertEqual(report['import_audit']['frame_count'],1)
            self.assertEqual(report['primary_audit']['frames'][0]['tick'],9)
            self.assertEqual(prior.read_bytes(),b'old report')


class PackedTelemetry(unittest.TestCase):
    def setUp(self):
        self.opts = dict(width=3840,gi=4,bounces=4,single=False,partition='bottom',
                         test='packed-capture',capture=60,packed_gi=True)

    def test_plan_requires_exact_flag_and_compatible_capture_or_fixed_work(self):
        experiment = dict(MODE='bottom',SPLIT_PASS='gi',SPLIT=50,LOCAL_PRIMARY=1,
                          WIDTH=3840,HEIGHT=2160,GI=4,PACKED=1,
                          MASTER='00000000-000161A5',WORKER='00000000-0001977E')
        check_live.check_partition_plan(dict(options=self.opts,experiment=experiment))
        check_live.check_packed_gi(dict(self.opts,capture=0,fixed_work=True),experiment,'stripe64')
        check_live.check_packed_gi(dict(self.opts,capture=0,fixed_work=True),experiment,'stripe128')
        for expected,recorded in [(True,0),(True,True),(False,1),(False,0)]:
            with self.subTest(expected=expected,recorded=recorded), self.assertRaisesRegex(ValueError,'Inconsistent packed GI'):
                plan = dict(options=dict(self.opts,packed_gi=expected),experiment=dict(experiment,PACKED=recorded))
                check_live.check_partition_plan(plan)
        for changes in (dict(test=None),dict(single=True),dict(natural=True),dict(realtime=True),
                        dict(bounces=None),dict(capture=0),dict(audit_import=True)):
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError,'Packed GI requires'):
                check_live.check_packed_gi(dict(self.opts,**changes),experiment,'bottom')
        for partition in ('adaptive','sample'):
            with self.assertRaisesRegex(ValueError,'Packed GI requires'):
                check_live.check_packed_gi(self.opts,experiment,partition)

    def test_packed_spatial_payload_uses_actual_worker_rows_and_four_byte_stride(self):
        for split in (1080,1072,1024):
            payload = 3840*(2160-split)*4
            row = dict(key='16',split_y=str(split),payload_bytes=str(payload),pack_ms='.3')
            check_live.check_payload_pass(row,self.opts)
            with self.assertRaisesRegex(ValueError,'Incorrect payload_bytes'):
                check_live.check_payload_pass(dict(row,payload_bytes=str(payload*2)),self.opts)
            with self.assertRaisesRegex(ValueError,'Invalid pack_ms'):
                check_live.check_payload_pass(dict(row,pack_ms='0'),self.opts)

    def test_unpacked_and_single_payload_and_pack_timings(self):
        opts = dict(self.opts,packed_gi=False)
        sample = dict(key='16',split_y='0',payload_bytes=str(3840*2160*8),pack_ms='0')
        check_live.check_payload_pass(sample,opts)
        with self.assertRaisesRegex(ValueError,'Invalid pack_ms'):
            check_live.check_payload_pass(dict(sample,pack_ms='.2'),opts)
        single = dict(sample,split_y='2160',payload_bytes='0')
        check_live.check_payload_pass(single,dict(opts,single=True))
        with self.assertRaisesRegex(ValueError,'Incorrect payload_bytes'):
            check_live.check_payload_pass(dict(single,payload_bytes='1'),dict(opts,single=True))
        for invalid in ('nan','inf','-.1'):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError,'Invalid pack_ms'):
                check_live.check_payload_pass(dict(sample,pack_ms=invalid),opts)

    def test_requires_both_telemetry_fields_for_any_new_plan_or_column(self):
        old = {k:v for k,v in self.opts.items() if k!='packed_gi'}
        row = dict(key='16',split_y='1080')
        check_live.check_payload_pass(row,old)
        for opts,changes in [(self.opts,{}),(dict(self.opts,packed_gi=False),{}),
                             (old,dict(payload_bytes='10')),(old,dict(pack_ms='0')),
                             (old,dict(payload_bytes=None,pack_ms='0'))]:
            with self.subTest(opts=opts,changes=changes), self.assertRaisesRegex(ValueError,'Incomplete GPU payload'):
                check_live.check_payload_pass(dict(row,**changes),opts)

    def test_payload_report_keeps_merge_and_only_includes_pack_fields_when_present(self):
        payload = [dict(payload_bytes='128',pack_ms='.25',merge_ms='.5'),
                   dict(payload_bytes='192',pack_ms='.75',merge_ms='1.5')]
        self.assertEqual(check_live.transport_report(payload),dict(
            frames=2,payload_bytes_range=[128,192],mean_payload_bytes=160,
            payload_bytes_total=320,mean_pack_ms=.5,mean_merge_ms=1.))
        self.assertEqual(check_live.transport_report([dict(merge_ms='.5')]),dict(frames=1,mean_merge_ms=.5))

    def test_depth_and_material_controls_reject_different_packing(self):
        a = dict(experiment=dict(BOUNCES=4,PACKED=1),options=dict(single=False))
        b = dict(experiment=dict(BOUNCES=1),options=dict(single=False))
        for changes in (dict(depth_control=True),dict(material_control=True)):
            with (self.subTest(changes=changes),
                  patch.object(check_live,'inspect',side_effect=[(a,[],[],{}),(b,[],[])]),
                  self.assertRaisesRegex(ValueError,'require matching packed GI')):
                check_live.compare(Path('dual'),Path('ref'),**changes)

    def test_rounding_is_optional_and_plan_requires_packed_gi(self):
        check_live.check_packed_gi(self.opts,dict(PACKED=1),'bottom')
        check_live.check_packed_gi(dict(self.opts,round_gi=True),dict(PACKED=1,ROUND_GI=1),'bottom')
        with self.assertRaisesRegex(ValueError,'GI rounding requires packed GI'):
            check_live.check_packed_gi(dict(self.opts,round_gi=True,packed_gi=False),{},'bottom')
        for enabled,experiment in [(True,dict(PACKED=1)),
                                   (True,dict(PACKED=1,ROUND_GI=True)),
                                   (False,dict(PACKED=1,ROUND_GI=1)),
                                   (False,dict(PACKED=1,ROUND_GI=0))]:
            with self.subTest(enabled=enabled,experiment=experiment), self.assertRaisesRegex(
                    ValueError,'Inconsistent packed GI rounding'):
                check_live.check_packed_gi(dict(self.opts,round_gi=enabled),experiment,'bottom')

    def test_rounding_trace_matches_options_with_or_without_new_schema(self):
        row = dict(key='16',split_y='1080',payload_bytes=str(3840*1080*4),pack_ms='.3')
        check_live.check_payload_pass(row,self.opts)
        check_live.check_payload_pass(dict(row,round_gi='0'),self.opts)
        check_live.check_payload_pass(dict(row,round_gi='0'),dict(self.opts,round_gi=False))
        check_live.check_payload_pass(dict(row,round_gi='1'),dict(self.opts,round_gi=True))
        for option,recorded in [(None,'1'),(True,'0'),(False,'1'),(True,None),(False,None),(True,1)]:
            with self.subTest(option=option,recorded=recorded), self.assertRaisesRegex(ValueError,'round_gi mismatch'):
                opts = self.opts if option is None else dict(self.opts,round_gi=option)
                trace = row if recorded is None else dict(row,round_gi=recorded)
                check_live.check_payload_pass(trace,opts)

    def test_depth_and_material_controls_reject_different_rounding(self):
        a = dict(experiment=dict(BOUNCES=4,PACKED=1,ROUND_GI=1),options=dict(single=False))
        b = dict(experiment=dict(BOUNCES=1,PACKED=1),options=dict(single=False))
        for changes in (dict(depth_control=True),dict(material_control=True)):
            with (self.subTest(changes=changes),
                  patch.object(check_live,'inspect',side_effect=[(a,[],[],{}),(b,[],[])]),
                  self.assertRaisesRegex(ValueError,'require matching packed GI rounding')):
                check_live.compare(Path('dual'),Path('ref'),**changes)


if __name__ == '__main__':
    unittest.main()

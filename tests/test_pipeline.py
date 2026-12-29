import unittest

from tools.host.pipeline import analyze_pipeline
from tools.host.check_live import output_buffers


def gpu_row(i):
    return dict(prior_gap_ms='0' if i == 0 else '42.25', submit_ms=str(i+1),
                present_ms='1.125', drain_ms='.875', render_ms=str(i+3),
                master_primary_ms='1.20', master_tlas_ms='.18', worker_tlas_ms='.19',
                di_ms='0.8', refraction_ms='0', reflection_ms='.07', post_ms='.66',
                gi_ms='2.11', worker_gi_ms='1.91', merge_ms='.42', copy_out_ms='.65')


def host_row(i, frame=None, interval=20, level=16, area=1, reset=0):
    return dict(tick=str(i+100), frame=str(i if frame is None else frame),
                key=str(i+1), level=str(level), area=str(area), interval_ms=str(interval),
                reset=str(reset))


def cpu_row(single=False):
    row = gpu_row(0)
    master = dict(setup=1., update=2., record=.5, execute=.25, tlas=.125,
                  instances=.25, heap=.5, sbt=.75, rtpso=.5)
    worker = dict(setup=.75, update=1., record=.25, execute=.5, tlas=.125,
                  instances=.125, heap=.25, sbt=.25, rtpso=.125)
    for role, stages in [('master', master), ('worker', worker)]:
        for stage, value in stages.items():
            row[f'{role}_cpu_{stage}_ms'] = str(0 if single and role == 'worker' else value)
    row['submit_ms'] = '2.75' if single else '5.5'
    row['render_ms'] = '4.75' if single else '7.5'
    if single:
        row['worker_tlas_ms'] = '0'
    return row


class PipelineAnalysis(unittest.TestCase):
    def test_native_buffers(self):
        line = 'Render buffer: 3840X2160\r\n'
        self.assertEqual(output_buffers(line,3840,True)['extra_creations'],0)
        self.assertEqual(output_buffers('host\n'+line*2,3840,False),
                         dict(views=2,creations=2,extra_creations=0))
        self.assertEqual(output_buffers(line*4,3840,False)['extra_creations'],2)
        for log in ('', line, line*2+'Render buffer: 3840X21600',
                    'Render buffer: 1920X1080\n'+line*2):
            with self.assertRaisesRegex(ValueError,'Render buffer mismatch'):
                output_buffers(log,3840,False)

    def test_cpu_schema_versions(self):
        basic, detail = gpu_row(0), cpu_row()
        self.assertNotIn('master_cpu_setup_ms', analyze_pipeline([host_row(0)], [basic], False)['stages'])
        for rows in ([detail, basic], [basic, detail]):
            with self.assertRaises(ValueError):
                analyze_pipeline([host_row(0), host_row(1)], rows, False)
        cpu_only = {k:v for k,v in detail.items() if '_cpu_' in k}
        for row in [cpu_only, dict(master_cpu_setup_ms=0),
                    {k:v for k,v in detail.items() if k != 'worker_cpu_record_ms'},
                    {k:v for k,v in detail.items() if k != 'master_primary_ms'}]:
            with self.assertRaises(ValueError):
                analyze_pipeline([host_row(0)], [row], False)

    def test_cpu_details_in_all_reports(self):
        for single in (True, False):
            gpu = cpu_row(single)
            report = analyze_pipeline([host_row(0)], [gpu], single)
            names = [name for name in gpu if '_cpu_' in name]
            self.assertEqual(len(names), 18)
            for name in names:
                v = float(gpu[name])
                self.assertEqual(report['stages'][name], dict(mean=v, p50=v, p95=v, max=v))
                for section in ('entries', 'slowest'):
                    self.assertEqual(report[section][0][name], v)

    def test_cpu_submission_and_nested_stages(self):
        gpu = cpu_row()
        # RTPSO fits within setup, and the four disjoint update slices fit
        # within update. A one-hundredth ms discrepancy can come from CSV rounding.
        for changes in (dict(master_cpu_rtpso_ms=1.01, worker_cpu_rtpso_ms=.76),
                        dict(master_cpu_sbt_ms=1.135, worker_cpu_sbt_ms=.51),
                        dict(master_cpu_record_ms=.51), dict(worker_cpu_setup_ms=3)):
            analyze_pipeline([host_row(0)], [{**gpu, **changes}], False)
        for changes in (dict(master_cpu_rtpso_ms=1.011), dict(worker_cpu_rtpso_ms=.761),
                        dict(master_cpu_sbt_ms=1.136), dict(worker_cpu_sbt_ms=.511),
                        dict(master_cpu_record_ms=.511), dict(worker_cpu_execute_ms=.489),
                        dict(master_cpu_record_ms='nan'), dict(worker_cpu_update_ms=-1.)):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                analyze_pipeline([host_row(0)], [{**gpu, **changes}], False)
        gpu = cpu_row(single=True)
        analyze_pipeline([host_row(0)], [dict(gpu, master_cpu_setup_ms=10)], True)
        for name in ['worker_cpu_setup_ms', 'worker_cpu_rtpso_ms', 'worker_cpu_sbt_ms']:
            with self.assertRaises(ValueError):
                analyze_pipeline([host_row(0)], [{**gpu, name:.001}], True)

    def test_output_buffer_timings(self):
        old = cpu_row()
        row = dict(old, master_cpu_output_ms=.375, worker_cpu_output_ms=.25)
        report = analyze_pipeline([host_row(0)], [row], False)
        self.assertEqual(report['entries'][0]['worker_cpu_output_ms'], .25)
        for invalid in (dict(old, master_cpu_output_ms=0),
                        dict(old, worker_cpu_output_ms=0),
                        dict(row, worker_cpu_output_ms=.261),
                        dict(row, master_cpu_output_ms=.386),
                        dict(row, worker_cpu_output_ms='nan')):
            with self.assertRaises(ValueError):
                analyze_pipeline([host_row(0)], [invalid], False)
        with self.assertRaises(ValueError):
            analyze_pipeline([host_row(0), host_row(1)], [old, row], False)
        single = dict(cpu_row(True), master_cpu_output_ms=.375, worker_cpu_output_ms=0)
        analyze_pipeline([host_row(0)], [single], True)
        with self.assertRaises(ValueError):
            analyze_pipeline([host_row(0)], [dict(single, worker_cpu_output_ms=.01)], True)

    def test_summary_entries_and_slowest(self):
        # A reset inside a continuous scene and a large time gap between valid
        # frames do not by themselves identify a new scene visit.
        active = [
            host_row(0, interval=10), host_row(1, interval=50, reset=1),
            host_row(2, frame=5, interval=20), host_row(3, frame=6, interval=30, level=6),
            host_row(4, frame=7, interval=80, level=6, area=2),
            host_row(5, frame=8, interval=50, level=6, area=2),
            host_row(6, frame=9, interval=50, level=6, area=2),
        ]
        result = analyze_pipeline(active, [gpu_row(i) for i in range(7)], False)
        self.assertEqual(result['frames'], 7)
        self.assertEqual(result['stages']['render_ms'], dict(mean=6, p50=6, p95=9, max=9))
        self.assertEqual(result['stages']['prior_gap_ms']['max'], 42.25)
        self.assertEqual([r['key'] for r in result['entries']], [1, 3, 4, 5])
        self.assertEqual([r['key'] for r in result['slowest']], [5, 2, 6, 7, 4])
        first = result['entries'][0]
        self.assertEqual((first['tick'], first['frame'], first['interval_ms']), (100, 0, 10))
        self.assertEqual(first['gi_ms'], 2.11)
        self.assertNotIn('blas_ms', first)

    def test_per_level_submission_omits_each_visit_and_area_entry(self):
        active=[host_row(0),host_row(1,reset=1),host_row(2,level=6),host_row(3),
                host_row(4,area=2),host_row(5,area=2),host_row(6,frame=9,area=2)]
        report=analyze_pipeline(iter(active),(gpu_row(i) for i in range(len(active))),False)
        levels=report['after_entry_by_level']
        self.assertEqual(levels['6'],dict(frames=0,stages={}))
        self.assertEqual(levels['16']['frames'],2)
        self.assertEqual(levels['16']['stages']['submit_ms'],dict(mean=4,p50=4,p95=6,max=6))
        self.assertEqual(report['stages']['submit_ms']['max'],7)
        self.assertEqual(len(report['entries']),5)

    def test_even_sample_count_and_nearest_rank_p95(self):
        result = analyze_pipeline((host_row(i) for i in range(20)),
                                  (gpu_row(i) for i in range(20)), False)
        self.assertEqual(result['stages']['submit_ms'], dict(mean=10.5, p50=10.5, p95=19, max=20))
        self.assertEqual([r['frame'] for r in result['slowest']], list(range(5)))

    def test_old_traces_and_incomplete_updates(self):
        old = dict(gi_ms=2, copy_out_ms=1)
        self.assertIsNone(analyze_pipeline([], [], False))
        self.assertIsNone(analyze_pipeline([host_row(0)], [old], False))
        for rows in ([old, gpu_row(1)], [gpu_row(0), old]):
            with self.assertRaises(ValueError):
                analyze_pipeline([host_row(0), host_row(1)], rows, False)
        with self.assertRaises(ValueError):
            analyze_pipeline([host_row(0)], [dict(prior_gap_ms=0)], False)
        with self.assertRaises(ValueError):
            analyze_pipeline([host_row(0)], [], False)

    def test_independent_stages_and_rounding(self):
        # GPU work and preceding waits can exceed or overlap a CPU interval.
        gpu = dict(gpu_row(0), worker_tlas_ms=0, prior_gap_ms=70, di_ms=6)
        for total in (2.99, 3, 3.01):
            result = analyze_pipeline([host_row(0)], [dict(gpu, render_ms=total)], True)
            self.assertEqual(result['stages']['render_ms']['mean'], total)
        for changes in (dict(render_ms=3.011), dict(render_ms=0, submit_ms=0, present_ms=0, drain_ms=0),
                        dict(reflection_ms=-.001), dict(prior_gap_ms='nan'), dict(post_ms=None),
                        dict(master_primary_ms='inf'), dict(worker_tlas_ms=.1)):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                analyze_pipeline([host_row(0)], [{**gpu, **changes}], True)

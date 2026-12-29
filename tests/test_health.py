import csv
from pathlib import Path
import tempfile
import unittest

from tools.host import health


MASTER = '00000000-000161A5'
WORKER = '00000000-0001977E'


def build_gpu():
    keys = [7,7,8,9,10,11,12,13,14]
    gpu = [dict(serial=str(i),key=str(key),submit_ms='4',present_ms='.5',drain_ms='1.5',render_ms='6')
           for i,key in enumerate(keys,1)]
    measurements = []
    for i, p in enumerate(gpu,1):
        start = 100000+i*100
        p['prior_gap_ms'] = '94' if i>1 else '0'
        times = {key:f'{value:.6f}' for key,value in
                 zip(health.TIMESTAMPS,(start,start+4,start+4.5,start+6))}
        measurements.append(dict(serial=p['serial'],key=p['key'],**times,
                                 master_luid=MASTER,master_local=100+i*10,master_budget=170,
                                 master_nonlocal=i,worker_luid=WORKER,worker_local=200+i*10,
                                 worker_budget=400,worker_nonlocal=i*2))
    return gpu,measurements


def host_row(key, game_tick, level, delay, reset=False):
    start = 100000+(key-5)*100
    return dict(key=str(key),tick=str(game_tick),level=str(level),area='1',logic_ms=f'{start-delay:.6f}',
                reset='1' if reset else '0')


def save_health(folder, rows):
    with (folder/'gpu.health.csv').open('w',encoding='utf-8',newline='') as target:
        writer = csv.DictWriter(target,fieldnames=health.HEALTH_HEADER)
        writer.writeheader()
        writer.writerows(rows)


class HealthAudit(unittest.TestCase):
    def setUp(self):
        opts = dict(test='health-test',audit_health=True,realtime=True,single=False,capture=0)
        self.plan = dict(options=opts,experiment=dict(MASTER=MASTER,WORKER=WORKER))
        self.gpu,self.rows = build_gpu()
        self.host = [host_row(8,3,16,20,True),host_row(9,4,16,15),host_row(10,6,16,40,True),
                     host_row(11,7,16,10),dict(key='0'),host_row(12,9,6,70,True),host_row(13,10,16,5,True)]

    def test_summary_excludes_warmup_and_tail_and_keeps_each_visit(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            save_health(folder,self.rows)
            report = health.analyze_health(folder,self.plan,self.host,self.gpu,2)
        self.assertEqual((report['warmup_frames'],report['gpu_tail_frames']),(2,1))
        self.assertEqual([(r['level'],r['first_key'],r['last_key']) for r in report['segments']],
                         [(16,8,11),(6,12,12),(16,13,13)])
        first = report['segments'][0]
        self.assertEqual(first['latency_by_kind']['entry_reset']['frames'],1)
        self.assertEqual(first['latency_by_kind']['history_reset']['frames'],1)
        self.assertEqual(first['latency_by_kind']['steady']['frames'],2)
        self.assertEqual(first['reset_frames'],2)
        self.assertEqual(first['latency_ms']['logic_to_start_ms'],
                         dict(p50=17.5,p95=40,p99=40,max=40,worst_key=10))
        combined = report['overall']
        self.assertEqual(combined['latency_ms']['logic_to_before_present_ms']['max'],74)
        self.assertEqual(combined['latency_ms']['logic_to_completed_ms']['max'],76)
        self.assertEqual(combined['latency_ms']['logic_to_completed_ms']['worst_key'],12)
        memory = combined['memory']['master']
        self.assertEqual(memory['local_bytes']['first'],130)
        self.assertEqual(memory['local_bytes']['last'],180)
        self.assertEqual(memory['local_bytes']['latter_half']['change'],20)
        self.assertAlmostEqual(memory['local_bytes']['latter_half']['trend_bytes_per_second'],100)
        self.assertEqual(memory['budget_headroom_bytes']['minimum'],-10)
        self.assertEqual(memory['over_budget_frames'],1)
        self.assertEqual(combined['memory']['worker']['nonlocal_bytes']['peak'],16)

    def test_missing_extra_and_mismatched_gpu_rows_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            for rows,error in [(self.rows[:-1],'Missing health audit row'),
                               ([*self.rows,self.rows[-1]],'Unexpected health audit row'),
                               ([dict(self.rows[0],serial='5'),*self.rows[1:]],'serial or key mismatch')]:
                with self.subTest(error=error), self.assertRaisesRegex(ValueError,error):
                    save_health(folder,rows)
                    health.analyze_health(folder,self.plan,self.host,self.gpu,2)
            (folder/'gpu.health.csv').write_text('serial,key\n',encoding='utf-8')
            with self.assertRaisesRegex(ValueError,'Invalid gpu.health.csv header'):
                health.analyze_health(folder,self.plan,self.host,self.gpu,2)

    def test_checks_qpc_order_and_each_duration_even_on_gpu_tail(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            save_health(folder,self.rows)
            for field in health.DURATIONS:
                with self.subTest(field=field), self.assertRaisesRegex(ValueError,f'disagrees with {field}'):
                    gpu = [*self.gpu[:-1],dict(self.gpu[-1],**{field:'0.3'})]
                    health.analyze_health(folder,self.plan,self.host,gpu,2)
            reversed_pair = dict(self.rows[1],before_present_ms=self.rows[1]['start_ms'],
                                 after_present_ms=self.rows[0]['start_ms'])
            save_health(folder,[self.rows[0],reversed_pair,*self.rows[2:]])
            with self.assertRaisesRegex(ValueError,'Non-monotonic QPC'):
                health.analyze_health(folder,self.plan,self.host,self.gpu,2)
            save_health(folder,self.rows)
            rounded = [dict(self.gpu[0],submit_ms='4.009'),*self.gpu[1:]]
            health.analyze_health(folder,self.plan,self.host,rounded,2)

    def test_requires_consistent_cross_frame_timing(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            save_health(folder,self.rows)
            gpu = [*self.gpu[:-1],dict(self.gpu[-1],prior_gap_ms='95')]
            with self.assertRaisesRegex(ValueError,'prior_gap_ms'):
                health.analyze_health(folder,self.plan,self.host,gpu,2)
            overlap = dict(self.rows[1],**{k:f'{float(self.rows[0][k])+5:.6f}' for k in health.TIMESTAMPS})
            save_health(folder,[self.rows[0],overlap,*self.rows[2:]])
            with self.assertRaisesRegex(ValueError,'Non-monotonic QPC'):
                health.analyze_health(folder,self.plan,self.host,self.gpu,2)

    def test_rejects_bad_luids_and_memory_and_handles_single_gpu(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            for changes,error in [(dict(worker_luid=MASTER),'Unexpected worker LUID'),
                                  (dict(master_budget=0),'Missing master local memory'),
                                  (dict(worker_nonlocal=-1),'Invalid worker_nonlocal')]:
                with self.subTest(changes=changes), self.assertRaisesRegex(ValueError,error):
                    save_health(folder,[dict(self.rows[0],**changes),*self.rows[1:]])
                    health.analyze_health(folder,self.plan,self.host,self.gpu,2)
            plan = dict(options=dict(self.plan['options'],single=True),experiment=dict(MASTER=MASTER))
            single = [dict(row,worker_luid='',worker_local=0,worker_budget=0,worker_nonlocal=0) for row in self.rows]
            save_health(folder,single)
            self.assertIsNone(health.analyze_health(folder,plan,self.host,self.gpu,2)['overall']['memory']['worker'])
            save_health(folder,[dict(single[0],worker_nonlocal=1),*single[1:]])
            with self.assertRaisesRegex(ValueError,'Unexpected worker memory'):
                health.analyze_health(folder,plan,self.host,self.gpu,2)

    def test_checks_snapshot_order_and_uses_warm_prefix(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            save_health(folder,self.rows)
            with self.assertRaisesRegex(ValueError,'Invalid warmup prefix'):
                health.analyze_health(folder,self.plan,self.host,self.gpu,1)
            with self.assertRaisesRegex(ValueError,'does not match active host frame key'):
                health.analyze_health(folder,self.plan,self.host[1:],self.gpu,2)
            future_logic = [dict(self.host[0],logic_ms='105000.000000'),*self.host[1:]]
            with self.assertRaisesRegex(ValueError,'GPU start precedes host logic'):
                health.analyze_health(folder,self.plan,future_logic,self.gpu,2)


if __name__ == '__main__':
    unittest.main()

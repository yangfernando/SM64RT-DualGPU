import contextlib
import csv
import io
import json
from pathlib import Path
import tempfile
import unittest

from tools.host import partition_report


def write_rows(path, rows):
    with path.open('w',newline='',encoding='utf-8') as output:
        writer = csv.DictWriter(output,fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)


def fixture(root, name, partition, *, interval=10, options=None, config=None, binaries=None, dynamic=4):
    folder = root/name
    folder.mkdir()
    single = partition=='single'
    opts = dict(test=name,scene=None,fixed_work=True,single=single,partition='adaptive' if single else partition,
                width=3840,gi=4,bounces=4,no_warmup=True,capture=0,target=0,natural=False,ticks=4)
    opts.update(options or {})
    experiment = dict(MODE='stripe' if partition.startswith('stripe') else partition,
                      MASTER='00000000-000161A5',WIDTH=3840,HEIGHT=2160,DI=1,GI=4,REFLECTIONS=2,
                      DENOISE=1,SPLIT_PASS='gi',PRESENT='tearing',BOUNCES=4,CAPTURE_EVERY=0)
    if not single:
        experiment['WORKER']='00000000-0001977E'
    if partition=='adaptive':
        experiment.update(SPLIT=25,SEGMENTS=4,LOCAL_PRIMARY=1,WIDE=1,POSE=1,STREAM=1)
    elif partition=='bottom':
        experiment.update(SPLIT=opts['worker_percent'],LOCAL_PRIMARY=1)
    elif partition.startswith('stripe'):
        experiment['STRIPE']=int(partition[6:])
    experiment.update(config or {})
    height = experiment['HEIGHT']
    if partition=='bottom':
        splits = [height-(height*opts['worker_percent']+50)//100]*3
    else:
        splits = {'single':[2160]*3,'adaptive':[1620,1400,1300],'stripe64':[1072]*3,
                  'stripe128':[1024]*3,'sample':[0]*3}[partition]
    plan = dict(options=opts,experiment=experiment,config=dict(vsync='false'),revision='fixture',
                binaries=binaries or {'host_route.exe':'one','rt64lib.dll':'two'},
                adapter_pci=dict(master='01:00.0',worker=None if single else '03:00.0'))
    (folder/'plan.json').write_text(json.dumps(plan),encoding='utf-8')
    (folder/'exit.txt').write_text('0',encoding='utf-8')
    (folder/'out.log').write_text('Render buffer: 3840X2160\n'*(1 if single else 2),encoding='utf-8')
    (folder/'err.log').write_text('',encoding='utf-8')
    rows = [dict(frame=i,tick=i+1,in_level=i,level=6 if i else 0,area=int(bool(i)),demo=0,
                 sub=0,target=0,width=3840,height=2160,static=2,dynamic=dynamic if i==2 else 4,
                 lights=1,interval_ms=interval,draw_ms=interval-.1,key=i+8 if i else 0,
                 reset=int(i<=1),logic_ms=33*(i+1),alpha=1) for i in range(4)]
    passes = [dict(serial=i+1,key=i+9,reset=int(not i),temporal=int(bool(i)),
                   resolve=0 if single else int(bool(i)),filter=1,split_y=split,gi_ms=4,
                   worker_gi_ms=0 if single else 2,copy_out_ms=0 if single else .1,
                   copy_in_ms=0 if single else .2,merge_ms=0 if single else .3)
              for i,split in enumerate(splits)]
    write_rows(folder/'frames.csv',rows)
    write_rows(folder/'gpu.live.csv',passes)
    return folder


class PartitionReport(unittest.TestCase):
    def test_comparison_supports_all_partitions_and_leaves_existing_files(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            ref = fixture(root,'single','single',interval=20)
            sentinel = ref/'report.json'
            sentinel.write_bytes(b'old report')
            candidates = [fixture(root,mode,mode,options={'worker_percent':35} if mode=='bottom' else None)
                          for mode in ('adaptive','stripe64','stripe128','sample','bottom')]
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                partition_report.main(['--reference',str(ref),*(str(p) for p in candidates)])
            result = json.loads(output.getvalue())
            self.assertEqual(result['mode'],'fixed_work')
            self.assertEqual(result['updates'],4)
            rows = {r['strategy']:r for r in result['runs']}
            self.assertEqual(set(rows),{'single','adaptive','stripe64','stripe128','sample','bottom35'})
            self.assertEqual(rows['single']['active']['fps'],50)
            self.assertEqual(rows['adaptive']['active']['fps'],100)
            self.assertEqual(rows['adaptive']['active']['p95_ms'],10)
            self.assertEqual(rows['adaptive']['active']['p99_ms'],10)
            self.assertEqual(rows['adaptive']['after_entry']['frames'],2)
            self.assertEqual(rows['adaptive']['entries'][0]['gpu']['worker_gi_ms'],2)
            self.assertIsNone(rows['adaptive']['ready_gap'])
            self.assertEqual(rows['adaptive']['speedup'],2)
            self.assertEqual(rows['adaptive']['by_level'],{'6':2})
            self.assertEqual(rows['adaptive']['gi_rows']['worker'],[540,860])
            self.assertEqual(rows['stripe64']['gi_rows']['worker'],[1088,1088])
            self.assertEqual(rows['stripe128']['gi_rows']['worker'],[1136,1136])
            self.assertEqual(rows['sample']['gi_rows'],dict(master=[2160,2160],worker=[2160,2160]))
            self.assertEqual(rows['bottom35']['gi_rows']['worker'],[756,756])
            for name in ('copy_out_ms','copy_in_ms','merge_ms'):
                self.assertGreater(rows['sample']['mean_gpu_ms'][name],0)
                self.assertEqual(rows['single']['mean_gpu_ms'][name],0)
            self.assertEqual(sentinel.read_bytes(),b'old report')
            self.assertFalse(any((p/'report.json').exists() for p in candidates))

    def test_rate_recovery_plan_and_trace_match(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            ref=fixture(root,'single','single')
            dual=fixture(root,'dual','adaptive',options=dict(fast_rebalance=True),
                         config=dict(FAST_REBALANCE=1))
            with self.assertRaisesRegex(ValueError,'fast rebalance trace'):
                partition_report.summarize(ref,[dual])
            path=dual/'gpu.live.csv'
            with path.open(newline='') as source:
                passes=list(csv.DictReader(source))
            for row in passes:
                row.update(master_ready_ms=20,worker_ready_ms=10,pose_cut=0,
                           payload_bytes=(2160-int(row['split_y']))*3840*8,pack_ms=0,
                           fast_rebalance=1,rate_recovered=0)
            write_rows(path,passes)
            result=partition_report.summarize(ref,[dual])['runs']
            self.assertEqual(result[1]['strategy'],'adaptive-fast-rebalance')
            file=dual/'plan.json'
            plan=json.loads(file.read_text())
            for changes in (dict(fast_rebalance=False),dict(no_stream=True),dict(gi=2),
                            dict(natural=True),dict(bounces=1)):
                file.write_text(json.dumps(dict(plan,options=dict(plan['options'],**changes))))
                with self.assertRaisesRegex(ValueError,'fast rebalance|stream|Transport'):
                    partition_report.summarize(ref,[dual])

    def test_ready_gap_uses_calibrated_durations_and_strict_threshold(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            ref = fixture(root,'single','single')
            dual = fixture(root,'dual','adaptive')
            path = dual/'gpu.live.csv'
            with path.open(newline='') as source:
                passes = list(csv.DictReader(source))
            for row,worker in zip(passes,[10,20,19]):
                row.update(master_ready_ms=20,worker_ready_ms=worker,pose_cut=0)
            write_rows(path,passes)
            result = partition_report.summarize(ref,[dual])['runs']
            self.assertIsNone(result[0]['ready_gap'])
            self.assertEqual(result[1]['ready_gap'],dict(frames=3,worker_later=0,p50_ms=1,p95_ms=10,under_5pct=1))

    def test_transport_controls_have_distinct_names(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for opts,mode,label in [
                (dict(full_primary=True,copy_segments=4),'bottom','bottom50-full-4'),
                (dict(direct_copy=True,copy_segments=4),'bottom','bottom50-local-4-direct'),
                (dict(packed_gi=True,copy_segments=4),'bottom','bottom50-local-4-r11g11b10'),
                (dict(packed_gi=True,round_gi=True,copy_segments=4),'bottom','bottom50-local-4-r11g11b10-rne'),
                (dict(copy_segments=1),'bottom','bottom50-local-1'),
                (dict(no_stream=True),'adaptive','adaptive-no-stream')]:
                with self.subTest(opts=opts):
                    summary = dict(active=dict(fps=10),levels={},partition=dict(MODE=mode,SPLIT=50),
                                   excluded=0,draw_ms=100,gpu_ms={})
                    report = dict(split_range=[1080,1080],transport=dict(frames=1))
                    plan = dict(options=opts,experiment=dict(HEIGHT=2160))
                    result = partition_report.summarize_run(root,summary,report,plan,summary)
                    self.assertEqual(result['strategy'],label)
                    self.assertEqual(result['transport'],report['transport'])

    def test_pairs_require_one_control_at_a_time_and_same_split(self):
        def case(name,local,segments,split=50):
            return dict(name=name,partition=dict(MODE='bottom',SPLIT=split,LOCAL_PRIMARY=local,
                        SEGMENTS=segments,STREAM=None),active=dict(fps=40+local,p99_ms=30-local),
                        transport=dict(mean_worker_primary_ms=2-local))
        rows = [case('both',1,4),case('base',0,None),case('local',1,1),case('smaller',0,1,25)]
        pairs = partition_report.transport_pairs(rows)
        self.assertEqual([(p['before'],p['after'],p['control']) for p in pairs],
                         [('base','local','LOCAL_PRIMARY'),('local','both','SEGMENTS')])
        self.assertEqual(pairs[0]['p99_delta_ms'],-1)
        self.assertAlmostEqual(pairs[0]['fps_ratio'],41/40)
        direct = case('direct',1,4)
        direct['partition']['DIRECT_COPY']=1
        queue_pairs=partition_report.transport_pairs(rows+[direct])
        self.assertEqual([(p['before'],p['after']) for p in queue_pairs if p['control']=='DIRECT_COPY'],
                         [('both','direct')])
        self.assertEqual(len(queue_pairs),3)
        packed = case('packed',1,4)
        packed['partition']['PACKED']=1
        compression=partition_report.transport_pairs(rows+[direct,packed])
        self.assertEqual([(p['before'],p['after']) for p in compression if p['control']=='PACKED'],
                         [('both','packed')])
        self.assertEqual(len(compression),4)
        rounded = case('rounded',1,4)
        rounded['partition'].update(PACKED=1,ROUND_GI=1)
        pairs = partition_report.transport_pairs([rows[0],packed,rounded])
        self.assertEqual([p['control'] for p in pairs],['PACKED','ROUND_GI'])
        stripe = case('stripe',0,None)
        stripe['partition'].update(MODE='stripe',STRIPE=64,SPLIT=None)
        packed['partition']=dict(stripe['partition'],PACKED=1,STRIPE=128)
        self.assertEqual(partition_report.transport_pairs([stripe,packed]),[])
        stripe['partition']['STRIPE']=128
        self.assertEqual(partition_report.transport_pairs([stripe,packed])[0]['control'],'PACKED')
        rows[2]['transport']=None
        self.assertEqual(partition_report.transport_pairs(rows),[])

    def test_rejects_realtime_capture_and_non_fixed_work(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            ref = fixture(root,'single','single')
            for index,opts in enumerate([dict(realtime=True),dict(capture=1),dict(fixed_work=False),
                                         dict(snapshot_gap=2)]):
                with self.subTest(opts=opts), self.assertRaisesRegex(ValueError,'Expected.*fixed-work'):
                    folder = fixture(root,f'adaptive-{index}','adaptive',options=opts)
                    partition_report.summarize(ref,[folder])

    def test_rejects_mismatched_budget_binary_and_per_update_workload(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            ref = fixture(root,'single','single')
            changes = [dict(options=dict(gi=8),config=dict(GI=8)),
                       dict(binaries={'rt64lib.dll':'different'}),dict(dynamic=9),dict(options=dict(scene='lobby'))]
            for index,kwargs in enumerate(changes):
                with self.subTest(kwargs=kwargs), self.assertRaisesRegex(ValueError,'mismatch'):
                    folder = fixture(root,f'adaptive-{index}','adaptive',**kwargs)
                    partition_report.summarize(ref,[folder])

    def test_rejects_duplicate_run_and_different_worker(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            ref = fixture(root,'single','single')
            adaptive = fixture(root,'adaptive','adaptive')
            stripe = fixture(root,'stripe','stripe64',config=dict(WORKER='00000000-00020001'))
            with self.assertRaisesRegex(ValueError,'Repeated run'):
                partition_report.summarize(ref,[adaptive,adaptive])
            with self.assertRaisesRegex(ValueError,'worker LUID mismatch'):
                partition_report.summarize(ref,[adaptive,stripe])


if __name__ == '__main__':
    unittest.main()

"""Synthetic camera traces. No hardware or game data is used."""
import contextlib
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tools.host import camera, check_live, live


class CameraAudit(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        (self.folder/'gpu.devices.csv').write_text('key,instances\n7,1\n80,50\n')
        self.passes = [dict(key='80',reset='1')]
        self.opts = dict(capture_start=10,level_camera=False)
        self.coverage = dict(frames=[dict(tick=10,hits=16,pixels=32,upper_hits=6,lower_hits=10,coverage=.5)])

    def audit(self,worker='80,1,1,2,3,-0.6,-0.8,0,0.8,50,1,8',master=None):
        trace = ','.join(camera.HEADER)+'\n'+worker+'\n'
        if master is None:
            master = worker.replace('80,1,','80,0,',1)
        (self.folder/'gpu.camera.csv').write_text(trace+master+'\n')
        return camera.audit_camera(self.folder,self.passes,self.opts,self.coverage)

    def test_local_sky_slots_and_asymmetric_binding(self):
        trace = ','.join(camera.HEADER)+',sky_index\n80,1,1,2,3,-1,0,0,0.8,50,1,8,2\n'
        trace += '80,0,1,2,3,-1,0,0,0.8,50,1,8,'
        path = self.folder/'gpu.camera.csv'
        path.write_text(trace+'4\n')
        row, = camera.audit_camera(self.folder,self.passes,self.opts)['frames']
        self.assertTrue(row['sky_bound'])
        self.assertEqual(row['master_sky_index'],4)
        path.write_text(trace+'-1\n')
        with self.assertRaisesRegex(ValueError,'sky binding'):
            camera.audit_camera(self.folder,self.passes,self.opts)

    def test_right_handed_forward_and_coverage(self):
        row, = self.audit()['frames']
        self.assertAlmostEqual(row['pitch_deg'],53.130102354)
        self.assertEqual(row['forward'],[.6,.8,0.])
        self.assertEqual(row['coverage'],.5)
        self.assertEqual(row['eye'],[1,2,3])

    def test_reject_incomplete_or_corrupt_pairs(self):
        for master in ('','80,0,1,2,4,-0.6,-0.8,0,0.8,50,1,8','80,1,1,2,3,-0.6,-0.8,0,0.8,50,1,8'):
            with self.assertRaises(ValueError):
                self.audit(master=master)
        for values in ('nan,2,3,-1,0,0,0.8,50','1,2,3,0,0,0,0.8,50',
                       '1,2,3,-1,0,0,0.8,49','1,2,3,-1,0,0,0,50'):
            with self.assertRaises(ValueError):
                self.audit('80,1,'+values+',1,8')

    def test_level_camera_must_begin_on_reset(self):
        self.opts['level_camera']=True
        with self.assertRaisesRegex(ValueError,'horizontal'):
            self.audit()
        self.passes[0]['reset']='0'
        with self.assertRaisesRegex(ValueError,'reset'):
            self.audit('80,1,1,2,3,-1,0,0,0.8,50,1,8')

    def realtime_fixture(self):
        rows = [dict(key='0')]
        passes = []
        trace = [','.join(camera.HEADER+['sky_index'])]
        for i,(tick,sub) in enumerate([(194,0),(198,0),(198,1),(199,0)]):
            key = str(81+i)
            rows.append(dict(key=key,tick=str(tick),sub=str(sub),level='16',area='1',frame=str(73+i),
                             reset=str(int(i<2))))
            passes.append(dict(key=key,serial=str(i+3),master_ready_ms='12',worker_ready_ms='12.1',
                               split_y='1080',reset=rows[-1]['reset'],temporal=str(int(i>=2)),
                               pose_cut='0',keep_split=str(int(i==1))))
            for worker in (1,0):
                trace.append(f'{key},{worker},1,2,3,-1,0,0,0.8,50,1,8,2')
        (self.folder/'gpu.camera.csv').write_text('\n'.join(trace)+'\n')
        return rows,passes

    def test_current_entry_snapshot(self):
        entry = dict(tick='419',in_level='1',sub='0',alpha='1',key='5817',reset='1')
        after = dict(entry,tick='420',in_level='2',alpha='.2',reset='0')
        self.assertEqual(check_live.check_entry_snapshots([entry,after]),[419])
        for change in (dict(sub='1'),dict(alpha='.024558'),dict(reset='0')):
            with self.assertRaisesRegex(ValueError,'entry tick 419'):
                check_live.check_entry_snapshots([dict(entry,**change)])

    def test_cut_comparison_needs_two_complete_poses_and_recovery(self):
        opts = dict(width=3840,gi=8,bounces=8,partition='adaptive',audit_camera=True)
        plan = dict(options=dict(opts,target=0,realtime=True),revision='rev',binaries={'host':'a'},
                    entry_view_trace=True,adapter_pci=dict(master='01:00.0',worker='03:00.0'))
        ref = dict(plan,options=dict(opts,capture=1,capture_start=656))
        rows = [dict(tick=str(656+i),key=str(100+i),level='26',area='1',sub='0',in_level=str(1+i),
                     static='5',dynamic='6',lights='1',alpha='1' if i<2 else '.01') for i in range(3)]
        frames = [dict(tick=656+i,eye=[1,2,3],forward=[0,0,-1 if i else 1],fov_deg=45,instances=50,
                       background=1,foreground=2,sky_bound=True) for i in range(3)]
        passes = [dict(key=r['key'],reset=str(int(i<2)),temporal=str(int(i==2)),resolve=str(int(i==2)))
                  for i,r in enumerate(rows)]
        report = dict(entry_cut_ticks=[657],entry_views=[dict(tick=t,post_entry_cut=t==657) for t in (656,657)],
                      camera_audit=dict(frames=frames,post_entry_cuts=[dict(tick=657,forward_dot=-1)]))
        locked = dict(report,camera_audit=dict(frames=[dict(f) for f in frames]))
        def verify():
            with patch.object(check_live,'inspect',side_effect=[
                    (plan,rows,passes,report),(ref,rows,passes,locked)]):
                return camera.compare_entry(Path('live'),Path('locked'),cut=True)
        self.assertEqual(verify()['recovery_tick'],658)
        for obj,changes in [(passes[2],dict(temporal='0')),(rows[1],dict(alpha='.1')),
                            (rows[2],dict(area='2')),(ref['options'],dict(capture_start=657)),
                            (locked,dict(entry_views=[])),(locked['camera_audit']['frames'][1],dict(eye=[3,2,1]))]:
            with patch.dict(obj,changes),self.assertRaises(ValueError):
                verify()

    def test_compare_entry_requires_same_binary_and_view(self):
        opts = dict(scene='bob',width=3840,gi=8,bounces=8,partition='adaptive',audit_camera=True)
        plan = dict(options=dict(opts,realtime=True),revision='rev',binaries={'host':'a'},
                    adapter_pci=dict(master='01:00.0',worker='03:00.0'))
        ref = dict(plan,options=dict(opts,capture=16))
        host = [dict(tick='419',in_level='1',reset='1',alpha='1',level='9',area='1',
                     static='5',dynamic='6',lights='1')]
        frame = dict(tick=419,eye=[1,2,3],forward=[0,0,-1],fov_deg=45,instances=50,
                     background=1,foreground=2,sky_bound=True)
        live_report = dict(held_scene=dict(first=419),current_entry_ticks=[419],
                           camera_audit=dict(frames=[frame]))
        def compare(reference=ref,**changes):
            locked = dict(live_report,camera_audit=dict(frames=[dict(frame,**changes)]))
            with patch.object(check_live,'inspect',side_effect=[
                    (plan,host,[],live_report),(reference,host,[],locked)]):
                return camera.compare_entry(Path('live'),Path('locked'))
        self.assertEqual(compare()['tick'],419)
        plan.update(entry_view_trace=True,options=dict(opts,target=0))
        self.assertEqual(compare()['uncapped'],'live')
        with self.assertRaisesRegex(ValueError,'counts differ'):
            compare(eye=[0,0,0])
        with self.assertRaisesRegex(ValueError,'paired'):
            compare(dict(ref,binaries={'host':'b'}))
        live_report['current_entry_ticks']=[]
        with self.assertRaisesRegex(ValueError,'Missing current entry'):
            compare()

    def test_capped_repeated_entry_and_skipped_subframes(self):
        for fps in (30,60,120,240):
            count = fps//30
            entry = [dict(tick='418',level='12',in_level='1',sub=str(i),target=str(fps),
                          alpha='1',key=str(418*8+i),reset=str(int(i==0))) for i in range(count)]
            rest = [dict(entry[i],tick='419',in_level='2',key=str(419*8+i),
                         alpha=str((i+1)/count),reset='0') for i in range(0,count,2)]
            self.assertEqual(check_live.check_entry_snapshots(entry+rest,fps),[418])
            with self.assertRaisesRegex(ValueError,'entry tick'):
                check_live.check_entry_snapshots(entry[:-1]+[dict(entry[-1],alpha='.5')],fps)
            for change in (dict(sub=str(count)),dict(alpha='nan'),dict(target='0')):
                with self.assertRaisesRegex(ValueError,'capped interpolation'):
                    check_live.check_entry_snapshots(entry+[dict(rest[0],**change)],fps)
        with self.assertRaisesRegex(ValueError,'entry tick'):
            check_live.check_entry_snapshots(entry[1:],240)

    def test_capped_cadence_separates_missing_updates_and_closing_tick(self):
        rows = [dict(tick=str(t),sub=str(s),level='12',area='1',in_level=str(t-418),logic_ms=str(33*t))
                for t,s in [(419,0),(419,2),(421,0),(422,0)]]
        visit, = check_live.capped_cadence(rows,120)['visits']
        self.assertEqual((visit['entry_frames'],visit['rendered_frames']),(2,4))
        self.assertEqual((visit['unseen_updates'],visit['omitted_subframes']),(1,5))
        for change in (dict(logic_ms='0'),dict(in_level='2'),dict(level='6')):
            with self.assertRaisesRegex(ValueError,'capped snapshot'):
                check_live.capped_cadence([rows[0],dict(rows[1],**change)],120)

    def test_capped_close_frames_verified_but_not_counted(self):
        rows,passes = self.realtime_fixture()
        for i,r in enumerate(rows[1:]):
            r.update(tick='10',sub=str(i+1),in_level='2')
        opts = dict(target=240,capture=0)
        report = camera.audit_camera(self.folder,passes[:2],opts,rows=rows[:3],tail=passes[2:])
        self.assertEqual((report['closing_pairs'],report['paired_frames']),(2,2))
        self.assertEqual([r['key'] for r in report['frames']],[81,82])
        with self.assertRaisesRegex(ValueError,'closing camera'):
            camera.audit_camera(self.folder,passes[:2],opts,rows=rows[:3],tail=passes[1:])
        with self.assertRaisesRegex(ValueError,'Extra camera'):
            camera.audit_camera(self.folder,passes[:2],opts,rows=rows[:3],tail=passes[2:3])
        path = self.folder/'gpu.camera.csv'
        path.write_text(path.read_text().replace('84,0,1,2','84,0,9,2'))
        with self.assertRaisesRegex(ValueError,'mismatched cameras'):
            camera.audit_camera(self.folder,passes[:2],opts,rows=rows[:3],tail=passes[2:])

    def test_capped_entry_repeated_reset_and_camera_drift(self):
        rows = [dict(key=str(5248+i),tick='656',sub=str(i),in_level='1',level='26',area='1')
                for i in (0,2,3)]
        frames = [dict(eye=[1,2,3],forward=[0,0,-1],fov_deg=45,instances=50,background=1,
                       foreground=2,sky_bound=True,reset=True,temporal=False) for _ in rows]
        entry, = camera.capped_entries(rows,frames)
        self.assertEqual((entry['subframes'],entry['history_resets'],entry['temporal_frames']),([0,2,3],3,0))
        frames[1]['fov_deg']=43
        with self.assertRaisesRegex(ValueError,'Changed view'):
            camera.capped_entries(rows,frames)

    def test_capped_entry_compares_every_subframe_at_scene_relative_start(self):
        opts = dict(scene='jrb',width=3840,gi=8,bounces=8,partition='adaptive',audit_camera=True)
        plan = dict(options=dict(opts,target=120,capture=0),revision='rev',binaries={'host':'a'},
                    adapter_pci=dict(master='01:00.0',worker='03:00.0'))
        ref = dict(plan,options=dict(opts,capture=16,target=30))
        r = dict(tick='419',in_level='1',reset='1',alpha='1',level='12',area='1',
                 static='5',dynamic='6',lights='1')
        f = dict(tick=419,eye=[1,2,3],forward=[0,0,-1],fov_deg=45,instances=50,
                 background=1,foreground=2,sky_bound=True)
        live_rows = [dict(r,tick='418',reset=str(int(i==0))) for i in range(2)]
        frames = [dict(f,tick=418) for i in range(2)]
        live_report = dict(held_scene=dict(first=418),current_entry_ticks=[418],camera_audit=dict(frames=frames))
        locked = dict(held_scene=dict(first=419),camera_audit=dict(frames=[f]))
        def compare():
            with patch.object(check_live,'inspect',side_effect=[
                    (plan,live_rows,[],live_report),(ref,[r],[],locked)]):
                return camera.compare_entry(Path('live'),Path('locked'))
        result = compare()
        self.assertEqual((result['tick'],result['reference_tick'],result['entry_frames']),(418,419,2))
        frames[1]['eye']=[3,2,1]
        with self.assertRaisesRegex(ValueError,'counts differ'):
            compare()

    def test_uncapped_default_entry(self):
        rows,passes = self.realtime_fixture()
        for r in rows[1:]:
            r['in_level'] = str(int(r['tick'])-193)
            r['demo'] = '0'
        result = camera.audit_camera(self.folder,passes,dict(target=0),rows=rows,entry_trace=True)
        self.assertEqual(result['entries'][0]['subframes'],[0])
        self.assertEqual(result['frames'][2]['sub'],1)
        self.assertEqual(result['frames'][2]['tick'],198)

    def test_post_entry_reversal_and_following_frame(self):
        rows = [dict(key=str(51+i),frame=str(43+i),level='26',area='1',demo='0',in_level=str(step))
                for i,step in enumerate((1,3,4))]
        frames = [dict(key=int(r['key']),tick=654+int(r['in_level']),reset=i<2,temporal=i==2,
                       forward=[0,0,-1 if i else 1]) for i,r in enumerate(rows)]
        with self.assertRaisesRegex(ValueError,'Unmarked'):
            camera.uncapped_cuts(rows,frames,set())
        event, = camera.uncapped_cuts(rows,frames,{657})
        self.assertEqual(event['forward_dot'],-1)
        self.assertEqual(event['following'],dict(key=53,tick=658,reset=False,temporal=True))
        frames[1]['forward'] = [0,0,1]
        self.assertIsNone(camera.uncapped_cuts(rows[:-1],frames[:-1],{657})[0]['following'])
        rows[-1]['area'] = '2'
        self.assertIsNone(camera.uncapped_cuts(rows,frames,{657})[0]['following'])
        rows[0]['frame'] = '39'
        with self.assertRaisesRegex(ValueError,'Missing post-entry'):
            camera.uncapped_cuts(rows,frames,{657})

    def test_realtime_gap_and_interpolation(self):
        rows,passes = self.realtime_fixture()
        frames = camera.audit_camera(self.folder,passes,dict(realtime=True),rows=rows)['frames']
        self.assertEqual([(r['tick'],r['sub']) for r in frames],[(194,0),(198,0),(198,1),(199,0)])
        balance = check_live.balance_report(rows[1:],passes)
        camera.annotate_balance(frames,balance)
        first,second = balance['reset']['events']
        self.assertNotIn('confirmation',first['camera'])
        self.assertTrue(second['camera']['cut']['keep_split'])
        self.assertEqual(second['camera']['confirmation']['tick'],199)
        self.assertTrue(second['camera']['confirmation']['temporal'])
        frames[-1]['key'] += 1
        with self.assertRaisesRegex(ValueError,'disagree'):
            camera.annotate_balance(frames,balance)

    def test_realtime_unpaired_camera_rejected(self):
        rows,passes = self.realtime_fixture()
        for hosts in (None,rows[:-1],rows[::-1]):
            with self.assertRaises(ValueError):
                camera.audit_camera(self.folder,passes,dict(realtime=True),rows=hosts)
        with self.assertRaisesRegex(ValueError,'Extra camera'):
            camera.audit_camera(self.folder,passes[:-1],dict(realtime=True),rows=rows[:-1])
        path = self.folder/'gpu.camera.csv'
        path.write_text(path.read_text().replace('83,0,1,2','83,0,1,3'))
        with self.assertRaisesRegex(ValueError,'Tick 198'):
            camera.audit_camera(self.folder,passes,dict(realtime=True),rows=rows)

    def test_paired_pitch_experiment(self):
        normal = self.audit()['frames']
        self.opts['level_camera']=True
        level = self.audit('80,1,1,2,3,-1,0,0,0.8,50,1,8')['frames']
        pair, = camera.compare_rows(normal,level,10)
        self.assertEqual((pair['tick'],pair['hits']),(10,16))
        for change in (dict(eye=[1,2,4]),dict(forward=[0,0,1]),dict(instances=51),
                       dict(fov_deg=50),dict(pixels=31),dict(tick=11)):
            with self.assertRaises(ValueError):
                camera.compare_rows(normal,[dict(level[0],**change)],10)

    def test_invalid_cli_rejected_before_hardware(self):
        with patch.object(live,'adapters',side_effect=AssertionError('unexpected GPU access')), \
                contextlib.redirect_stderr(io.StringIO()):
            for flags in (['--audit-camera'],['--level-camera'],['--audit-camera','--audit-devices'],
                          ['--audit-camera','--test','camera','--fixed-work'],
                          ['--audit-camera','--test','camera','--realtime'],
                          ['--audit-camera','--target','60'],
                          ['--audit-camera','--target','60','--test','camera','--natural'],
                          ['--audit-camera','--target','60','--test','camera','--single'],
                          ['--audit-camera','--target','60','--test','camera','--capture','1'],
                          ['--audit-camera','--audit-health','--realtime','--test','camera','--single'],
                          ['--audit-camera','--audit-health','--realtime','--test','camera','--partition','bottom'],
                          ['--audit-camera','--audit-health','--realtime'],
                          ['--level-camera','--audit-camera','--audit-devices','--audit-resources',
                           '--test','camera','--capture','1','--capture-start','419','--ticks','422']):
                with self.assertRaises(SystemExit):
                    live.main(flags)

"""CPU checks for same-input host captures across a level change."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tools.host import check_reverse as swap


def fixture():
    plans = []
    for i,role in enumerate(('s','fwd','rev')):
        opts = dict(test=role,single=i==0,reverse_pair=i==2,audit_filter=True,
                    capture=1,capture_start=1,ticks=4,scene='bob',width=16,gi=8,bounces=8,
                    partition='adaptive',probe_worker=i>0,audit_resources=i>0,audit_devices=i>0)
        gpu = dict(MASTER='B' if i==2 else 'A',GI=8,BOUNCES=8)
        if i:
            gpu['WORKER']='B' if i==1 else 'A'
        pci = dict(master='03:00.0' if i==2 else '01:00.0',
                   worker=[None,'03:00.0','01:00.0'][i])
        plans.append(dict(revision='v',config={},binaries={'host_route.exe':'a','base.zip':'b','rt64lib.dll':'c'},
                          options=opts,experiment=gpu,adapter_pci=pci))
    return plans


class HostReverse(unittest.TestCase):
    def setUp(self):
        self.plans = fixture()
        self.rows = [dict(tick=str(t),key=str(t*8) if level else '0',level=str(level),
                          reset=str(int(t==3)),area='1',sub='0',in_level='1',static='7',dynamic='1',lights='4')
                     for t,level in enumerate([16,0,9,9],1)]

    def test_strict_triplet(self):
        swap.check_plans(self.plans)
        for group,key,value in [('adapter_pci','master','01:00.0'),('experiment','WORKER','B'),
                                ('experiment','GI',4),('options','reverse_pair',False),
                                ('options','scene','jrb'),('options','audit_devices',False),
                                ('options','probe_worker',False),('options','single',True),
                                ('binaries','rt64lib.dll','d')]:
            plans = deepcopy(self.plans)
            plans[2][group][key]=value
            with self.subTest(key=key),self.assertRaises(ValueError):
                swap.check_plans(plans)

    def test_capture_requires_both_sides_of_transition(self):
        opts = self.plans[0]['options']
        self.assertEqual(swap.capture_window(self.rows,opts),(3,[1,3,4],[2]))
        for options in (dict(opts,capture_start=3),dict(opts,ticks=3),dict(opts,scene='jrb')):
            with self.assertRaises(ValueError):
                swap.capture_window(self.rows,options)
        self.rows[2]['reset']='0'
        with self.assertRaises(ValueError):
            swap.capture_window(self.rows,opts)

    def test_dense_single_can_start_at_entry_but_needs_prior_ground_frames(self):
        opts = dict(self.plans[0]['options'],capture_start=3)
        self.assertEqual(swap.capture_window(self.rows,opts,entry_history=True),(3,[3,4],[]))
        with self.assertRaises(ValueError):
            swap.capture_window(self.rows[2:],opts,entry_history=True)

    def test_reject_sparse_control_in_strict_history_mode(self):
        self.plans[0]['options'].update(ticks=5,capture=2)
        for plan in self.plans[1:]:
            plan['options'].update(audit_import=True,audit_history=True,capture_start=3)
        rows = self.rows+[dict(self.rows[-1],tick='5',key='40')]
        report = dict(history_audit=dict(skipped_temporal_ticks=[3],pairs=[dict(tick=4)],
                                        merge_pixels_checked=12),import_audit=dict(pixels=12))
        with patch.object(swap.check_live,'inspect',side_effect=[
                (plan,rows,[],report) for plan in self.plans]):
            with self.assertRaisesRegex(ValueError,'Missing single GPU captures at ticks .*4'):
                swap.compare(Path('s'),Path('fwd'),Path('rev'),True,True)

    def test_history_requires_all_pairs_and_full_merge(self):
        opts = dict(capture_start=3,ticks=4)
        history = dict(skipped_temporal_ticks=[3],pairs=[dict(tick=4)],merge_pixels_checked=12)
        report = dict(history_audit=history,import_audit=dict(pixels=12))
        tracks = [self.rows]*3
        self.assertEqual(swap.check_entry_history(3,opts,tracks,[{},report,report]),[3,4])
        for override in (dict(skipped_temporal_ticks=[]),dict(pairs=[]),dict(merge_pixels_checked=11)):
            bad = dict(report,history_audit=dict(history,**override))
            with self.assertRaises(ValueError):
                swap.check_entry_history(3,opts,tracks,[{},report,bad])

    def courtyard(self):
        rows = [dict(self.rows[0],tick=str(t),key=str(t*8),level=str(level),
                     in_level=str(max(1,t-2)),reset=str(int(t<5)))
                for t,level in enumerate([16,6,26,26,26],1)]
        for i,plan in enumerate(self.plans):
            plan['options'].update(scene=None,capture_start=3,ticks=5,audit_camera=i>0,
                                   audit_history=i>0,audit_import=i>0)
        poses = [dict(tick=t,eye=[0,0,t],forward=[0,0,1 if t==3 else -1],fov_deg=45,
                      instances=54,background=1,foreground=10,sky_bound=True) for t in (3,4,5)]
        report = dict(filtered=5,entry_cut_ticks=[4],camera_audit=dict(frames=poses),
                      history_audit=dict(skipped_temporal_ticks=[3,4],pairs=[dict(tick=5)],
                                         merge_pixels_checked=32),import_audit=dict(pixels=32))
        return rows,[dict(filtered=5,entry_cut_ticks=[4]),report,deepcopy(report)]

    def test_courtyard_requires_a_real_cut_and_exact_recovery_tick(self):
        rows,reports = self.courtyard()
        ticks = [3,4,5]
        opts = self.plans[1]['options']
        self.assertEqual(swap.capture_window(rows,opts,entry_history=True,courtyard_cut=True),(3,ticks,[]))
        with self.assertRaisesRegex(ValueError,'lobby'):
            swap.capture_window(rows[:1]+rows[2:],opts,entry_history=True,courtyard_cut=True)
        with self.assertRaisesRegex(ValueError,'Incomplete'):
            swap.check_entry_history(3,opts,[rows]*3,reports)
        self.assertEqual(swap.check_entry_history(3,opts,[rows]*3,reports,courtyard_cut=True),ticks)
        def verify():
            return swap.courtyard_evidence(3,ticks,[rows]*3,reports)
        self.assertEqual(verify()['forward_dot'],-1)
        for change in (dict(level='6'),dict(area='2'),dict(reset='1'),dict(in_level='1')):
            with patch.dict(rows[-1],change),self.assertRaisesRegex(ValueError,'sequence'):
                verify()
        with patch.dict(reports[0],entry_cut_ticks=[]),self.assertRaisesRegex(ValueError,'one post-entry'):
            verify()
        with patch.dict(reports[2]['camera_audit'],frames=[]),self.assertRaisesRegex(ValueError,'camera pair'):
            verify()
        reports[1]['camera_audit']['frames'][1]['forward'] = [0,0,1]
        with self.assertRaisesRegex(ValueError,'differs'):
            verify()
        reports[2]['camera_audit']['frames'][1]['forward'] = [0,0,1]
        with self.assertRaisesRegex(ValueError,'reversal'):
            verify()

    def test_courtyard_history_inputs_and_temporal_seam(self):
        rows,reports = self.courtyard()
        dirs = list(map(Path,('s','fwd','rev')))
        table = [dict(key=r['key'],split_y='4',temporal=str(int(r['reset']=='0'))) for r in rows]
        def inspect(folder,**kwargs):
            i = dirs.index(folder)
            return self.plans[i],rows,table,reports[i]
        def hashes(folder,tick,*args,history=False):
            self.assertEqual(history,folder!=dirs[0] and tick==5)
            return dict.fromkeys(swap.FORMATS,'ok')
        stale = partial = seam = False
        def output(command):
            recovered = command[1].name=='gpu-5'
            self.assertEqual(len(command),11 if recovered else 7)
            if recovered:
                self.assertEqual(command[8].name,'gpu-4')
            reused = int(recovered or stale and command[1].name=='gpu-4')
            return json.dumps(dict(rgb_max=0,gi_rmse=0,history_max=0,reused=reused*2,
                                   master_reused=reused,worker_reused=0 if partial else reused,
                                   temporal_rmse=0,seam_temporal_rmse=0,gi_temporal_rmse=0,
                                   gi_seam_temporal_rmse=int(seam)))
        with patch.object(swap.check_live,'inspect',side_effect=inspect), \
                patch.object(swap,'hashes',side_effect=hashes), \
                patch.object(swap.subprocess,'check_output',side_effect=output):
            self.assertTrue(swap.compare(*dirs,courtyard_cut=True)['passed'])
            stale = True
            self.assertFalse(swap.compare(*dirs,courtyard_cut=True)['passed'])
            stale,partial = False,True
            self.assertFalse(swap.compare(*dirs,courtyard_cut=True)['passed'])
            partial,seam = False,True
            self.assertFalse(swap.compare(*dirs,courtyard_cut=True)['passed'])

    def test_hash_stride_and_short_filter(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder/'gpu-3.ppm').write_bytes(b'P6\n1 1\n255\nabc')
            (folder/'gpu-3.rgba16f').write_bytes(bytes(8))
            filtered = folder/'gpu-3-filtered.rgba16f'
            filtered.write_bytes(bytes(8))
            self.assertEqual(len(swap.hashes(folder,3,1,1)),3)
            filtered.write_bytes(bytes(7))
            with self.assertRaisesRegex(ValueError,'length'):
                swap.hashes(folder,3,1,1)

    def test_compare_detects_stale_history_and_filter_difference(self):
        dirs = list(map(Path,('s','fwd','rev')))
        table = [dict(key=r['key'],split_y='4',temporal='0' if r['reset']=='1' else '1')
                 for r in self.rows if int(r['key'])]
        stale = mismatch = False
        def inspect(folder,**kwargs):
            return self.plans[dirs.index(folder)],self.rows,table,dict(filtered=3)
        def output(command):
            reused = int(stale or command[1].name!='gpu-3')
            return json.dumps(dict(rgb_max=0,gi_rmse=0,history_max=0,reused=reused*2,
                                   master_reused=reused,worker_reused=reused))
        def hashes(folder,tick,*args):
            return {k:int(mismatch and folder==dirs[-1] and tick==4 and 'filtered' in k) for k in swap.FORMATS}
        with patch.object(swap.check_live,'inspect',side_effect=inspect), \
             patch.object(swap,'hashes',side_effect=hashes), \
             patch.object(swap.subprocess,'check_output',side_effect=output):
            self.assertTrue(swap.compare(*dirs)['passed'])
            stale = True
            result = swap.compare(*dirs)
            self.assertFalse(result['passed'])
            self.assertIn('retained history',result['errors'][0])
            stale,mismatch = False,True
            result = swap.compare(*dirs)
            self.assertFalse(result['passed'])
            self.assertIn('filtered',result['errors'][0])

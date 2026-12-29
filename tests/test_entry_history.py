"""Synthetic entry and hard-cut subframes; no host files or GPUs required."""
import contextlib
import io
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

from tools.host import entry_history as audit, live


class EntryHistory(unittest.TestCase):
    def setUp(self):
        self.rows = []
        self.passes = []
        self.log = ''
        self.opts = dict(audit_entry_history=True,audit_camera=True,test='entry',target=60,width=1280,
                         ticks=970,bounces=2,gi=2,partition='adaptive')
        for tick in (655,657):
            if tick==657:
                self.log += 'EntryCut 655 657\n'
            for sub in (0,1):
                key = str(8*tick+sub)
                self.rows.append(dict(key=key,tick=str(tick),in_level=str(tick-654),level='26',
                                      area='1',demo='0',sub=str(sub)))
                self.passes.append(dict(key=key,split_y='4',reset=str(1-sub),temporal=str(sub),resolve=str(sub)))
                self.log += f'EntryView {key} {int(tick==657)} {sub}\n'

    def test_strict_settings_and_cli(self):
        plan = dict(options=self.opts,experiment=dict(AUDIT_ENTRY_HISTORY=1,DENOISE=1),entry_view_trace=True)
        self.assertEqual(audit.settings(plan),(True,True))
        self.assertEqual(audit.settings(dict(options={},experiment={})),(False,False))
        for change in (dict(single=True),dict(target=30),dict(width=3840),dict(ticks=1201),
                       dict(capture=1),dict(natural=True),dict(audit_camera=False)):
            with self.assertRaises(ValueError):
                audit.settings(dict(plan,options=dict(self.opts,**change)))
        with patch.object(live,'adapters',side_effect=AssertionError('unexpected GPU access')), \
                contextlib.redirect_stderr(io.StringIO()):
            for flags in ([],['--target','120','--audit-camera','--test','entry','--bounces','2']):
                with self.assertRaises(SystemExit):
                    live.main(['--audit-entry-history',*flags])

    def test_hard_cut_uses_previous_presented_tick(self):
        cuts = audit.cuts(self.log,self.rows)
        self.assertEqual(cuts,{657})
        records = audit.decisions(self.log,self.rows,self.passes,cuts)
        self.assertTrue(records[1]['post_entry_cut'])
        self.assertTrue(records[1]['draws'][0]['original'])
        self.assertFalse(records[1]['draws'][0]['effective'])
        for line in ['EntryCut 656 657','EntryCut 655 659','EntryCut 655 657\nEntryCut 655 657']:
            with self.assertRaises(ValueError):
                audit.cuts(line,self.rows)
        self.rows[-2]['area']='2'
        with self.assertRaises(ValueError):
            audit.cuts(self.log,self.rows)

    def test_uncapped_keys_use_present_sequence_and_reject_duplicates(self):
        opts = dict(self.opts,target=0,audit_entry_history=False)
        plan = dict(options=opts,experiment={},entry_view_trace=True,entry_cut_trace=True,entry_snapshot='current')
        self.assertEqual(audit.settings(plan),(True,False))
        for change in (dict(fixed_work=True),dict(capture=1),dict(audit_camera=False)):
            with self.assertRaises(ValueError):
                audit.settings(dict(plan,options=dict(opts,**change)))
        rows = [dict(r,frame=str(i),key=str(8+i)) for i,r in enumerate(self.rows[::2],9000)]
        passes = [dict(p,key=r['key']) for r,p in zip(rows,self.passes[::2])]
        log = 'EntryView 9008 0 0\nEntryCut 655 657\nEntryView 9009 1 0\n'
        cuts = audit.cuts(log,rows)
        records = audit.decisions(log,rows,passes,cuts,uncapped=True)
        self.assertEqual([r['tick'] for r in records],[655,657])
        for change in (dict(frame='9000'),dict(sub='1')):
            with self.assertRaises(ValueError):
                audit.decisions(log,[rows[0],dict(rows[1],**change)],passes,cuts,uncapped=True)
        with self.assertRaises(ValueError):
            audit.decisions(log,rows,[passes[0],dict(passes[1],reset='0')],cuts,uncapped=True)
        with self.assertRaises(ValueError):
            audit.decisions(log,rows,passes,uncapped=True)

    def test_fail_closed_on_lost_or_stale_history(self):
        for change in (dict(reset='1'),dict(temporal='0'),dict(resolve='0'),dict(key='500')):
            with self.assertRaises(ValueError):
                audit.decisions(self.log,self.rows,self.passes[:-1]+[dict(self.passes[-1],**change)],{657})
        for log in (self.log.replace('5241 0 1','5241 0 0'),self.log+'EntryView 6000 0 0\n',
                    self.log.replace('5256 1 0','5256 1 1'),self.log.replace('5240','bad')):
            with self.assertRaises(ValueError):
                audit.decisions(log,self.rows,self.passes,{657})

    def test_no_history_weight_on_reset_and_no_stray_input(self):
        entries = audit.decisions(self.log,self.rows,self.passes,{657})[:1]
        opts = dict(self.opts,width=16)
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)
            reset = path/'gpu-5240.rgba16f'
            reset.write_bytes(struct.pack('<6xe',2)*144)
            for suffix in ('.rgba16f','-batch.rgba16f','-prev.rgba16f','-flow.rg16f'):
                (path/('gpu-5241'+suffix)).touch()
            def check():
                return audit.verify_pixels(path,entries,opts,lambda *args:
                    dict(previous_tick=5240,tick=5241,reused=100,pixels=144))
            self.assertEqual(check()['pairs'][0]['key'],5241)
            (path/'gpu-5240-prev.rgba16f').touch()
            with self.assertRaisesRegex(ValueError,'stale'):
                check()
            reset.write_bytes(struct.pack('<6xe',4)*144)
            with self.assertRaisesRegex(ValueError,'reset GI'):
                check()

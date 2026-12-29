import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest

from tools.host.convergence import Frame, analyze, main, read_frames


class Convergence(unittest.TestCase):
    def test_reports_first_frame_and_confirmation_in_original_coordinates(self):
        frames = [Frame(400,.2,True),Frame(401,.04,False),Frame(402,.03,False),
                  Frame(403,.01,False),Frame(404,.9,False)]
        result = analyze(frames)
        event, = result['events']
        self.assertEqual((event['cut_frame'],event['first_balanced_frame'],event['confirmation_frame']),
                         (400,401,403))
        self.assertEqual((event['frames_to_balance'],event['frames_to_confirm']),(1,3))
        self.assertIsNone(event['next_cut_frame'])
        self.assertEqual(event['status'],'converged')

    def test_cut_boundaries_stop_runs_and_distinguish_truncation(self):
        frames = [Frame(410,.01,True),Frame(411,.01,False),Frame(412,.2,True),
                  Frame(413,.3,False),Frame(414,.3,True),Frame(415,.01,False)]
        result = analyze(frames)
        first, second, last = result['events']
        self.assertEqual((result['short_windows'],result['unresolved_with_enough_frames']),(3,0))
        longer = analyze(frames+[Frame(416,.2,False)])
        self.assertEqual((longer['short_windows'],longer['unresolved_with_enough_frames']),(2,1))
        self.assertEqual((first['window_end_frame'],first['next_cut_frame']),(411,412))
        self.assertEqual((first['status'],first['termination']),('insufficient_consecutive_frames','next_cut'))
        self.assertEqual((second['status'],second['termination']),('no_qualifying_frame','next_cut'))
        self.assertEqual((last['status'],last['termination']),('insufficient_consecutive_frames','record_end'))
        self.assertIsNone(last['first_balanced_frame'])

    def test_strict_threshold_and_interrupted_streak(self):
        frames = [Frame(1,.01,True),Frame(2,.05,False),Frame(3,.01,False),Frame(4,.01,False)]
        event, = analyze(frames,consecutive=2)['events']
        self.assertEqual(event['frames_to_balance'],2)
        self.assertEqual(event['confirmation_frame'],4)

    def test_gaps_and_missing_timestamps_cannot_bridge_a_streak(self):
        left = [Frame(1,0.,True),Frame(2,0.,False)]
        for lost,termination in [([], 'frame_gap'), ([Frame(3,None,False)], 'missing_ready_time')]:
            with self.subTest(termination=termination):
                event, = analyze(left+lost+[Frame(4,0.,False),Frame(5,0.,False),Frame(6,0.,False)])['events']
                self.assertEqual(event['termination'],termination)
                self.assertEqual(event['last_observed_frame'],2)
                self.assertIsNone(event['frames_to_balance'])
        result = analyze([Frame(0,0.,False),Frame(1,None,True),Frame(2,0.,False)])
        self.assertEqual(result['events'][0]['status'],'no_observation')

    def test_schedule_uses_absolute_frame_numbers_and_trims_warmup(self):
        frames = [Frame(i,.01,i==305) for i in range(250,680)]
        recorded = analyze(frames,start_frame=300)
        self.assertEqual([e['cut_frame'] for e in recorded['events']],[305])
        scheduled = analyze(frames,start_frame=300,cut_period=125)
        self.assertEqual([e['cut_frame'] for e in scheduled['events']],[375,500,625])
        self.assertEqual(scheduled['median_frames_to_balance'],0)
        shifted = analyze(frames,start_frame=300,cut_period=125,first_cut=15)
        self.assertEqual([e['cut_frame'] for e in shifted['events']],[390,515,640])

    def test_no_cuts_and_invalid_parameters(self):
        frame = Frame(0,0.,False)
        result = analyze([frame])
        self.assertEqual(result['cut_count'],0)
        self.assertIsNone(result['median_frames_to_balance'])
        for args in (dict(threshold=float('nan')),dict(threshold=0),dict(consecutive=0),
                     dict(start_frame=-1),dict(first_cut=7),dict(cut_period=0)):
            with self.subTest(args=args), self.assertRaises(ValueError):
                analyze([frame],**args)

    def test_csv_requires_ready_columns_and_explicit_cut_source(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)/'passes.csv'
            path.write_text('serial,key,reset,gi_ms,worker_gi_ms\n1,8,1,1,1\n',encoding='utf-8')
            with self.assertRaisesRegex(ValueError,'missing required columns.*master_ready_ms'):
                read_frames(path)
            path.write_text('frame,master_ready_ms,worker_ready_ms\n400,10,8\n401,10,10\n',encoding='utf-8')
            with self.assertRaisesRegex(ValueError,'missing required columns.*pose_cut'):
                read_frames(path)
            self.assertEqual(read_frames(path,False)[0],Frame(400,.2,False))
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                main([str(path),'--cut-period','100','--consecutive','1'])
            result = json.loads(output.getvalue())
            self.assertEqual(result['cut_source'],'replay_schedule')
            self.assertEqual(result['inputs'][0]['events'][0]['frames_to_balance'],1)

    def test_csv_rejects_bad_order_invalid_flags_and_ready_times(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)/'passes.csv'
            header = 'frame,master_ready_ms,worker_ready_ms,pose_cut\n'
            for row, message in [('5,1,2,9\n','pose_cut must be 0 or 1'),
                                 ('5,nan,2,0\n','must be finite'),('5,1,-1,0\n','must be finite'),
                                 ('5,1,2,0\n5,1,2,0\n','must be increasing')]:
                with self.subTest(row=row), self.assertRaisesRegex(ValueError,message):
                    path.write_text(header+row,encoding='utf-8')
                    read_frames(path)
            path.write_text(header+'3,,2,1\n4,0,2,0\n5,1,2,0\n',encoding='utf-8')
            frames = read_frames(path)
            self.assertEqual(frames,[Frame(3,None,True),Frame(4,None,False),Frame(5,.5,False)])

    def test_host_cannot_confirm_across_another_type_of_event(self):
        csv = ('serial,key,reset,pose_cut,master_ready_ms,worker_ready_ms\n'
               '1,16,1,0,10,10\n2,24,0,1,10,10\n3,32,1,0,10,10\n')
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)/'gpu.live.csv'
            path.write_text(csv,encoding='utf-8')
            for resets,reason in [(True,'pose_cut'),(False,'reset')]:
                result = analyze(read_frames(path,host_resets=resets),consecutive=2)
                self.assertEqual(result['converged_cuts'],0)
                self.assertEqual(result['events'][0]['termination'],reason)

    def test_host_pose_events_and_resets_are_separate_and_keep_serial_and_key(self):
        csv = ('serial,key,reset,pose_cut,master_ready_ms,worker_ready_ms\n'
               '1,7,1,1,,\n2,7,0,0,,\n'
               '3,1944,1,0,20,10\n4,1952,0,0,10,10\n5,1960,0,0,10,10\n'
               '6,1968,0,1,10,10\n7,1976,0,0,10,10\n')
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)/'gpu.live.csv'
            path.write_text(csv,encoding='utf-8')
            for args,source,serial,key,delay,confirmed in [
                    ([], 'pose_cut', 6,1968,0,1976),
                    (['--host-resets'], 'reset', 3,1944,1,1960)]:
                with self.subTest(source=source):
                    output = io.StringIO()
                    with contextlib.redirect_stdout(output):
                        main([str(path),'--consecutive','2',*args])
                    result = json.loads(output.getvalue())
                    self.assertEqual(result['cut_source'],source)
                    run, = result['inputs']
                    self.assertEqual((run['frame_column'],run['first_observed_frame']),('serial',3))
                    event, = run['events']
                    self.assertEqual((event['cut_frame'],event['host_keys']['cut']),(serial,key))
                    self.assertEqual((event['frames_to_balance'],event['host_keys']['confirmation']),(delay,confirmed))


if __name__ == '__main__':
    unittest.main()

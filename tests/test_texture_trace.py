"""Stock host texture diagnostics without any game assets."""
import contextlib
import io
import unittest
from unittest.mock import patch

from tools.host import live, texture_trace as trace


class TextureTrace(unittest.TestCase):
    def setUp(self):
        self.out = "fs: mounting './res/base.zip'\n"
        events = []
        for i,name in enumerate(trace.SKIES,1):
            events.append(f'TextureTrace file {i} {trace.PREFIX}{name}.png')
            events.append(f'unknown texture format: {chr(96)}{trace.PREFIX}{name}{chr(96)}, skipping')
            events.append(f'TextureTrace upload {i} 1 248 248 992 246016')
        events.append(f'unknown texture format: {chr(96)}{trace.ENDING}{chr(96)}, skipping')
        events.extend(['TextureTrace draw 80 1','TextureTrace draw 81 9','TextureTrace draw 82 0'])
        self.err = '\n'.join(events)
        self.rows = [dict(key='0')]
        self.views = []
        for i,level in enumerate([16,12,6]):
            self.rows.append(dict(key=str(80+i),tick=str(100+i),level=str(level),area='1'))
            self.views.append(dict(key=80+i,tick=100+i,sky_bound=i!=2))

    def test_outdoor_and_indoor(self):
        result = trace.audit(self.out,self.err,self.rows,self.views)
        self.assertEqual((result['paired_uploads'],result['draws'],result['precache_skips']),(10,3,11))
        self.assertEqual([r['sky'] for r in result['usage']],['water','clouds',None])

    def test_reject_duplicate_pack_and_unknown_skip(self):
        with self.assertRaisesRegex(ValueError,'base pack'):
            trace.audit(self.out+"fs: mounting 'C:/game/res/base.zip'\n",self.err,self.rows,self.views)
        with self.assertRaisesRegex(ValueError,'precache'):
            trace.audit(self.out,self.err.replace(trace.ENDING,'unexpected'),self.rows,self.views)

    def test_bad_trace(self):
        for before,after in [('upload 1 ','upload 2 '),('246016','246017'),('992','991'),
                             ('draw 81 9','draw 81 1'),('draw 82 0','draw 82 9'),
                             ('draw 81 9','draw 81 11'),('draw 80 1','draw 90 1'),
                             ('clouds.png','water.png'),('clouds.png','clouds.dds'),
                             ('upload 1 ','bad 1 '),('\nTextureTrace draw 82 0','')]:
            with self.subTest(before=before,after=after), self.assertRaises(ValueError):
                trace.audit(self.out,self.err.replace(before,after),self.rows,self.views)
        with self.assertRaisesRegex(ValueError,'before paired'):
            trace.audit(self.out,'TextureTrace draw 80 1\n'+self.err,self.rows,self.views)
        self.views[0]['sky_bound'] = False
        with self.assertRaisesRegex(ValueError,'DXR views'):
            trace.audit(self.out,self.err,self.rows,self.views)

    def test_cli_rejects_missing_camera(self):
        with patch.object(live,'adapters',side_effect=AssertionError('unexpected GPU access')), \
                contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            live.main(['--audit-textures','--test','textures','--realtime','--audit-health'])

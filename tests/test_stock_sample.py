import struct
import tempfile
import unittest
from pathlib import Path

from tools.dev import stock_sample as stock


class StockSample(unittest.TestCase):
    def test_isolated_copy_checks_source_bytes_and_rejects_reuse(self):
        with tempfile.TemporaryDirectory(dir=stock.BUILD) as tmp:
            src = Path(tmp)/'source'
            src.mkdir()
            dst = Path(tmp)/'output'
            rel = Path('main.cpp')
            (src/rel).write_bytes(b'// original\r\n')
            files = stock.copy_source(dst,src,[rel])
            stock.verify_files(dst,files)
            with self.assertRaises(FileExistsError):
                stock.copy_source(dst,src,[rel])
            (dst/rel).write_bytes(b'// changed\n')
            with self.assertRaisesRegex(ValueError,'Stock file differs'):
                stock.verify_files(dst,files)
            stock.verify_files(src,files)

    def test_paths_rejected_before_copy(self):
        with tempfile.TemporaryDirectory(dir=stock.BUILD) as tmp:
            for names in (['a','A'],['../outside']):
                with self.assertRaisesRegex(ValueError,'Invalid or overlapping'):
                    stock.copy_source(Path(tmp)/'out',Path(tmp),map(Path,names))

    def test_nonblank_output_and_client_dimensions(self):
        with tempfile.TemporaryDirectory(dir=stock.BUILD) as tmp:
            image=Path(tmp)/'sample.png'
            image.write_bytes(b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR'+struct.pack('>II',1922,1128))
            fields=dict(client_width=1280,client_height=720,window_width=1922,window_height=1128,
                        captures=7,elapsed_ms=1200,min_luma=20,max_luma=240,lit=400,samples=500)
            stock.check_capture(fields,image)
            for key,invalid in [('captures',3),('elapsed_ms',999),('elapsed_ms',float('nan')),
                                ('max_luma',25),('lit',0),('window_width',1280),('client_height',1080)]:
                with self.assertRaises(ValueError):
                    stock.check_capture(dict(fields,**{key:invalid}),image)
            image.write_bytes(b'')
            with self.assertRaises(ValueError):
                stock.check_capture(fields,image)

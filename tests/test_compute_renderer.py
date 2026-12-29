import unittest
from tools.phase1.check_renderer import select_devices, validate, SIZES, COUNT, expected_rows


class GPUPair(unittest.TestCase):
    def setUp(self):
        self.devices=[dict(index=i,luid=luid,device8_fl12_1_dxr='1') for i,luid in enumerate('abc')]
        self.cards=[dict(name='card',luid=luid,render_pci=bus) for luid,bus in zip('abc',['01','03','01'])]
        self.pair=select_devices(self.devices,self.cards,[0,1])
        self.rows=[dict(width=w,height=h,frame=i,cut=int(i==25),worker_rows=h//2+i,
                        worker_pixels=w*(h//2+i),
                        master_samples=4,worker_samples=4,max_abs_error=0,rgb_rmse=0,
                        master_ms=.1,worker_ms=.1,export_ms=.01,import_ms=.01)
                   for w,h in SIZES for i in range(1,COUNT+1)]
        self.messages=['master=a worker=b',*[f'transfer=COPY {w}x{h}' for w,h in SIZES],
                       '144 dual-GPU frames matched full-frame reference']

    def test_queue_identity_per_size(self):
        messages = [m.replace('COPY','DIRECT') for m in self.messages]
        self.assertEqual(validate(self.rows,messages,self.pair,direct_copy=True)['queue'],'DIRECT')
        with self.assertRaises(ValueError):
            validate(self.rows,messages,self.pair)
        messages[1]=self.messages[1]
        with self.assertRaises(ValueError):
            validate(self.rows,messages,self.pair,direct_copy=True)

    def test_device_aliases(self):
        wrong = [dict(self.devices[0],render_pci='03'),*self.devices[1:]]
        with self.assertRaisesRegex(ValueError,'inventories disagree'):
            select_devices(wrong,self.cards,[0,1])
        with self.assertRaises(ValueError):
            select_devices(self.devices,self.cards,[0,2])
        with self.assertRaises(ValueError):
            select_devices(self.devices,self.cards,[0,4])

    def test_sample_modes_check_weight_and_error(self):
        for n in (2,3,8):
            mode='sample'+str(n)
            rows=[dict(r,worker_rows=r['height'],worker_pixels=r['width']*r['height'],
                       master_samples=n//2,worker_samples=(n+1)//2,
                       max_abs_error=1/1024,rgb_rmse=1/2048) for r in self.rows]
            self.assertEqual(validate(rows,self.messages,self.pair,mode)['frames'],144)
            for key,bad in [('worker_samples',0),('master_samples',0),('worker_rows',360),
                            ('max_abs_error','nan'),('rgb_rmse',.001),('rgb_rmse',-.1)]:
                with self.assertRaises(ValueError):
                    validate([{**rows[0],key:bad},*rows[1:]],self.messages,self.pair,mode)

    def test_stripe_tails_and_asymmetry(self):
        for mode,expected in [('stripe64',192),('stripe128',233),('bottom12',43),('bottom87',314)]:
            self.assertEqual(expected_rows(mode,361),expected)
            rows=[dict(r,worker_rows=expected_rows(mode,r['height'])) for r in self.rows]
            for r in rows:
                r['worker_pixels']=r['width']*r['worker_rows']
            self.assertEqual(validate(rows,self.messages,self.pair,mode)['frames'],144)
            rows[-1]['worker_rows']-=1
            with self.assertRaises(ValueError):
                validate(rows,self.messages,self.pair,mode)

    def test_fixed_odd_height_and_owner_count(self):
        for mode,expected in [('bottom25',90),('bottom50',181),('bottom75',271)]:
            self.assertEqual(expected_rows(mode,361),expected)
            rows=[]
            for r in self.rows:
                count=expected_rows(mode,r['height'])
                rows.append(dict(r,worker_rows=count,worker_pixels=r['width']*count))
            summary=validate(rows,self.messages,self.pair,mode)
            self.assertEqual(summary['worker_pixels'],sum(r['worker_pixels'] for r in rows))
            rows[24]['worker_pixels']-=1
            with self.assertRaisesRegex(ValueError,'Worker pixel count'):
                validate(rows,self.messages,self.pair,mode)

    def test_reject_incomplete_or_wrong_adapter(self):
        self.assertEqual(validate(self.rows,self.messages,self.pair)['frames'],144)
        for rows,messages,pair in [(self.rows[:-1],self.messages,self.pair),
                                   (self.rows,self.messages[:-1],self.pair),
                                   (self.rows,self.messages,self.pair[::-1])]:
            with self.assertRaises(ValueError):
                validate(rows,messages,pair)
        for key,bad in [('cut',0),('width',1080),('frame',26),('worker_rows',0),('export_ms','nan')]:
            rows=self.rows.copy()
            rows[24]={**rows[24],key:bad}
            with self.assertRaises(ValueError):
                validate(rows,self.messages,self.pair)

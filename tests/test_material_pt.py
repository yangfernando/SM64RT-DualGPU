"""Numerical reference cases for the material transport approximations."""
from pathlib import Path
import math
import re
import unittest

from tools.host import live

ROOT=Path(__file__).resolve().parents[1]
SHADER=(ROOT/'src/renderer/shaders/material_pt.hlsli').read_text(encoding='utf-8')


class MaterialTransport(unittest.TestCase):
    def test_distance_and_tint(self):
        self.assertIn('return exp(-sigma*max(0.0f,distance))',SHADER)
        self.assertIn('hit.distance*length(ray.Direction)',SHADER)
        self.assertIn('b.f0 = 0.04f*hit.specular',SHADER)
        # A reference slab should recover its authored tint independently
        # of where an intermediate collision splits the segment.
        for color in (1.,.75,.25,.002):
            density=-math.log(color)/200
            self.assertAlmostEqual(math.exp(-density*61)*math.exp(-density*139),color)
        water=re.search(r'mptWaterSigma = float3\(([^)]+)\)',SHADER).group(1)
        tr=[math.exp(-1000*float(x.strip('f '))) for x in water.split(',')]
        self.assertTrue(0<tr[0]<tr[1]<tr[2]<1)

    def test_layer_probabilities_across_pages(self):
        self.assertIn('(coverage-color.a)/(1.0f-color.a)',SHADER)
        self.assertIn('page<4u',SHADER)
        for empty in (0,15,16,31,48,61):
            layers=[0.]*empty + [.25,.5,.75]
            bins=[0]*4
            for i in range(1024):
                u=(i+.5)/1024
                for j,alpha in enumerate(layers):
                    if u<alpha:
                        bins[j-empty]+=1
                        break
                    u=(u-alpha)/(1-alpha)
                else:
                    bins[-1]+=1
            self.assertEqual(bins,[256,384,288,96])

    def test_refractive_footprint(self):
        self.assertIn('float det=dx.x*dy.y-dy.x*dx.y',SHADER)
        self.assertIn('gain=min(6.0f,rcp(abs(det)))',SHADER)
        # Identity, focusing, diverging, reversed orientation, singular.
        for a,b,c,d,expected in [(1,0,0,1,1),(.5,0,0,.5,4),(2,0,0,2,.25),
                                 (0,1,1,0,1),(.1,0,0,.1,6),(1,1,1,1,0)]:
            det=a*d-b*c
            if abs(det)<1e-5:
                self.assertEqual(expected,0)
                continue
            self.assertAlmostEqual(min(6.,1./abs(det)),expected)
            ex,ey=.02,-.01
            x,y=(b*ey-d*ex)/det,(c*ex-a*ey)/det
            self.assertAlmostEqual(ex+a*x+b*y,0)
            self.assertAlmostEqual(ey+c*x+d*y,0)

    def test_debug_is_capture_only(self):
        from contextlib import redirect_stderr
        from io import StringIO
        for opts in ([],['--test','mdebug','--realtime','--material-pt','--bounces','4'],
                     ['--test','mdebug','--ticks','230','--capture','230']):
            error=StringIO()
            with redirect_stderr(error),self.assertRaises(SystemExit):
                live.main(['--medium-debug',*opts])
            self.assertIn('--medium-debug requires',error.getvalue())

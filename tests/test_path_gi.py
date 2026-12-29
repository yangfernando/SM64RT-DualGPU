"""Reference checks for the sampling weights in path_gi.hlsli."""
from pathlib import Path
import math
import unittest

SHADER = (Path(__file__).resolve().parents[1]/'src/renderer/shaders/path_gi.hlsli').read_text(encoding='utf-8')


class PathSampling(unittest.TestCase):
    def test_colored_lobe_selection(self):
        self.assertIn('carried = beta * ks / chance',SHADER)
        self.assertIn('carried *= (1.0f-ks)/(1.0f-chance)',SHADER)
        for ks in [(1.,0.,0.),(.001,.002,.003),(.16,.3,.08),(.98,.99,1.)]:
            p = min(.95,max(.05,max(ks)))
            for k,albedo in zip(ks,(.12,.73,1.)):
                weighted = p*(k/p)+(1-p)*(albedo*(1-k)/(1-p))
                self.assertAlmostEqual(weighted,k+albedo*(1-k))
                self.assertLessEqual(weighted,1.+1e-12)

    def test_glossy_pdf_and_cap_mis(self):
        # At normal incidence the full lobe integrates to one. For a
        # normalized cap, compare both conditional proposals to its integral.
        self.assertIn('lobe.w+2.0f',SHADER)
        self.assertIn('ptResponsePdf(lobe,nextDir,cosB)',SHADER)
        for exponent in (1,9,64,1024):
            for cap in (.001,.05,.8,1.):
                samples = 32768
                direct = continuation = 0.
                for i in range(samples):
                    z = 1-cap*(i+.5)/samples
                    value = .5*(exponent+2)*z**(exponent+1)
                    ratio = cap*(exponent+1)*z**exponent
                    direct += value/(1+ratio**2)
                    continuation += value*ratio**2/(1+ratio**2)
                expected = (1-(1-cap)**(exponent+2))/(2*cap)
                self.assertAlmostEqual((direct+continuation)/samples,expected,
                                       delta=expected*5e-5)
                if cap==1:
                    self.assertAlmostEqual(2*expected,1.)

    def test_interleaved_paths(self):
        self.assertIn('lanes && mgpuIsWorker == 0u ? 1u : 0u', SHADER)
        self.assertIn('float(sampleId)/float(giSamples)', SHADER)
        self.assertIn('result / float(localSamples)', SHADER)
        for n in range(2,33):
            budgets = [n//2, n-n//2]
            paths = [list(range(first,n,2)) for first in (1,0)]
            self.assertEqual(sorted(paths[0]+paths[1]),list(range(n)))
            self.assertEqual([len(ids) for ids in paths],budgets)
            means = [sum(i*i for i in ids)/len(ids) for ids in paths]
            self.assertAlmostEqual(sum(a*b for a,b in zip(budgets,means))/n,
                                   sum(i*i for i in range(n))/n)

    def test_white_furnace(self):
        # Constant incident radiance integrated by the actual two-lobe proposal.
        self.assertIn('0.875f * cosine + 0.0625f', SHADER)
        self.assertIn('throughput *= z / ptPdfPi(z)', SHADER)
        n = 32768
        total = 0
        for i in range(n):
            u = (i+.5)/n
            z = 8*u if u < .125 else math.sqrt((u-.125)/.875)
            total += z/(.875*z+.0625)
        self.assertAlmostEqual(total/n, 1, places=5)

    def test_cap_nee_and_continuation(self):
        # An unoccluded cap aligned with the normal integrates to E[cos].
        # Integrate both proposals independently over rings of equal solid angle.
        self.assertIn('r / (1.0f + r*r)', SHADER)
        self.assertIn('if (lobe.w <= 0.0f) return float2(cosine, ptPdfPi(cosine));',SHADER)
        self.assertIn('float2 eval = ptResponsePdf(lobe,wi,nl);', SHADER)
        self.assertIn('hasNext ? 2.0f * cap * eval.y : 0.0f', SHADER)
        for cap in (.00001, .01, .15, .95, 1):
            nee = bsdf = 0
            n = 4096
            for i in range(n):
                z = 1-cap*(i+.5)/n
                p = 2*(.875*z+.0625)
                ratio = p*cap
                nee += z/(1+ratio**2)
                bsdf += p*cap*z*ratio/(1+ratio**2)
            self.assertGreater(bsdf,0)
            self.assertAlmostEqual((nee+bsdf)/n,1-cap/2,places=10)

    def test_roulette_only_scales_future_radiance(self):
        self.assertIn('nextBeta /= survive;',SHADER)
        self.assertIn('result += carried * (lighting',SHADER)
        for albedo in (.01,.2,.7,.999):
            for depth in range(1,9):
                beta = probability = 1.
                expected = 0.
                for bounce in range(1,depth+1):
                    beta *= albedo
                    expected += probability*beta
                    if 2 <= bounce < depth:
                        prob = min(.95,max(.05,beta))
                        probability *= prob
                        beta /= prob
                self.assertAlmostEqual(expected,sum(albedo**i for i in range(1,depth+1)))

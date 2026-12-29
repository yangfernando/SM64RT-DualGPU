"""Compile RT64's patched scalar CDF walk and exercise the closed UNORM endpoint."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from src.renderer.shaders.patch_shaders import _lights
from tools.phase1.light_check import identity, shader, verify_results

LIGHTS = Path(__file__).resolve().parents[1]/'src/sm64rt-legacy-renderer/src/rt64lib/shaders/Lights.hlsli'


class GpuFixture(unittest.TestCase):
    def test_device_coverage(self):
        lines = [f'{device} draws=35584 mismatches=0' for device in ('a','b')]
        verify_results(lines,'a','b')
        for bad in (lines[:1], lines[::-1], [lines[0]]*2, lines+lines,
                    [lines[0],lines[1].replace('35584','35583')],
                    [lines[0],lines[1].replace('mismatches=0','mismatches=1')]):
            with self.assertRaises(ValueError):
                verify_results(bad,'a','b')
        with self.assertRaises(ValueError):
            verify_results([lines[0]]*2,'a','a')

    def test_stale_fixture(self):
        with tempfile.TemporaryDirectory() as tmp:
            tree = Path(tmp)/'rt64-one'
            exe = Path(tmp)/'fixture'
            exe.write_bytes(b'one')
            expected = identity(tree,'abc',exe)
            self.assertNotEqual(expected,identity(tree,'abd',exe))
            self.assertNotEqual(expected,identity(tree.with_name('rt64-two'),'abc',exe))
            exe.write_bytes(b'two')
            self.assertNotEqual(expected,identity(tree,'abc',exe))

    @unittest.skipUnless(LIGHTS.is_file(), 'Requires RT64')
    def test_shader_uses_both_injected_loops(self):
        fixture = shader(_lights(LIGHTS.read_text(encoding='utf-8')))
        self.assertIn('sLightIntensities[chosen] == 0.0f',fixture)
        self.assertIn('randomRange += sLightIntensities[i]',fixture)
        self.assertNotIn('randomRange -=',fixture)
        self.assertNotIn('ComputeLight(',fixture)


@unittest.skipUnless(LIGHTS.is_file() and shutil.which('cl'), 'Requires RT64 and MSVC')
class LightSelection(unittest.TestCase):
    def test_without_replacement(self):
        src = _lights(LIGHTS.read_text(encoding='utf-8'))
        start = src.index('uint chosen = 0;', src.index('float3 ComputeLightsRandom('))
        fragment = src[start:src.index('// Store and clear', start)]
        update = src[src.index('sLightIntensities[chosen] = 0.0f;', start):
                     src.index('// Compute and add the light.', start)]
        code = """
using uint = unsigned;
uint pick(const float *sLightIntensities, uint sLightCount, float r) {
    """ + fragment + """
    return chosen;
}

float removeLight(float *sLightIntensities, uint sLightCount, float randomRange,
                  uint chosen, uint s, uint lLightCount) {
    const float cLightIntensity = sLightIntensities[chosen];
    (void)cLightIntensity;
    (void)s;
    (void)lLightCount;
    (void)sLightCount;
    """ + update + """
    return randomRange;
}

int main() {
    float a[] = {1, 0, 0, 2, 0, 0};
    if (pick(a, 6, 0) != 0 || pick(a, 6, 1) != 3 ||
        pick(a, 6, 3) != 3 || pick(a, 6, 3.000001f) != 3) return 1;
    for (uint n = 1; n <= 16; ++n) {
        for (uint byte = 0; byte <= 255; ++byte) {
            float weights[16], total = 0;
            for (uint j = 0; j < n; ++j) {
                weights[j] = (j+1)*0.1f;
                total += weights[j];
            }
            for (uint j = 0; j < n; ++j) {
                uint idx = pick(weights, n, (byte/255.f)*total);
                if (idx >= n || weights[idx] <= 0) return 2;
                if (byte == 255 && idx != n-1-j) return 3;
                total = removeLight(weights,n,total,idx,j,n);
            }
        }
    }
    // At 1024, a float ULP is 2^-13. Both dim lights pass RT64's
    // EPSILON separately but disappear when added to the first light.
    for (uint byte = 0; byte <= 255; ++byte) {
        float w[] = {1024.f, 1.f/32768, 1.f/65536};
        float rest = removeLight(w,3,1024.f,0,0,3);
        if (rest != 3.f/65536) return 4;
        uint next = pick(w,3,(byte/255.f)*rest);
        if (next != (byte < 170 ? 1u : 2u)) return 5;
        rest = removeLight(w,3,rest,next,1,3);
        if (rest != w[3-next] || pick(w,3,(byte/255.f)*rest) != 3-next) return 6;
    }
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/'cdf.cpp').write_text(code, encoding='utf-8')
            subprocess.run(['cl','/nologo','/O2','/W4','/WX','cdf.cpp'],cwd=root,check=True)
            subprocess.run([root/'cdf.exe'],cwd=root,check=True)

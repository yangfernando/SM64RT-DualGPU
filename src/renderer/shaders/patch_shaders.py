"""Inject spatial DI/GI scheduling into a disposable RT64 source tree."""

from pathlib import Path


def _once(source, old, new):
    if source.count(old) != 1:
        raise ValueError(f"expected exactly one RT64 shader anchor {old!r}")
    return source.replace(old, new)


def _globals(source):
    # Also embedded by rt64_shader_hlsli.h inside a C++ raw string. Pass
    # dispatch height explicitly so this helper is legal in non-DXR stages.
    return _once(source, "\tuint frameCount;\n}", """\tuint frameCount;
\tuint mgpuWorkerRows;
\tuint mgpuStripeRows;
\tuint mgpuIsWorker;
\tuint mgpuRowOffset;
\tuint mgpuBounces;
\tuint mgpuGlossy;
\tuint mgpuAuditPrimary;
\tuint mgpuBatchHistory;
\tuint mgpuMaterialPT;
\tuint mgpuEmitterStart;
\tuint mgpuEmitterCount;
}

// Signed 24-bit integer in the material ray's spare R32F flow channel.
// The sign identifies the interface side, the magnitude packs a face
// normal facing the incident ray's origin. Never store float bit patterns.
float mgpuPackFace(float3 n,float side) {
    n *= side/max(dot(abs(n),float3(1,1,1)),1e-20f);
    if (n.z<0.0f)
        n.xy = (1.0f-abs(n.yx))*float2(n.x<0.0f ? -1.0f : 1.0f,n.y<0.0f ? -1.0f : 1.0f);
    uint2 q = uint2(round(saturate(0.5f*n.xy+0.5f)*4095.0f));
    return side*float(1u+q.x+(q.y<<12u));
}

uint mgpuGlobalRow(uint y, uint dispatchHeight) {
\t// Only the spatially partitioned pass has a reduced dispatch height.
\tif (dispatchHeight == (uint)resolution.y)
\t\treturn y;
\t// Only the streamed worker tail is shorter than half its region.
\tif (mgpuIsWorker != 0u && mgpuStripeRows == 0u && dispatchHeight * 2u < mgpuWorkerRows)
\t\treturn y + mgpuRowOffset + mgpuWorkerRows - dispatchHeight;
\tif (mgpuStripeRows == 0u)
\t\treturn y + mgpuRowOffset;
\treturn y + (y / mgpuStripeRows + (mgpuIsWorker != 0u ? 0u : 1u)) * mgpuStripeRows;
}""")


def _view(source):
    source = _once(source, 'std::vector<RenderInstance> rtInstances;',
                   'std::vector<RenderInstance> rtInstances;\n\t\tstd::vector<RT64_MATERIAL> mgpuEmitters;\n\t\tunsigned mgpuMediumFlags=0;')
    return _once(source, "\t\t\tunsigned int frameCount;", """\t\t\tunsigned int frameCount;
\t\t\tunsigned int mgpuWorkerRows;
\t\t\tunsigned int mgpuStripeRows;
\t\t\tunsigned int mgpuIsWorker;
\t\t\tunsigned int mgpuRowOffset;
\t\t\tunsigned int mgpuBounces;
\t\t\tunsigned int mgpuGlossy;
\t\t\tunsigned int mgpuAuditPrimary;
\t\t\tunsigned int mgpuBatchHistory;
\t\t\tunsigned int mgpuMaterialPT;
\t\t\tunsigned int mgpuEmitterStart;
\t\t\tunsigned int mgpuEmitterCount;""")


def _primary(source):
    # Keep the first visible surface as the stable motion/depth proxy. A
    # separate camera path integrates cutout coverage per sample. Unit
    # diffuse passes the resulting radiance through the old compositor once.
    source = _once(source, 'int resInstanceId = -1;', '''int resInstanceId = -1;
    float materialGuide = 0.0f;''')
    source = _once(source, '\tgNormal[launchIndex] = float4(resNormal, 0.0f);',
                   '\tgNormal[launchIndex] = float4(resNormal, materialGuide);')
    source = _once(source, 'float alphaContrib = (resColor.a * hitColor.a);', '''
        if (mgpuMaterialPT != 0u) {
            uint slot = gHitInstanceId[hitBufferIndex];
            if (hitColor.a <= 0.0f && instanceMaterials[slot].refractionFactor <= 0.0f) continue;
            float4 distFlow = gHitDistAndFlow[hitBufferIndex];
            resPosition = rayOrigin + rayDirection * WithoutDistanceBias(distFlow.x,slot);
            resNormal = gHitNormal[hitBufferIndex].xyz;
            resInstanceId = int(slot);
            resFlow = (WorldToScreenPos(viewProj,resPosition) -
                       WorldToScreenPos(prevViewProj,resPosition-distFlow.yzw)) * resolution.xy;
            float4 clipPos = mul(viewProj,float4(resPosition,1.0f));
            resDepth = clipPos.z / clipPos.w;
            resColor = float4(1,1,1,0);
            resLockMask = instanceMaterials[slot].lockMask;
            // Eleven integer bits are exact in the normal buffer's FP16 W.
            // Keep a guide independent of the TLAS ordering and path noise.
            MaterialProperties mat = instanceMaterials[slot];
            uint kind = mat.refractionFactor>0.0f ? 3u :
                        (mat.reflectionFactor>0.0f || hitColor.a<1.0f) ? 2u :
                        any(mat.specularColor*gHitSpecular[hitBufferIndex].rgb>0.0f) ? 1u : 0u;
            uint3 rgb = uint3(round(saturate(hitColor.rgb)*7.0f));
            materialGuide = float((kind<<9u)|(rgb.r<<6u)|(rgb.g<<3u)|rgb.b);
            break;
        }
        float alphaContrib = (resColor.a * hitColor.a);''')
    # A cropped worker still projects through the full camera and writes
    # global G-buffer coordinates. Any-hit scratch stays dispatch-local.
    source = _once(source, "uint2 launchIndex = DispatchRaysIndex().xy;", """uint2 localIndex = DispatchRaysIndex().xy;
    uint2 launchIndex = uint2(localIndex.x, mgpuGlobalRow(localIndex.y, DispatchRaysDimensions().y));""")
    source = _once(source, "uint2 launchDims = DispatchRaysDimensions().xy;",
                   "uint2 launchDims = (uint2)resolution.xy;")
    # Only the no-history GI worker is dispatched with a cropped Primary.
    source = _once(source, "// Estimate reactivity from the maximum color channel of the transparent result.",
                   """if (mgpuIsWorker != 0u && DispatchRaysDimensions().y != launchDims.y) {
        gShadingPosition[launchIndex] = float4(resPosition, 0.0f);
        gShadingNormal[launchIndex] = float4(resNormal, 0.0f);
        gInstanceId[launchIndex] = resInstanceId;
        if (mgpuAuditPrimary != 0u) gDepth[launchIndex] = resDepth;
        return;
    }

    // Estimate reactivity from the maximum color channel of the transparent result.""")
    source = _once(source, "hit < payload.nhits;", "hit < min(payload.nhits, uint(MAX_HIT_QUERIES));")
    return _once(source, "getHitBufferIndex(hit, launchIndex, launchDims)",
                 "getHitBufferIndex(hit, localIndex, DispatchRaysDimensions().xy)")


def _direct(source):
    source = _once(source, '#include "Lights.hlsli"', '''#define MGPU_DI_RAYGEN
#include "Lights.hlsli"
#undef MGPU_DI_RAYGEN''')
    source = _once(source, "\tuint2 launchIndex = DispatchRaysIndex().xy;", """\tuint2 localIndex = DispatchRaysIndex().xy;
\tuint2 launchIndex = uint2(localIndex.x, mgpuGlobalRow(localIndex.y, DispatchRaysDimensions().y));
\tuint2 outputIndex = mgpuIsWorker != 0u ? localIndex : launchIndex;""")
    source = _once(source, "uint2 launchDims = DispatchRaysDimensions().xy;",
                   "uint2 launchDims = (uint2)resolution.xy;")
    if source.count("gDirectLightAccum[launchIndex]") != 2:
        raise ValueError("unexpected number of background / surface DI stores")
    source = source.replace("gDirectLightAccum[launchIndex]", "gDirectLightAccum[outputIndex]")
    # In this mode DI is never split. Clear its full-frame contribution.
    return _once(source, "int instanceId = gInstanceId[launchIndex];", """if (mgpuMaterialPT != 0u) {
        gDirectLightAccum[launchIndex] = 0.0f;
        return;
    }
    int instanceId = gInstanceId[launchIndex];""")


def _indirect(source):
    # Surface any-hit stores scratch using local dispatch dimensions. Only
    # G-buffer reads, lighting RNG and the final destination use global rows.
    source = _once(source, "\tuint2 launchIndex = DispatchRaysIndex().xy;", """\tuint2 localIndex = DispatchRaysIndex().xy;
\tuint2 launchIndex = uint2(localIndex.x, mgpuGlobalRow(localIndex.y, DispatchRaysDimensions().y));
\tuint2 outputIndex = mgpuIsWorker != 0u ? localIndex : launchIndex;""")
    source = _once(source, "getHitBufferIndex(hit, launchIndex, launchDims)",
                   "getHitBufferIndex(hit, localIndex, launchDims)")
    if source.count("gIndirectLightAccum[launchIndex]") != 2:
        raise ValueError("unexpected number of GI stores")
    source = source.replace("gIndirectLightAccum[launchIndex]", "gIndirectLightAccum[outputIndex]")
    # A split dispatch never has full height. Only the master's full-height
    # replay reads history. The primary normal survives secondary reflections.
    source = _once(source, "if (giReproject) {",
                   "if (giReproject && mgpuWorkerRows == 0u && mgpuBatchHistory == 0u) {")
    path = Path(__file__).with_name("path_gi.hlsli").read_text(encoding="utf-8")
    path += '\n#include "Fog.hlsli"\n' + Path(__file__).with_name("material_pt.hlsli").read_text(encoding="utf-8")
    entry = '[shader("raygeneration")]'
    # Keep upstream per-sample history for the default single-device run.
    # An explicit lockstep reference can use the same FP16 batch as a split.
    anchor = "int instanceId = gInstanceId[launchIndex];"
    if source.count(entry) != 1 or source.count(anchor) != 1:
        raise ValueError("unexpected legacy GI entry")
    prefix, dispatch = source.split(entry)
    setup, body = dispatch.split(anchor)
    source = (prefix + path + "\nvoid mgpuLegacyGI(uint2 launchIndex, uint2 localIndex, uint2 outputIndex) {\n"
              + anchor + body + "\n" + entry + setup)
    # Share the temporal blend on both GPUs' paths. A single device
    # computes the batch here; the dual master replays after the merge.
    source += """
    // For full-frame sample parallelism the ordinary dispatch is also
    // full height. Only the depth-2 marker denotes the history pass.
    if (DispatchRaysIndex().z != 0u) return;
    bool sampleSplit = mgpuWorkerRows == (uint)resolution.y && mgpuBounces != 0u;
    bool replay = mgpuWorkerRows != 0u && giReproject && (sampleSplit ?
        DispatchRaysDimensions().z == 2u : DispatchRaysDimensions().y == (uint)resolution.y);
    bool pathHistory = false;
    if (mgpuBounces == 0u && !replay) {
        mgpuLegacyGI(launchIndex, localIndex, outputIndex);
        pathHistory = mgpuBatchHistory != 0u && giReproject;
        if (!pathHistory) return;
    } else if (!replay) {
        float4 batch = float4(ambientBaseColor.rgb + ambientNoGIColor.rgb, 0.0f);
        if (gInstanceId[launchIndex] >= 0 && giSamples > 0) {
            float3 radiance;
            if (mgpuMaterialPT != 0u)
                radiance = mptIntegrate(launchIndex,localIndex);
            else
                radiance = ptIntegrate(launchIndex, localIndex, gShadingPosition[launchIndex].xyz,
                                       gShadingNormal[launchIndex].xyz);
            batch = float4(radiance,float(giSamples));
        }
        gIndirectLightAccum[outputIndex] = batch;
        pathHistory = mgpuWorkerRows == 0u && giReproject;
        if (!pathHistory) return;
    }
    if (replay || pathHistory) {
        if ((mgpuMaterialPT&8u)!=0u) return; // Debug records only this batch's events.
        float4 current = gIndirectLightAccum[launchIndex];
        if (current.a <= 0.0f) return;
        float2 prior = float2(launchIndex) + 0.5f + gFlow[launchIndex].xy;
        if (!all(prior >= 0.0f) || !all(prior < resolution.xy)) return;
        int2 p = int2(prior);
        float4 history = gPrevIndirectLightAccum[p];
        if (history.a <= 0.0f || !all(isfinite(history))) return;
        float dz = abs(gDepth[launchIndex] - gPrevDepth[p]) / 0.01f;
        float nd = saturate(dot(gNormal[launchIndex].xyz, gPrevNormal[p].xyz));
        float confidence = exp(-dz) * pow(nd, 128.0f);
        if (mgpuMaterialPT!=0u) {
            uint now = uint(gNormal[launchIndex].w), old = uint(gPrevNormal[p].w);
            uint kind = now>>9u;
            if (kind!=(old>>9u)) return;
            uint3 shift = uint3(6,3,0);
            float3 delta = float3((now.xxx>>shift)&7u)-float3((old.xxx>>shift)&7u);
            // Allow one quantization step per channel for subpixel motion.
            delta = max(0.0f,abs(delta)-1.0f);
            confidence *= exp2(-dot(delta,delta));
            if (kind!=0u) {
                // Surface velocity does not describe reflected/refracted content.
                float motion = length(gFlow[launchIndex].xy);
                confidence *= exp2(-motion*(kind==1u ? 0.0625f : 0.25f));
            }
        }
        // The entire current batch gets its sample weight, even at the 64-sample cap.
        float retained = min(64.0f - current.a, history.a * confidence);
        float total = current.a + retained;
        if (retained > 0.0f)
            gIndirectLightAccum[launchIndex] = float4(lerp(history.rgb, current.rgb, current.a / total), total);
        return;
    }
}
"""
    return source


def _filter(source):
    # The existing ping-pong buffers are RGBA16F. On the material path the
    # alpha channel carries temporal sample support, zero for background.
    source = _once(source, 'Texture2D<float3> gInput', 'Texture2D<float4> gInput')
    source = _once(source, 'RWTexture2D<float3> gOutput', 'RWTexture2D<float4> gOutput')
    source = _once(source, 'float2 TexelSize;', 'float2 TexelSize;\n    uint materialPT;')
    source = _once(source, '    float4 weights;', '''
    if (any(DTid>=TextureSize)) return;
    if (materialPT!=0u) {
        float4 center = gInput[DTid];
        if (center.a<=0.0f) {
            gOutput[DTid] = center;
            return;
        }
        // Full radiance already includes albedo. Reject edges in RGB
        // (including isoluminant ones) and relax smoothing as history grows.
        float support = min(center.a,64.0f);
        float3 sum = center.rgb;
        float norm = 1.0f;
        [unroll] for (int y=-1;y<=1;++y) {
            [unroll] for (int x=-1;x<=1;++x) {
                int2 p = int2(DTid)+int2(x,y);
                if ((x==0 && y==0) || any(p<0) || any(p>=int2(TextureSize))) continue;
                float4 tap = gInput[p];
                if (tap.a<=0.0f) continue;
                float3 delta = (tap.rgb-center.rgb)/(0.04f+tap.rgb+center.rgb);
                float spatial = (x==0 || y==0) ? 0.625f : 0.390625f;
                float w = spatial*exp2(-(2.0f+0.25f*support)*dot(delta,delta));
                w *= min(1.0f,tap.a/support)/(1.0f+0.125f*support);
                sum += w*tap.rgb;
                norm += w;
            }
        }
        gOutput[DTid] = float4(sum/norm,center.a);
        return;
    }
    float4 weights;''')
    for i in range(3):
        sample = f'gInput.SampleLevel(gSampler, (DTid + offsets[{i}]) * TexelSize, 0)'
        source = _once(source, sample, sample + '.rgb')
    source = _once(source, 'gInput[DTid + 1];', 'gInput[DTid + 1].rgb;')
    return _once(source, 'float3(dot(samplesR, weights), dot(samplesG, weights), dot(samplesB, weights))',
                 'float4(dot(samplesR, weights), dot(samplesG, weights), dot(samplesB, weights), 0.0f)')


def _hit_rng(source):
    # Bit 31 is set only by material radiance rays. Preserve the original
    # 52-byte payload and motion vectors on the actual Primary dispatch.
    source = _once(source, 'min(payload.nhits, MAX_HIT_QUERIES)',
                   'min(payload.nhits & 0x7fffffffu, uint(MAX_HIT_QUERIES))')
    source = _once(source, 'gHitDistAndFlow[hi] = float4(tval, vertexFlow);',
                   'gHitDistAndFlow[hi] = (payload.nhits & 0x80000000u) != 0u ? '
                   'float4(tval, float(triangleIndex & 65535u), float(triangleIndex >> 16u), mgpuPackFace(triangleNormal,normalSign)) : '
                   'float4(tval, vertexFlow);')
    # Both surface and shadow any-hit shaders seed stochastic opacity.
    seed = "DispatchRaysIndex().y * DispatchRaysDimensions().x"
    if source.count(seed) != 2:
        raise ValueError("missing surface or shadow hit seed")
    return source.replace(seed, "mgpuGlobalRow(DispatchRaysIndex().y, DispatchRaysDimensions().y)"
                          " * DispatchRaysDimensions().x")


def _lights(source):
    # Blue noise is UNORM8, so r can equal the (closed) upper endpoint.
    # If the CDF walk reached a cleared tail, use the last nonempty interval. Each
    # iteration removes just one of sLightCount positive entries.
    source = _once(source, "\t\t\t// Store and clear the light intensity from the array.",
                   """\t\t\twhile (chosen > 0u && sLightIntensities[chosen] == 0.0f) {
\t\t\t\tchosen--;
\t\t\t}

\t\t\t// Store and clear the light intensity from the array.""")
    # Subtracting a dominant light from the rounded total can leave zero
    # or a negative range while dim lights remain. Sum the remaining CDF
    # in index order when another draw is needed (at most MAX_LIGHTS).
    source = _once(source, "\t\t\trandomRange -= cLightIntensity;",
                   """\t\t\tif (s + 1u < lLightCount) {
\t\t\t\trandomRange = 0.0f;
\t\t\t\tfor (uint i = 0; i < sLightCount; ++i)
\t\t\t\t\trandomRange += sLightIntensities[i];
\t\t\t}""")
    # Preserve the product of means in ComputeLight. Both devices compute
    # all BRDF samples. Only shadow visibility is averaged over a subset.
    source = _once(source, "\tuint samples = maxSamples;", """\tuint samples = maxSamples;
#ifdef MGPU_DI_RAYGEN
\tconst bool splitShadow = (mgpuWorkerRows == (uint)resolution.y) && (mgpuStripeRows == 0u)
\t\t&& (diSamples >= 2u) && (diReproject == 0u);
\tconst uint masterSamples = maxSamples / 2u;
\tconst uint localSamples = (mgpuIsWorker != 0u) ? (maxSamples - masterSamples) : masterSamples;
#endif""")
    source = _once(source, "\t\tif (checkShadows) {", """#ifdef MGPU_DI_RAYGEN
\t\tconst bool takeShadow = !splitShadow || ((samples & 1u) == mgpuIsWorker);
\t\tif (checkShadows && takeShadow) {
#else
\t\tif (checkShadows) {
#endif""")
    return _once(source, "\t\tlShadowFactor += sampleShadowFactor / maxSamples;", """#ifdef MGPU_DI_RAYGEN
\t\tif (takeShadow) {
\t\t\tlShadowFactor += sampleShadowFactor / (splitShadow ? localSamples : maxSamples);
\t\t}
#else
\t\tlShadowFactor += sampleShadowFactor / maxSamples;
#endif""")


def apply(src: Path) -> None:
    """Patch one fresh copy. Check every anchor before writing any file."""
    root = (src / "rt64lib").resolve(strict=True)
    upstream = Path(__file__).resolve().parents[2] / "sm64rt-legacy-renderer" / "src" / "rt64lib"
    if root == upstream.resolve():
        raise ValueError("use a disposable renderer copy")
    files = {
        "private/rt64_view.h": _view,
        "shaders/GlobalParams.hlsli": _globals,
        "shaders/PrimaryRayGen.hlsl": _primary,
        "shaders/DirectRayGen.hlsl": _direct,
        "shaders/IndirectRayGen.hlsl": _indirect,
        "shaders/GaussianFilterRGB3x3CS.hlsl": _filter,
        "private/rt64_shader.cpp": _hit_rng,
        "shaders/Lights.hlsli": _lights,
    }
    edits = {}
    for name, patch in files.items():
        path = root / name
        if path.resolve(strict=True) != path or path.stat().st_nlink != 1:
            raise ValueError(f"expected an independent file at {path}")
        edits[path] = patch(path.read_text(encoding="utf-8"))
    for path, text in edits.items():
        path.write_text(text, encoding="utf-8", newline="\n")

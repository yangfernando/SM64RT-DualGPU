// Indirect transport for the RT64 diffuse-light buffer. Camera albedo and
// primary direct lighting are applied by the original composition pass.
uint ptHash(uint x) {
    x ^= x >> 16;
    x *= 0x7feb352du;
    x ^= x >> 15;
    x *= 0x846ca68bu;
    return x ^ (x >> 16);
}

float ptRand(inout uint state) {
    state = state * 747796405u + 2891336453u;
    uint word = ((state >> ((state >> 28u) + 4u)) ^ state) * 277803737u;
    return (float(((word >> 22u) ^ word) >> 9u) + 0.5f) * (1.0f / 8388608.0f);
}

float3 ptDirection(float3 axis, float z, float azimuth) {
    float3 t = normalize(getPerpendicularVector(axis));
    float s, c;
    sincos(M_TWO_PI * azimuth, s, c);
    return axis * z + sqrt(saturate(1.0f - z*z)) * (c*t + s*cross(axis, t));
}

// One-sample balance MIS: cosine BSDF and a uniform outward hemisphere.
// Both proposals can hit geometry as well as environment, so divide the
// whole continuation by the mixture density, not only its miss term.
float ptPdfPi(float cosine) {
    return 0.875f * cosine + 0.0625f;
}

float3 ptScatter(float3 n, float u, float v, inout float3 throughput) {
    float z = u < 0.125f ? u * 8.0f : sqrt(saturate((u - 0.125f) / 0.875f));
    throughput *= z / ptPdfPi(z);
    return ptDirection(n, z, v);
}

// xyz is the ideal reflection direction, w the Phong exponent. Zero w
// selects the original diffuse law. Conditional on the chosen lobe, the
// two proposals used for direct lighting must agree with the continuation.
float2 ptResponsePdf(float4 lobe, float3 dir, float cosine) {
    if (lobe.w <= 0.0f) return float2(cosine, ptPdfPi(cosine));
    float k = 0.5f * pow(saturate(dot(lobe.xyz,dir)),lobe.w);
    // Both values include a factor of pi, matching RT64's light units.
    return k * float2((lobe.w+2.0f)*cosine,lobe.w+1.0f);
}

float ptVisible(float3 p, float3 wi, float nearT, float farT) {
    if (farT <= nearT) return 1.0f;
    return TraceShadow(p, wi, nearT, farT);
}

// RT64 lights are analytic, not TLAS geometry. Condition both estimators
// on the same randomly selected light. Preserve RT64's radial falloff and
// integrated intensity by normalizing the emitter over its angular extent.
float3 ptDirect(float3 p, float3 n, uint material, float4 lobe, float3 nextDir, bool hasNext, inout uint rng) {
    uint count, stride;
    SceneLights.GetDimensions(count, stride);
    uint mask = instanceMaterials[material].lightGroupMaskBits;
    uint selected = 0;
    float sum = 0.0f, chosen = 0.0f;
    [loop] for (uint i = 0; i < count; ++i) {
        if ((mask & SceneLights[i].groupBits) == 0u) continue;
        float3 delta = SceneLights[i].position - p;
        float d = length(delta);
        float radius = SceneLights[i].attenuationRadius;
        if (d >= radius || d < EPSILON) continue;
        float w = dot(max(SceneLights[i].diffuseColor, 0.0f), float3(0.2126f,0.7152f,0.0722f))
            * pow(1.0f - d/radius, SceneLights[i].attenuationExponent)
            * (0.05f + saturate(dot(n, delta)/d));
        if (w <= 0.0f) continue;
        sum += w;
        if (ptRand(rng) * sum < w) {
            selected = i;
            chosen = w;
        }
    }
    if (chosen <= 0.0f) return 0.0f;
    LightInfo light = SceneLights[selected];
    float3 toLight = light.position - p;
    float d = length(toLight);
    float3 axis = toLight / d;
    float nearT = max(RAY_MIN_DISTANCE, RAY_MIN_DISTANCE + instanceMaterials[material].shadowRayBias);
    float farT = d - light.shadowOffset;
    float3 energy = light.diffuseColor * (sum/chosen)
        * pow(saturate(1.0f - d/light.attenuationRadius), light.attenuationExponent);
    float sinA = saturate(light.pointRadius / d);
    float cap = 1.0f - sqrt(saturate(1.0f - sinA*sinA));
    if (cap < 1e-6f) {
        // Delta lights cannot be sampled by a continuous BSDF.
        float nl = saturate(dot(n, axis));
        if (nl <= 0.0f) return 0.0f;
        return energy * ptResponsePdf(lobe,axis,nl).x * ptVisible(p, axis, nearT, farT);
    }
    float u = ptRand(rng);
    float v = ptRand(rng);
    float3 wi = ptDirection(axis, 1.0f - cap*u, v);
    float nl = saturate(dot(n, wi));
    float estimate = 0.0f;
    if (nl > 0.0f) {
        // Power heuristic, p_continuation / p_light. No competing
        // direction at terminal or roulette-terminated vertices.
        float2 eval = ptResponsePdf(lobe,wi,nl);
        float ratio = hasNext ? 2.0f * cap * eval.y : 0.0f;
        estimate = eval.x * ptVisible(p, wi, nearT, farT) / (1.0f + ratio*ratio);
    }
    if (hasNext && dot(nextDir, axis) >= 1.0f - cap) {
        float cosB = saturate(dot(nextDir, n));
        float2 eval = ptResponsePdf(lobe,nextDir,cosB);
        float r = 2.0f * cap * eval.y;
        // Power weight r^2/(1+r^2) times the inverse density ratio.
        estimate += eval.x * ptVisible(p, nextDir, nearT, farT) * r / (1.0f + r*r);
    }
    return energy * estimate;
}

float3 ptIntegrate(uint2 pixel, uint2 localIndex, float3 origin, float3 normal) {
    if (dot(normal, normal) < EPSILON) return ambientBaseColor.rgb;
    float3 result = 0.0f;
    uint seed = ptHash(pixel.x + pixel.y * (uint)resolution.x) ^ ptHash(frameCount + 17u);
    float2 rotation = getBlueNoise(pixel, frameCount).rg;
    // Both GPUs keep the global sample budget for Hammersley and RNG.
    // The worker owns zero-based even IDs, including the odd-budget extra.
    bool lanes = mgpuWorkerRows == (uint)resolution.y;
    uint first = lanes && mgpuIsWorker == 0u ? 1u : 0u;
    uint stepSize = lanes ? 2u : 1u;
    uint localSamples = (giSamples + stepSize - 1u - first) / stepSize;
    [loop] for (uint sampleId = first; sampleId < giSamples; sampleId += stepSize) {
        uint rng = ptHash(seed ^ (sampleId * 0x9e3779b9u));
        float3 beta = 1.0f;
        float3 p = origin;
        float2 uv = frac(rotation + float2(float(sampleId)/float(giSamples),
                                           float(reversebits(sampleId)) * 2.3283064365386963e-10f));
        float3 wi = ptScatter(normalize(normal), uv.x, uv.y, beta);
        [loop] for (uint bounce = 1; bounce <= mgpuBounces; ++bounce) {
            RayDesc ray;
            ray.Origin = p;
            ray.Direction = wi;
            ray.TMin = RAY_MIN_DISTANCE;
            ray.TMax = RAY_MAX_DISTANCE;
            HitInfo payload = (HitInfo)0;
            TraceRay(SceneBVH, RAY_FLAG_FORCE_NON_OPAQUE | RAY_FLAG_CULL_BACK_FACING_TRIANGLES |
                     RAY_FLAG_SKIP_CLOSEST_HIT_SHADER, 0xff, 0, 0, 0, ray, payload);

            // Stochastic alpha coverage chooses exactly one surface per path.
            uint index = 0;
            bool found = false;
            [loop] for (uint h = 0; h < payload.nhits; ++h) {
                index = getHitBufferIndex(h, localIndex, DispatchRaysDimensions().xy);
                float alpha = saturate(gHitColor[index].a);
                if (alpha >= 1.0f || ptRand(rng) < alpha) {
                    found = true;
                    break;
                }
            }
            if (!found) {
                float4 sky = SampleSkyPlane(wi);
                result += beta * lerp(SampleBackgroundAsEnvMap(wi), sky.rgb, sky.a) * giSkyStrength;
                break;
            }
            uint id = gHitInstanceId[index];
            p += wi * WithoutDistanceBias(gHitDistAndFlow[index].x, id);
            float3 n = gHitNormal[index].xyz;
            if (dot(n,n) < EPSILON) break;
            n = normalize(n);
            if (dot(n,wi) > 0.0f) n = -n;
            float3 albedo = saturate(gHitColor[index].rgb);
            float3 carried = beta * albedo;
            float3 emission = carried * instanceMaterials[id].selfLight;
            float4 lobe = 0.0f;
            if (mgpuGlossy != 0u) {
                float3 ks = saturate(gHitSpecular[index].rgb * instanceMaterials[id].specularColor);
                float peak = max(ks.r,max(ks.g,ks.b));
                if (peak > 0.0f) {
                    // Bound selection probability for tinted specular. A red
                    // specular channel at 1 still leaves green/blue diffuse.
                    float chance = clamp(peak,0.05f,0.95f);
                    if (ptRand(rng) < chance) {
                        carried = beta * ks / chance;
                        lobe = float4(normalize(reflect(wi,n)),
                                      clamp(instanceMaterials[id].specularExponent,1.0f,1024.0f));
                    } else {
                        carried *= (1.0f-ks)/(1.0f-chance);
                    }
                }
            }
            float3 nextBeta = carried;
            bool more = bounce < mgpuBounces && any(carried > 0.0f);
            if (more && bounce >= 2u) {
                float survive = clamp(max(carried.r, max(carried.g, carried.b)), 0.05f, 0.95f);
                more = ptRand(rng) < survive;
                nextBeta /= survive;
            }
            float3 nextDir = 0.0f;
            if (more) {
                float u = ptRand(rng);
                float v = ptRand(rng);
                if (lobe.w > 0.0f) {
                    float z = pow(u,1.0f/(lobe.w+1.0f));
                    nextDir = ptDirection(lobe.xyz,z,v);
                    // Do not resample below-surface directions. Their zero
                    // contribution is part of the untruncated proposal.
                    nextBeta *= saturate(dot(nextDir,n)) * (lobe.w+2.0f)/(lobe.w+1.0f);
                } else {
                    nextDir = ptScatter(n, u, v, nextBeta);
                }
            }
            float3 lighting = ptDirect(p, n, id, lobe, nextDir, more, rng);
            if (mgpuGlossy != 0u)
                result += (carried * lighting + emission) * giDiffuseStrength;
            else
                result += carried * (lighting + instanceMaterials[id].selfLight) * giDiffuseStrength;
            if (!more || !any(nextBeta > 0.0f)) break;
            wi = nextDir;
            beta = nextBeta;
        }
    }
    return ambientBaseColor.rgb + result / float(localSamples);
}

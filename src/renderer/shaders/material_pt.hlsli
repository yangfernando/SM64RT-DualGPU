// Camera-to-emitter transport for --material-pt. Every direction points
// away from the surface except the incoming ray stored by the caller.
// Continuous values are f * |cos(theta)| and densities per steradian.
// Mirror and dielectric events carry discrete probability mass separately.
struct MptHit {
    float3 p, n, ng, albedo, specular;
    float distance, opacity;
    uint slot, primitiveId, layers;
    bool entering, water;
};

bool mptWater(MaterialProperties m) {
    return abs(m.refractionFactor-0.95f)<0.001f && abs(m.solidAlphaMultiplier-0.75f)<0.001f &&
        (abs(m.uvDetailScale-0.2f)<0.001f || abs(m.uvDetailScale-0.4f)<0.001f);
}

// RGB optical density per world unit. Water uses the same extinction on
// either side of a cut or when the camera starts below the open boundary.
static const float3 mptWaterSigma = float3(0.00165f,0.00052f,0.00028f);
static const float mptWaterIOR = 1.333f;
float3 mptSigma(MptHit hit) {
    if (hit.water) return mptWaterSigma;
    float3 tint = lerp(float3(1,1,1),hit.albedo,hit.opacity);
    return -log(max(tint,0.002f))/200.0f;
}

float3 mptBeer(float3 sigma,float distance) {
    return exp(-sigma*max(0.0f,distance));
}

// Constant source approximation for ambient light scattered into the view
// in water. Unlike a surface tint this tends to zero at zero path length.
float3 mptWaterSource(float3 transmittance) {
    float3 ambient=max(ambientBaseColor.rgb+ambientNoGIColor.rgb,0.0f);
    return (1.0f-transmittance)*float3(0.035f,0.21f,0.28f)*(0.35f+ambient);
}

float3 mptFace(float encoded) {
    uint bits = uint(abs(encoded))-1u;
    float2 xy = float2(bits&4095u,bits>>12u)*(2.0f/4095.0f)-1.0f;
    float3 n = float3(xy,1.0f-abs(xy.x)-abs(xy.y));
    if (n.z<0.0f)
        n.xy = (1.0f-abs(n.yx))*float2(n.x<0.0f ? -1.0f : 1.0f,n.y<0.0f ? -1.0f : 1.0f);
    return normalize(n);
}

bool mptTrace(uint2 localIndex, RayDesc ray, RayDiff diffs, bool camera,
              float coverage, out MptHit surface) {
    surface = (MptHit)0;
    HitInfo payload;
    payload.rayDiff = diffs;
    uint flags = RAY_FLAG_FORCE_NON_OPAQUE | RAY_FLAG_SKIP_CLOSEST_HIT_SHADER;
    // Keep the original camera culling. Transmission must see exit faces.
    if (camera) flags |= RAY_FLAG_CULL_BACK_FACING_TRIANGLES;
    // Continue through a full 16-hit scratch page without spending a bounce.
    // Residual coverage gives layer i probability alpha_i * product(1-alpha_j).
    [loop] for (uint page=0u;page<4u;++page) {
        payload.nhits = 0x80000000u;
        TraceRay(SceneBVH,flags,0xff,0,0,0,ray,payload);
        uint count = min(payload.nhits & 0x7fffffffu,uint(MAX_HIT_QUERIES));
        [loop] for (uint h=0;h<count;++h) {
            uint at = getHitBufferIndex(h,localIndex,DispatchRaysDimensions().xy);
            uint slot = gHitInstanceId[at];
            float4 color = saturate(gHitColor[at]);
            // Alpha is coverage on cutouts. On glass it controls tint, not
            // the chance of ignoring the entire refractive boundary.
            if (instanceMaterials[slot].refractionFactor <= 0.0f && color.a < 1.0f) {
                if (color.a>0.0f) ++surface.layers;
                if (coverage >= color.a) {
                    coverage = min(0.99999994f,(coverage-color.a)/(1.0f-color.a));
                    continue;
                }
            }
            float4 data = gHitDistAndFlow[at];
            surface.distance = WithoutDistanceBias(data.x,slot);
            surface.p = ray.Origin + ray.Direction * surface.distance;
            surface.slot = slot;
            surface.primitiveId = uint(data.y) | (uint(data.z)<<16u);
            surface.entering = data.w > 0.0f;
            surface.water = mptWater(instanceMaterials[slot]);
            if (surface.water) surface.entering = ray.Direction.y<0.0f;
            surface.ng = mptFace(data.w);
            // At grazing angles octahedral rounding can cross the horizon.
            float3 incident = normalize(ray.Direction);
            surface.ng = normalize(surface.ng-incident*max(0.0f,dot(surface.ng,incident)+1e-6f));
            surface.albedo = color.rgb;
            surface.opacity = color.a;
            surface.specular = saturate(gHitSpecular[at].rgb * instanceMaterials[slot].specularColor);
            float3 n = gHitNormal[at].xyz;
            surface.n = (dot(n,n)>EPSILON && dot(n,incident)<0.0f && dot(n,surface.ng)>0.0f)
                ? normalize(n) : surface.ng;
            return true;
        }
        if (count<uint(MAX_HIT_QUERIES)) break;
        uint last = getHitBufferIndex(count-1u,localIndex,DispatchRaysDimensions().xy);
        float end = WithoutDistanceBias(gHitDistAndFlow[last].x,gHitInstanceId[last]);
        ray.TMin = max(ray.TMin+0.001f,end+max(0.001f,abs(end)*2e-6f));
        if (ray.TMin>=ray.TMax) break;
    }
    return false;
}

float mptPeak(float3 c) { return max(c.r,max(c.g,c.b)); }

float mptPower(float a,float b) {
    if (a<=0.0f) return 0.0f;
    if (b<=0.0f) return 1.0f;
    float t = b/a;
    return rcp(1.0f+t*t);
}

struct MptClosure {
    float3 n, ng, v, albedo, f0;
    float alpha2, mirror, glossy;
    float eta, fresnel;
    float3 transmission, tint;
    bool glass;
};

float mptDielectricF(float ni,float nt,float ci,float ct) {
    float rs = (ni*ci-nt*ct)/max(ni*ci+nt*ct,EPSILON);
    float rp = (nt*ci-ni*ct)/max(nt*ci+ni*ct,EPSILON);
    return saturate(0.5f*(rs*rs+rp*rp));
}

MptClosure mptMake(MptHit hit,float3 v,float ni,float nt) {
    MptClosure b = (MptClosure)0;
    MaterialProperties mat = instanceMaterials[hit.slot];
    b.n = hit.n;
    b.ng = hit.ng;
    b.v = v;
    b.albedo = hit.albedo;
    b.glass = mat.refractionFactor>0.0f;
    // A normal map must not reflect into the solid or transmit back into
    // the incident medium. Fall back before computing the Fresnel weights.
    if ((b.glass || mat.reflectionFactor>0.0f) && dot(reflect(-v,b.n),b.ng)<=0.0f)
        b.n = b.ng;
    float nv = saturate(dot(b.n,v));
    if (b.glass) {
        b.eta = ni/nt;
        b.transmission = refract(-v,b.n,b.eta);
        if (dot(b.transmission,b.ng)>0.0f) {
            b.n = b.ng;
            nv = saturate(dot(b.n,v));
            b.transmission = refract(-v,b.n,b.eta);
        }
        // Bulk tint is integrated over the travelled segment. Water also
        // preserves a small surface contribution from the animated texture.
        b.tint = hit.water ? lerp(float3(1,1,1),hit.albedo,0.12f*hit.opacity) : 1.0f;
        float ct = saturate(-dot(b.n,b.transmission));
        b.fresnel = ct>0.0f ? mptDielectricF(ni,nt,nv,ct) : 1.0f;
        return b;
    }
    float mirror = saturate(mat.reflectionFactor);
    if (mirror>0.0f)
        b.mirror = saturate(mirror+(1.0f-mirror)*saturate(mat.reflectionFresnelFactor)*pow(1.0f-nv,5.0f));
    // The host initializes specularColor to white as a Phong multiplier.
    // It is not a metalness or F0 value. Retain the separate mirror lobe.
    b.f0 = 0.04f*hit.specular;
    // Convert RT64's Phong exponent into the squared GGX slope parameter.
    b.alpha2 = clamp(2.0f/(max(mat.specularExponent,0.0f)+2.0f),0.0004f,1.0f);
    float peak = mptPeak(b.f0);
    if (peak>0.0f) {
        float spec = peak+(1.0f-peak)*pow(1.0f-nv,5.0f);
        float diffuse = mptPeak((1.0f-b.f0)*b.albedo);
        b.glossy = diffuse>0.0f ? clamp(spec/(spec+diffuse),0.05f,0.95f) : 1.0f;
    }
    return b;
}

float mptG1(float cosine,float alpha2) {
    return 2.0f*cosine/(cosine+sqrt(alpha2+(1.0f-alpha2)*cosine*cosine));
}

// RT64 analytic lights have independent diffuse and specular colours.
// Colour changes the response only, never the material sampling density.
float4 mptEvalLit(MptClosure b,float3 l,float3 diffuseLight,float3 specularLight) {
    float nl = saturate(dot(b.n,l)), nv = saturate(dot(b.n,b.v));
    if (b.glass || b.mirror>=1.0f || nl<=0.0f || nv<=0.0f || dot(b.ng,l)<=0.0f) return 0.0f;
    float3 f = diffuseLight*b.albedo * (nl/M_PI);
    float pdf = nl/M_PI;
    if (b.glossy>0.0f) {
        float3 h = l+b.v;
        if (dot(h,h)<1e-16f) return 0.0f;
        h = normalize(h);
        float nh = saturate(dot(b.n,h)), vh = saturate(dot(b.v,h));
        float k = nh*nh*(b.alpha2-1.0f)+1.0f;
        float D = b.alpha2/(M_PI*k*k);
        // Visible-normal density converted to outgoing solid angle:
        // D(h) * G1(v) / (4 * nv), with nv cancelled at grazing angles.
        float visible = 0.5f*D/(nv+sqrt(b.alpha2+(1.0f-b.alpha2)*nv*nv));
        float3 F = b.f0+(1.0f-b.f0)*pow(1.0f-vh,5.0f);
        f = (1.0f-F)*f + specularLight*F*visible*mptG1(nl,b.alpha2);
        pdf = lerp(pdf,visible,b.glossy);
    }
    return (1.0f-b.mirror)*float4(f,pdf);
}

float4 mptEval(MptClosure b,float3 l) {
    return mptEvalLit(b,l,1.0f,1.0f);
}

struct MptSample {
    float3 direction, weight;
    float pdf;
    bool transmitted;
};

// Isotropic GGX VNDF. Stretch the view into hemisphere space, sample
// the projected disk, then transform the visible normal back to world space.
float3 mptVisibleNormal(MptClosure b,float u,float v) {
    float alpha = sqrt(b.alpha2);
    float nv = saturate(dot(b.n,b.v));
    float3 viewH = normalize(alpha*(b.v-b.n*nv)+b.n*nv);
    float3 axis = cross(b.n,viewH);
    float3 t = normalize(dot(axis,axis)>1e-12f ? axis : getPerpendicularVector(b.n));
    float3 bitangent = cross(viewH,t);
    float s,c;
    sincos(M_TWO_PI*v,s,c);
    float x = sqrt(u)*c;
    float y = lerp(sqrt(saturate(1.0f-x*x)),sqrt(u)*s,0.5f*(1.0f+saturate(dot(viewH,b.n))));
    float3 h = x*t+y*bitangent+sqrt(saturate(1.0f-x*x-y*y))*viewH;
    float z = dot(h,b.n);
    return normalize(alpha*(h-z*b.n)+max(0.0f,z)*b.n);
}

MptSample mptSample(MptClosure b,inout uint rng) {
    MptSample s = (MptSample)0;
    float choose = ptRand(rng);
    if (b.glass || choose<b.mirror) {
        // Divide each delta coefficient by its own discrete selection
        // probability. eta^2 is the radiance-mode transmission factor.
        s.transmitted = b.glass && choose>=b.fresnel;
        if (s.transmitted) {
            s.direction = normalize(b.transmission);
            s.weight = b.tint * (b.eta*b.eta);
        } else {
            s.direction = reflect(-b.v,b.n);
            s.weight = 1.0f;
        }
        return s;
    }
    float u = ptRand(rng);
    float v = ptRand(rng);
    if (ptRand(rng)<b.glossy) {
        float3 h = mptVisibleNormal(b,u,v);
        if (dot(h,b.v)<=0.0f) return s;
        s.direction = reflect(-b.v,h);
    } else {
        s.direction = ptDirection(b.n,sqrt(u),v);
    }
    // Invalid reflected directions have zero weight, never resample.
    float4 f = mptEval(b,s.direction);
    s.pdf = f.w;
    if (s.pdf>0.0f) s.weight = f.xyz/s.pdf;
    return s;
}

// Shoot a small ray bundle from the receiver to the sampled light plane.
// One Newton correction follows a locally smooth refracted path. The
// determinant measures the footprint relative to an unobstructed bundle.
// Supports a water exit or the two sides of one lens, not arbitrary chains.
struct MptConnection {
    float3 wi, throughput;
    bool bent;
};

MptConnection mptConnect(uint2 index,float3 origin,float3 axis,float nearT,float farT,
                         float3 sigma,float ior,uint budget,float coverage) {
    MptConnection result = (MptConnection)0;
    result.wi = axis;
    if (farT<=nearT || (mgpuMaterialPT&4u)==0u) {
        result.throughput = mptBeer(sigma,farT)*ptVisible(origin,axis,nearT,farT);
        return result;
    }
    float3 t = normalize(getPerpendicularVector(axis)), s = cross(axis,t);
    float stepAngle = clamp(3.0f/farT,0.001f,0.012f);
    float2 residual=0.0f, dx=0.0f, correction=0.0f;
    float gain=1.0f;
    uint shape=0u;
    [loop] for (uint probe=0u;probe<4u;++probe) {
        float2 offset = probe==0u ? float2(0,0) : probe==1u ? float2(stepAngle,0) :
                        probe==2u ? float2(0,stepAngle) : correction;
        float3 initial = normalize(axis+t*offset.x+s*offset.y);
        RayDesc r;
        r.Origin=origin;
        r.Direction=initial;
        r.TMin=nearT;
        float3 optical=sigma, weight=1.0f;
        float current=ior;
        float2 error=0.0f;
        uint sequence=0u;
        [loop] for (uint j=0u;j<=2u;++j) {
            float cosine = dot(r.Direction,axis);
            if (cosine<0.05f) return result;
            r.TMax = (farT-dot(r.Origin-origin,axis))/cosine;
            MptHit h;
            bool blocked=false;
            if (r.TMax>r.TMin) blocked=mptTrace(index,r,(RayDiff)0,false,coverage,h);
            if (!blocked) {
                weight*=mptBeer(optical,r.TMax);
                float3 p=r.Origin-origin+r.Direction*r.TMax;
                error=float2(dot(p,t),dot(p,s))/farT;
                break;
            }
            MaterialProperties m=instanceMaterials[h.slot];
            if (m.refractionFactor<=0.0f || j>=min(2u,budget)) return result;
            sequence=sequence*65537u+h.slot+1u;
            float glassIOR=h.water ? mptWaterIOR : rcp(clamp(m.refractionFactor,0.25f,4.0f));
            float from=h.entering ? current : glassIOR;
            float to=h.entering ? glassIOR : (j>0u ? ior : 1.0f);
            MptClosure boundary=mptMake(h,-r.Direction,from,to);
            if (boundary.fresnel>=1.0f) return result;
            weight*=mptBeer(optical,h.distance)*(1.0f-boundary.fresnel)*boundary.tint*
                    (boundary.eta*boundary.eta);
            current=to;
            optical=h.entering ? mptSigma(h) : (j>0u ? sigma : 0.0f);
            r.Origin=h.p;
            r.Direction=normalize(boundary.transmission);
            r.TMin=RAY_MIN_DISTANCE;
        }
        if (probe==0u) {
            if (sequence==0u) { result.throughput=weight; return result; }
            shape=sequence;
            residual=error;
        } else if (sequence!=shape) return result;
        else if (probe==1u) dx=(error-residual)/stepAngle;
        else if (probe==2u) {
            float2 dy=(error-residual)/stepAngle;
            float det=dx.x*dy.y-dy.x*dx.y;
            if (abs(det)<1e-5f) return result;
            correction=float2(dy.x*residual.y-dy.y*residual.x,dx.y*residual.x-dx.x*residual.y)/det;
            if (dot(correction,correction)>0.25f) return result;
            gain=min(6.0f,rcp(abs(det)))*pow(1.0f+dot(correction,correction),-1.5f);
        } else {
            if (length(error)>max(stepAngle,0.015f)) return result;
            result.wi=initial;
            result.throughput=weight*gain;
            result.bent=true;
        }
    }
    return result;
}

// RT64 analytic lights have no geometry. Condition both proposals on the
// same selected light. The engine's diffuse light unit includes a factor pi.
float3 mptAnalytic(uint2 index,MptHit hit,MptClosure b,MptSample next,uint budget,
                   float3 sigma,float ior,bool connected,inout uint rng,inout float3 events) {
    bool continuing=budget>0u;
    uint count,stride;
    SceneLights.GetDimensions(count,stride);
    if (!count) return 0.0f;
    uint mask = instanceMaterials[hit.slot].lightGroupMaskBits;
    if (mask==0u) return 0.0f;
    uint selected = 0;
    float total = 0.0f, chosen = 0.0f;
    [loop] for (uint i=0;i<count;++i) {
        if ((mask & SceneLights[i].groupBits)==0u) continue;
        float d = length(SceneLights[i].position-hit.p);
        if (d>=SceneLights[i].attenuationRadius || d<=EPSILON) continue;
        // Keep all nonzero lights eligible, even if the centre is below
        // the horizon. A finite sphere may still illuminate the surface.
        float w = mptPeak(max(abs(SceneLights[i].diffuseColor),abs(SceneLights[i].specularColor))) *
            pow(saturate(1.0f-d/SceneLights[i].attenuationRadius),SceneLights[i].attenuationExponent);
        if (!(w>0.0f)) continue;
        total += w;
        if (ptRand(rng)*total<w || chosen==0.0f) {
            selected = i;
            chosen = w;
        }
    }
    if (chosen==0.0f) return 0.0f;
    LightInfo light = SceneLights[selected];
    float3 delta = light.position-hit.p;
    float d = length(delta);
    float3 axis = delta/d;
    float power = (M_PI*(total/chosen))
        *pow(saturate(1.0f-d/light.attenuationRadius),light.attenuationExponent);
    float nearT = RAY_MIN_DISTANCE+max(0.0f,instanceMaterials[hit.slot].shadowRayBias);
    float farT = d-light.shadowOffset;
    float radius = saturate(light.pointRadius/d);
    float cap = 1.0f-sqrt(saturate(1.0f-radius*radius));
    bool pointLight=cap<1e-6f;
    float u = ptRand(rng);
    float v = ptRand(rng);
    float3 l = pointLight ? axis : ptDirection(axis,1.0f-cap*u,v);
    float pdf = rcp(M_TWO_PI*max(cap,1e-6f));
    float3 value = 0.0f;
    if (!b.glass && b.mirror<1.0f && dot(b.ng,l)>0.0f) {
        MptConnection c=mptConnect(index,hit.p,l,nearT,farT,sigma,ior,budget,ptRand(rng));
        float4 f=mptEvalLit(b,c.wi,light.diffuseColor,light.specularColor);
        float mis=(pointLight || c.bent || !continuing) ? 1.0f : mptPower(pdf,f.w);
        value=f.xyz*mis*c.throughput;
        if (c.bent && any(value>0.0f)) events.b=1.0f;
    }
    if (!pointLight && continuing && !(connected && next.transmitted) &&
        any(next.weight>0.0f) && dot(next.direction,axis)>=1.0f-cap) {
        float mis = next.pdf>0.0f ? mptPower(next.pdf,pdf) : 1.0f;
        float3 response = next.weight*light.specularColor;
        if (next.pdf>0.0f)
            response = mptEvalLit(b,next.direction,light.diffuseColor,light.specularColor).xyz/next.pdf;
        value += response*(pdf*mis)*ptVisible(hit.p,next.direction,nearT,farT)*mptBeer(sigma,farT);
    }
    return power*value;
}

// material_emitters.h appends world-space triangles to the existing structured
// buffer. The original slot range remains unchanged for all hit shaders.
struct MptEmitter {
    float3 a, b, c;
    float area, pmf;
    uint slot, primitiveId;
};

MptEmitter mptEmitter(uint idx) {
    MaterialProperties t = instanceMaterials[mgpuEmitterStart+idx];
    MptEmitter e;
    e.slot = uint(t.diffuseTexIndex);
    e.primitiveId = uint(t.normalTexIndex);
    e.a = t.specularColor;
    e.b = t.selfLight;
    e.c = t.fogColor;
    e.area = t.reflectionFactor;
    e.pmf = float(t.fogEnabled)*(1.0f/8388608.0f);
    return e;
}

// Same 23-bit intervals as buildEmitterCdf. Both NEE and hit MIS use
// the stored width, including any rounding and the minimum one-bin mass.
MptEmitter mptSelectEmitter(inout uint rng) {
    uint bin = uint(ptRand(rng)*8388608.0f);
    uint lo=0u,hi=mgpuEmitterCount-1u;
    [loop] while (lo<hi) {
        uint mid = lo+(hi-lo)/2u;
        if (bin<instanceMaterials[mgpuEmitterStart+mid].lightGroupMaskBits) hi=mid;
        else lo=mid+1u;
    }
    return mptEmitter(lo);
}

float mptLightPdf(MptEmitter e,float3 l,float distance) {
    float3 crossEdges = cross(e.b-e.a,e.c-e.a);
    if (e.area<=0.0f || dot(crossEdges,crossEdges)<=0.0f) return 0.0f;
    float projectedArea = e.area*abs(dot(normalize(crossEdges),l));
    if (projectedArea<=0.0f) return 0.0f;
    return e.pmf*(distance*distance)/projectedArea;
}

float mptHitPdf(MptHit hit,float3 direction) {
    uint lo=0, hi=mgpuEmitterCount;
    [loop] while (lo<hi) {
        uint mid = lo+(hi-lo)/2u;
        MptEmitter e = mptEmitter(mid);
        if (e.slot==hit.slot && e.primitiveId==hit.primitiveId)
            return mptLightPdf(e,direction,hit.distance);
        if (e.slot<hit.slot || (e.slot==hit.slot && e.primitiveId<hit.primitiveId))
            lo = mid+1u;
        else hi = mid;
    }
    return 0.0f;
}

float3 mptEmission(MptHit hit) {
    return hit.albedo*max(instanceMaterials[hit.slot].selfLight,0.0f);
}

float3 mptArea(uint2 localIndex,MptHit hit,MptClosure b,bool continuing,float3 sigma,inout uint rng) {
    if (mgpuEmitterCount==0u || b.glass || b.mirror>=1.0f) return 0.0f;
    MptEmitter e = mptSelectEmitter(rng);
    if (e.slot==hit.slot && e.primitiveId==hit.primitiveId) return 0.0f;
    float u = sqrt(ptRand(rng));
    float v = ptRand(rng);
    float3 delta = lerp(e.a,lerp(e.b,e.c,v),u)-hit.p;
    float d = length(delta);
    if (d<=RAY_MIN_DISTANCE || d>RAY_MAX_DISTANCE) return 0.0f;
    float3 l = delta/d;
    float4 f = mptEval(b,l);
    float pdf = mptLightPdf(e,l,d);
    if (pdf<=0.0f || f.w<=0.0f) return 0.0f;
    // Trace the actual surface: the same texture combiner, alpha test and
    // vertex color must be evaluated by both the NEE and hit proposals.
    RayDesc ray;
    ray.Origin = hit.p;
    ray.Direction = l;
    ray.TMin = RAY_MIN_DISTANCE;
    ray.TMax = min(RAY_MAX_DISTANCE,d+max(RAY_MIN_DISTANCE,d*1e-5f));
    MptHit target;
    if (!mptTrace(localIndex,ray,(RayDiff)0,false,ptRand(rng),target)) return 0.0f;
    if (target.slot!=e.slot || target.primitiveId!=e.primitiveId) return 0.0f;
    return mptBeer(sigma,d)*mptEmission(target)*f.xyz*(mptPower(pdf,continuing ? f.w : 0.0f)/pdf);
}

float3 mptEnvironment(uint2 pixel,float3 dir,bool camera) {
    if (camera) {
        float2 uv = (float2(pixel)+pixelJitter)/resolution.xy;
        float4 sky = SampleSky2D(uv);
        return lerp(SampleBackground2D(uv),sky.rgb,sky.a);
    }
    float4 sky = SampleSkyPlane(dir);
    return lerp(SampleBackgroundAsEnvMap(dir),sky.rgb,sky.a)*giSkyStrength;
}

float3 mptIntegrate(uint2 pixel,uint2 localIndex) {
    float2 d = ((float2(pixel)+0.5f+pixelJitter)/resolution.xy)*2.0f-1.0f;
    float4 target = mul(projectionI,float4(d.x,-d.y,1,1));
    float3 eye = mul(viewI,float4(0,0,0,1)).xyz;
    float3 direction = mul(viewI,float4(target.xyz,0)).xyz;
    RayDiff primaryDiff = (RayDiff)0;
    computeRayDiffs(d.x*cameraU.xyz+d.y*cameraV.xyz+cameraW.xyz,
                    cameraU.xyz,cameraV.xyz,resolution.zw,primaryDiff.dDdx,primaryDiff.dDdy);
    bool lanes = mgpuWorkerRows==uint(resolution.y);
    uint first = lanes && mgpuIsWorker==0u ? 1u : 0u;
    uint stepSize = lanes ? 2u : 1u;
    uint localSamples = (giSamples+stepSize-1u-first)/stepSize;
    uint seed = ptHash(pixel.x+pixel.y*uint(resolution.x)) ^ ptHash(frameCount+17u);
    float3 sum = 0.0f;
    [loop] for (uint sampleId=first;sampleId<giSamples;sampleId+=stepSize) {
        uint rng = ptHash(seed ^ (sampleId*0x9e3779b9u));
        RayDesc ray;
        ray.Origin = eye;
        ray.Direction = direction;
        ray.TMin = RAY_MIN_DISTANCE;
        ray.TMax = RAY_MAX_DISTANCE;
        RayDiff diffs = primaryDiff;
        float3 beta = 1.0f;
        float etaScale = 1.0f;
        float3 value = 0.0f;
        float prevPdf = 0.0f;
        // Open water occupies the base layer. Only solids consume stack
        // entries, so a sheet never leaves a phantom closed volume behind.
        float4 medium[9];
        medium[0] = (mgpuMaterialPT&2u)!=0u ? float4(mptWaterSigma,mptWaterIOR) : float4(0,0,0,1);
        uint top = 0u;
        float3 events=0.0f;
        uint afterDiffuse=3u;
        [loop] for (uint depth=0;depth<=mgpuBounces;++depth) {
            MptHit hit;
            float coverage=ptRand(rng);
            if (depth==0u) coverage=min(0.99999994f,(float(sampleId)+coverage)/float(giSamples));
            bool found=mptTrace(localIndex,ray,diffs,depth==0u,coverage,hit);
            if (hit.layers>=2u) events.g=1.0f;
            if (!found) {
                float3 tr=mptBeer(medium[top].xyz,RAY_MAX_DISTANCE);
                if (top==0u && medium[0].w==mptWaterIOR) value+=beta*mptWaterSource(tr);
                value += beta*tr*mptEnvironment(pixel,normalize(ray.Direction),depth==0u);
                break;
            }
            MaterialProperties mat = instanceMaterials[hit.slot];
            bool glass=mat.refractionFactor>0.0f;
            float ior=hit.water ? mptWaterIOR : rcp(clamp(mat.refractionFactor,0.25f,4.0f));
            bool matchedExit=glass && !hit.entering && !hit.water && top>0u && medium[top].w==ior;
            bool insideExit=glass && !hit.entering && !matchedExit;
            float3 sigma=insideExit ? mptSigma(hit) : medium[top].xyz;
            float ni=insideExit ? ior : medium[top].w;
            float nt=hit.entering ? ior : (hit.water ? 1.0f : medium[matchedExit ? top-1u : top].w);
            if (any(sigma>0.0f)) events.r=1.0f;
            float3 tr=mptBeer(sigma,hit.distance*length(ray.Direction));
            if ((top==0u && medium[0].w==mptWaterIOR) || (insideExit && hit.water))
                value+=beta*mptWaterSource(tr);
            beta*=tr;
            if (depth==0u && mat.fogEnabled!=0u) {
                float4 fog = ComputeFogFromCamera(hit.slot,hit.p);
                value += beta*fog.rgb*fog.a;
                beta *= 1.0f-fog.a;
            }
            float3 emission = mptEmission(hit);
            if (prevPdf>0.0f && any(emission>0.0f))
                emission *= mptPower(prevPdf,mptHitPdf(hit,ray.Direction));
            value += beta*emission;

            MptClosure b = mptMake(hit,-normalize(ray.Direction),ni,nt);
            if (depth==0u && !b.glass)
                value += beta*hit.albedo*(1.0f-b.mirror)*(1.0f-b.f0)*ambientBaseColor.rgb;
            bool continuing = depth<mgpuBounces;
            MptSample next = (MptSample)0;
            if (continuing) next = mptSample(b,rng);
            float3 direct = mptAnalytic(localIndex,hit,b,next,mgpuBounces-depth,sigma,ni,afterDiffuse<2u,rng,events);
            direct += mptArea(localIndex,hit,b,continuing,sigma,rng);
            value += beta*direct;
            if (!continuing || !any(next.weight>0.0f)) break;
            if (next.transmitted) {
                if (hit.water) {
                    medium[0]=hit.entering ? float4(mptWaterSigma,mptWaterIOR) : float4(0,0,0,1);
                } else if (hit.entering) {
                    if (top>=8u) break;
                    ++top;
                    medium[top] = float4(mptSigma(hit),nt);
                } else if (matchedExit) --top;
                // Cancel the radiance-mode eta factor for roulette only.
                etaScale /= b.eta*b.eta;
            }
            beta *= next.weight;
            // Roulette happens after both direct estimates. It only thins
            // continuation, so both sides of emitter MIS use next.pdf.
            if (depth>=2u) {
                float survive = clamp(mptPeak(beta)*etaScale,0.05f,0.95f);
                if (ptRand(rng)>=survive) break;
                beta /= survive;
            }
            afterDiffuse=next.pdf>0.0f ? 0u : (next.transmitted ? afterDiffuse+1u : 3u);
            prevPdf = next.pdf;
            ray.Origin = hit.p;
            ray.Direction = normalize(next.direction);
            diffs = (RayDiff)0;
        }
        if ((mgpuMaterialPT&8u)!=0u) sum += events;
        else if (all(isfinite(value))) sum += value;
    }
    return clamp(sum/float(localSamples),0.0f,65504.0f);
}

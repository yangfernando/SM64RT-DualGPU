// Build once per public header with the same target architecture and packing.
// Compare stdout. No RT64 library or device is needed.
#include <cstddef>
#include <cstdio>
#include <type_traits>

#include "rt64.h"

#ifdef RT64_MINIMAL
#error The layout probe requires the full RT64_LIBRARY function table.
#endif

#define ABI_TYPE(T)                                                          \
    static_assert(std::is_standard_layout_v<T>);                             \
    std::printf(#T " sizeof=%zu alignof=%zu\n", sizeof(T), alignof(T))
#define ABI_FIELD(T, M) std::printf(#T "." #M " offsetof=%zu\n", offsetof(T, M))

int main() {
    static_assert(sizeof(void*) == 8, "Build the RT64 probe for x64");
    ABI_TYPE(RT64_VECTOR2);
    ABI_FIELD(RT64_VECTOR2, x);
    ABI_FIELD(RT64_VECTOR2, y);

    ABI_TYPE(RT64_VECTOR3);
    ABI_FIELD(RT64_VECTOR3, x);
    ABI_FIELD(RT64_VECTOR3, y);
    ABI_FIELD(RT64_VECTOR3, z);

    ABI_TYPE(RT64_VECTOR4);
    ABI_FIELD(RT64_VECTOR4, x);
    ABI_FIELD(RT64_VECTOR4, y);
    ABI_FIELD(RT64_VECTOR4, z);
    ABI_FIELD(RT64_VECTOR4, w);

    ABI_TYPE(RT64_MATRIX4);
    ABI_FIELD(RT64_MATRIX4, m);

    ABI_TYPE(RT64_RECT);
    ABI_FIELD(RT64_RECT, x);
    ABI_FIELD(RT64_RECT, y);
    ABI_FIELD(RT64_RECT, w);
    ABI_FIELD(RT64_RECT, h);

    ABI_TYPE(RT64_MATERIAL);
    ABI_FIELD(RT64_MATERIAL, diffuseTexIndex);
    ABI_FIELD(RT64_MATERIAL, normalTexIndex);
    ABI_FIELD(RT64_MATERIAL, specularTexIndex);
    ABI_FIELD(RT64_MATERIAL, ignoreNormalFactor);
    ABI_FIELD(RT64_MATERIAL, uvDetailScale);
    ABI_FIELD(RT64_MATERIAL, reflectionFactor);
    ABI_FIELD(RT64_MATERIAL, reflectionFresnelFactor);
    ABI_FIELD(RT64_MATERIAL, reflectionShineFactor);
    ABI_FIELD(RT64_MATERIAL, refractionFactor);
    ABI_FIELD(RT64_MATERIAL, specularColor);
    ABI_FIELD(RT64_MATERIAL, specularExponent);
    ABI_FIELD(RT64_MATERIAL, solidAlphaMultiplier);
    ABI_FIELD(RT64_MATERIAL, shadowAlphaMultiplier);
    ABI_FIELD(RT64_MATERIAL, depthBias);
    ABI_FIELD(RT64_MATERIAL, shadowRayBias);
    ABI_FIELD(RT64_MATERIAL, selfLight);
    ABI_FIELD(RT64_MATERIAL, lightGroupMaskBits);
    ABI_FIELD(RT64_MATERIAL, fogColor);
    ABI_FIELD(RT64_MATERIAL, diffuseColorMix);
    ABI_FIELD(RT64_MATERIAL, fogMul);
    ABI_FIELD(RT64_MATERIAL, fogOffset);
    ABI_FIELD(RT64_MATERIAL, fogEnabled);
    ABI_FIELD(RT64_MATERIAL, lockMask);
    ABI_FIELD(RT64_MATERIAL, enabledAttributes);

    ABI_TYPE(RT64_LIGHT);
    ABI_FIELD(RT64_LIGHT, position);
    ABI_FIELD(RT64_LIGHT, diffuseColor);
    ABI_FIELD(RT64_LIGHT, attenuationRadius);
    ABI_FIELD(RT64_LIGHT, pointRadius);
    ABI_FIELD(RT64_LIGHT, specularColor);
    ABI_FIELD(RT64_LIGHT, shadowOffset);
    ABI_FIELD(RT64_LIGHT, attenuationExponent);
    ABI_FIELD(RT64_LIGHT, flickerIntensity);
    ABI_FIELD(RT64_LIGHT, groupBits);

    ABI_TYPE(RT64_SCENE_DESC);
    ABI_FIELD(RT64_SCENE_DESC, ambientBaseColor);
    ABI_FIELD(RT64_SCENE_DESC, ambientNoGIColor);
    ABI_FIELD(RT64_SCENE_DESC, eyeLightDiffuseColor);
    ABI_FIELD(RT64_SCENE_DESC, eyeLightSpecularColor);
    ABI_FIELD(RT64_SCENE_DESC, skyDiffuseMultiplier);
    ABI_FIELD(RT64_SCENE_DESC, skyHSLModifier);
    ABI_FIELD(RT64_SCENE_DESC, skyYawOffset);
    ABI_FIELD(RT64_SCENE_DESC, giDiffuseStrength);
    ABI_FIELD(RT64_SCENE_DESC, giSkyStrength);

    ABI_TYPE(RT64_VIEW_DESC);
    ABI_FIELD(RT64_VIEW_DESC, resolutionScale);
    ABI_FIELD(RT64_VIEW_DESC, motionBlurStrength);
    ABI_FIELD(RT64_VIEW_DESC, diSamples);
    ABI_FIELD(RT64_VIEW_DESC, giSamples);
    ABI_FIELD(RT64_VIEW_DESC, maxLights);
    ABI_FIELD(RT64_VIEW_DESC, upscaler);
    ABI_FIELD(RT64_VIEW_DESC, upscalerMode);
    ABI_FIELD(RT64_VIEW_DESC, upscalerSharpness);
    ABI_FIELD(RT64_VIEW_DESC, denoiserEnabled);

    ABI_TYPE(RT64_INSTANCE_DESC);
    ABI_FIELD(RT64_INSTANCE_DESC, mesh);
    ABI_FIELD(RT64_INSTANCE_DESC, transform);
    ABI_FIELD(RT64_INSTANCE_DESC, previousTransform);
    ABI_FIELD(RT64_INSTANCE_DESC, diffuseTexture);
    ABI_FIELD(RT64_INSTANCE_DESC, normalTexture);
    ABI_FIELD(RT64_INSTANCE_DESC, specularTexture);
    ABI_FIELD(RT64_INSTANCE_DESC, shader);
    ABI_FIELD(RT64_INSTANCE_DESC, material);
    ABI_FIELD(RT64_INSTANCE_DESC, scissorRect);
    ABI_FIELD(RT64_INSTANCE_DESC, viewportRect);
    ABI_FIELD(RT64_INSTANCE_DESC, flags);

    ABI_TYPE(RT64_TEXTURE_DESC);
    ABI_FIELD(RT64_TEXTURE_DESC, bytes);
    ABI_FIELD(RT64_TEXTURE_DESC, byteCount);
    ABI_FIELD(RT64_TEXTURE_DESC, format);
    ABI_FIELD(RT64_TEXTURE_DESC, width);
    ABI_FIELD(RT64_TEXTURE_DESC, height);
    ABI_FIELD(RT64_TEXTURE_DESC, rowPitch);

    ABI_TYPE(RT64_LIBRARY);
    ABI_FIELD(RT64_LIBRARY, handle);
    ABI_FIELD(RT64_LIBRARY, GetLastError);
    ABI_FIELD(RT64_LIBRARY, CreateDevice);
    ABI_FIELD(RT64_LIBRARY, DestroyDevice);
    ABI_FIELD(RT64_LIBRARY, DrawDevice);
    ABI_FIELD(RT64_LIBRARY, CreateView);
    ABI_FIELD(RT64_LIBRARY, SetViewPerspective);
    ABI_FIELD(RT64_LIBRARY, SetViewDescription);
    ABI_FIELD(RT64_LIBRARY, SetViewSkyPlane);
    ABI_FIELD(RT64_LIBRARY, GetViewRaytracedInstanceAt);
    ABI_FIELD(RT64_LIBRARY, GetViewUpscalerSupport);
    ABI_FIELD(RT64_LIBRARY, DestroyView);
    ABI_FIELD(RT64_LIBRARY, CreateScene);
    ABI_FIELD(RT64_LIBRARY, SetSceneDescription);
    ABI_FIELD(RT64_LIBRARY, SetSceneLights);
    ABI_FIELD(RT64_LIBRARY, DestroyScene);
    ABI_FIELD(RT64_LIBRARY, CreateMesh);
    ABI_FIELD(RT64_LIBRARY, SetMesh);
    ABI_FIELD(RT64_LIBRARY, DestroyMesh);
    ABI_FIELD(RT64_LIBRARY, CreateShader);
    ABI_FIELD(RT64_LIBRARY, DestroyShader);
    ABI_FIELD(RT64_LIBRARY, CreateInstance);
    ABI_FIELD(RT64_LIBRARY, SetInstanceDescription);
    ABI_FIELD(RT64_LIBRARY, DestroyInstance);
    ABI_FIELD(RT64_LIBRARY, CreateTexture);
    ABI_FIELD(RT64_LIBRARY, DestroyTexture);
    ABI_FIELD(RT64_LIBRARY, CreateInspector);
    ABI_FIELD(RT64_LIBRARY, HandleMessageInspector);
    ABI_FIELD(RT64_LIBRARY, PrintClearInspector);
    ABI_FIELD(RT64_LIBRARY, PrintMessageInspector);
    ABI_FIELD(RT64_LIBRARY, SetSceneInspector);
    ABI_FIELD(RT64_LIBRARY, SetMaterialInspector);
    ABI_FIELD(RT64_LIBRARY, SetLightsInspector);
    ABI_FIELD(RT64_LIBRARY, DestroyInspector);

    return std::fflush(stdout) != 0 || std::ferror(stdout) != 0;
}

"""Generate the instrumented build from a clean copy of the exact locked legacy source."""
from pathlib import Path
import shutil
import sys
import re

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / 'shaders'))
import patch_shaders


def once(text, needle, replacement):
    if text.count(needle) != 1:
        raise ValueError(f'expected unique RT64 anchor {needle!r}, found {text.count(needle)}')
    return text.replace(needle, replacement)


def wrap(text, needle, pass_id, device):
    start = text.index(needle)
    end = text.index(';', start) + 1
    call = text[start:end]
    return once(text, call, f"""{device}->node.timer.begin({device}->getD3D12CommandList(), mgpu::{pass_id});
    {call}
    {device}->node.timer.end({device}->getD3D12CommandList());""")


def device_header(text):
    text = once(text, 'IDXGISwapChain3 *d3dSwapChain;', 'IDXGISwapChain3 *d3dSwapChain = nullptr;')
    text = once(text, '#include "rt64_common.h"', '''#include "rt64_common.h"
#ifndef RT64_MINIMAL
#include "experiment.h"
#endif''')
    return once(text, 'void draw(int vsyncInterval, float deltaTimeMs);', '''mgpu::Node node;
        void continueAfterSubmit() {
            submitCommandList();
            // The allocator must NOT be reset while the first list is in flight.
            D3D12_CHECK(d3dCommandList->Reset(d3dCommandAllocator, nullptr));
            d3dCommandListOpen = true;
        }
        void draw(int vsyncInterval, float deltaTimeMs);''')


def device_cpp(text):
    text = once(text, '\tcreateDXGIFactory();', '''    if (mgpu::config().active && mgpu::option("SM64RT_DRED") == "1" && !mgpu::creating_worker()) {
        Microsoft::WRL::ComPtr<ID3D12DeviceRemovedExtendedDataSettings> dred;
        D3D12_CHECK(D3D12GetDebugInterface(IID_PPV_ARGS(&dred)));
        dred->SetAutoBreadcrumbsEnablement(D3D12_DRED_ENABLEMENT_FORCED_ON);
        dred->SetPageFaultEnablement(D3D12_DRED_ENABLEMENT_FORCED_ON);
    }
    createDXGIFactory();''')
    text, n = re.subn(r'(d3dAllocator->CreateResource\([^;]+\));', r'D3D12_CHECK(\1);', text)
    if n != 2:
        raise ValueError('Missing allocator checks')
    text = once(text, '#include "rt64_device.h"', '#include "rt64_device.h"\n#include "runtime.h"\n#include <dxgi1_5.h>')
    text = once(text, 'int newHeight = rect.bottom - rect.top;', '''int newHeight = rect.bottom - rect.top;
    // The flip chain stretches the fixed internal image into a 16:9 client.
    // Never resize only one adapter's history or cross-device resources.
    if (mgpu::config().live && mgpu::config().scaledWindow) {
        newWidth = int(mgpu::config().width);
        newHeight = int(mgpu::config().height);
    }''')
    text = once(text, 'swapChainDesc.SampleDesc.Count = 1;', '''swapChainDesc.SampleDesc.Count = 1;
    if (mgpu::config().scaledWindow) swapChainDesc.Scaling = DXGI_SCALING_STRETCH;
    if (mgpu::config().present == "tearing") {
        Microsoft::WRL::ComPtr<IDXGIFactory5> factory;
        D3D12_CHECK(dxgiFactory->QueryInterface(IID_PPV_ARGS(&factory)));
        BOOL supported = FALSE;
        D3D12_CHECK(factory->CheckFeatureSupport(DXGI_FEATURE_PRESENT_ALLOW_TEARING, &supported, sizeof(supported)));
        if (!supported) throw std::runtime_error("DXGI tearing is unavailable");
        swapChainDesc.Flags = DXGI_SWAP_CHAIN_FLAG_ALLOW_TEARING;
    }''')
    text = once(text, 'ResizeBuffers(0, 0, 0, DXGI_FORMAT_UNKNOWN, 0)',
                'ResizeBuffers(0, 0, 0, DXGI_FORMAT_UNKNOWN, mgpu::config().present == "tearing" ? DXGI_SWAP_CHAIN_FLAG_ALLOW_TEARING : 0)')
    # Worker has a size-only HWND. Never acquire, bind or write a desktop
    # back buffer on the non-presenting device.
    text = once(text, '// Describe and create the swap chain.', '''if (!mgpu::creating_worker()) {
    // Describe and create the swap chain.''')
    text = once(text, 'createRTVs();\n\n\tD3D12_CHECK(d3dDevice->CreateCommandAllocator',
                'createRTVs();\n    } else { d3dFrameIndex = 0; }\n\n\tD3D12_CHECK(d3dDevice->CreateCommandAllocator')
    text = once(text, '// Indicate that the back buffer will be used as a render target.',
                'if (node.worker) return;\n    // Indicate that the back buffer will be used as a render target.')
    text = once(text, 'RT64_LOG_PRINTF("Reset render target");',
                'if (node.worker) { postRender(vsyncInterval); return; }\n    RT64_LOG_PRINTF("Reset render target");')
    text = once(text, 'd3dAdapter->GetDesc1(&desc);', '''d3dAdapter->GetDesc1(&desc);
            const auto& cfg = mgpu::config();
            if (cfg.active) {
                const auto& requested = mgpu::creating_worker() ? cfg.worker : cfg.master;
                if (_stricmp(mgpu::luid(desc.AdapterLuid).c_str(), requested.c_str()) != 0) {
                    d3dAdapter->Release();
                    d3dAdapter = nullptr;
                    continue;
                }
                std::fprintf(stderr, "Requested adapter %s\\n", requested.c_str());
            }''')
    text = once(text, 'createRaytracingPipeline();\n#endif', '''createRaytracingPipeline();
    mgpu::experiment().attach(node, mgpu::creating_worker(), d3dDevice, d3dCommandQueue, d3dAdapter);
#endif''')
    text = once(text, 'auto scenesCopy = scenes;', '''if (mgpu::config().active && !node.worker) mgpu::experiment().close();
    auto scenesCopy = scenes;''')
    text = once(text, '// Indicate that the back buffer will now be used to present.', '''const bool timed = mgpu::experiment().measuring();
    // The host uploads meshes before DrawDevice. Reopen the worker list
    // immediately after the master fence joins the two branches.
    static thread_local RT64::Device *pairedWorker = nullptr;
    if (!timed && mgpu::config().host) node.timer.discard();
    if (timed) {
        if (!node.worker) mgpu::experiment().capture_frame(d3dCommandList, getD3D12RenderTarget());
        node.timer.resolve(d3dCommandList);
    }
    if (node.worker) {
        // The master's end-of-frame fence joins both queues before the next DrawDevice.
        submitCommandList();
        mgpu::experiment().send();
        if (mgpu::config().host) pairedWorker = this;
        return;
    }
    // Indicate that the back buffer will now be used to present.''')
    text = once(text, '// Present the frame.', '''if (timed) mgpu::experiment().release();
    const auto beforePresent = timed ? mgpu::qpc() : 0;
    // Present the frame.''')
    text = once(text, 'D3D12_CHECK(d3dSwapChain->Present(vsyncInterval, 0));\n\n\twaitForGPU();', '''if (mgpu::config().present != "off") {
        const UINT flags = mgpu::config().present == "tearing" && vsyncInterval == 0 ? DXGI_PRESENT_ALLOW_TEARING : 0;
        D3D12_CHECK(d3dSwapChain->Present(vsyncInterval, flags));
    }
    const auto afterPresent = timed ? mgpu::qpc() : 0;
    waitForGPU();
    if (timed) mgpu::experiment().collect(beforePresent, afterPresent, mgpu::qpc());
    if (pairedWorker) {
        pairedWorker->resetCommandList();
        pairedWorker = nullptr;
    }''')
    text = once(text, 'RT64_LOG_PRINTF("Started device draw");', '''RT64_LOG_PRINTF("Started device draw");
    node.cpu.begin(mgpu::experiment().tracing());
    if (node.worker && !d3dCommandListOpen) resetCommandList();''')
    text = once(text, 'if (d3dRtStateObjectDirty) {\n\t\tcreateRaytracingPipeline();',
                '''if (d3dRtStateObjectDirty) {
        node.cpu.measure(node.cpu.rtpso, [&]{ createRaytracingPipeline(); });''')
    text = once(text, '// Render each scene.', '''if (node.cpu.draw) node.cpu.record = mgpu::qpc();
    // Render each scene.''')
    text = once(text, 'RT64_LOG_PRINTF("Started device postrender");', '''RT64_LOG_PRINTF("Started device postrender");
    if (node.cpu.draw) node.cpu.execute = mgpu::qpc();''')
    text = once(text, '// Update all scenes as necessary.', '''// Upload-only frames must complete before the game can recycle meshes.
    if (node.worker && mgpu::config().host && !mgpu::number("SM64RT_HOST_FRAME", 0, 0, 10000000)) {
        node.timer.discard();
        submitCommandList();
        waitForGPU();
        resetCommandList();
        return;
    }
    mgpu::experiment().begin(node, width, height);
    // Update all scenes as necessary.''')
    text = once(text, 'd3dCommandAllocator->Reset();', 'D3D12_CHECK(d3dCommandAllocator->Reset());')
    text = once(text, 'd3dCommandList->Reset(d3dCommandAllocator, nullptr);',
                'D3D12_CHECK(d3dCommandList->Reset(d3dCommandAllocator, nullptr));')
    text = once(text, 'd3dCommandList->Close();', 'D3D12_CHECK(d3dCommandList->Close());')
    text = once(text, 'd3dCommandQueue->Signal(d3dFence, d3dFenceValue);',
                'D3D12_CHECK(d3dCommandQueue->Signal(d3dFence, d3dFenceValue));')
    text = once(text, 'd3dFence->SetEventOnCompletion(d3dFenceValue, d3dFenceEvent);',
                'D3D12_CHECK(d3dFence->SetEventOnCompletion(d3dFenceValue, d3dFenceEvent));')
    text = once(text, 'WaitForSingleObjectEx(d3dFenceEvent, INFINITE, FALSE);', '''if (WaitForSingleObjectEx(d3dFenceEvent, mgpu::config().active ? 30000 : INFINITE, FALSE) != WAIT_OBJECT_0)
        throw std::runtime_error("DIRECT queue wait failed or timed out");
    if (mgpu::config().active) D3D12_CHECK(d3dDevice->GetDeviceRemovedReason());''')
    # Fail the benchmark process instead of swallowing a failed draw and writing later bad samples.
    text = once(text, 'device->draw(vsyncInterval, deltaTimeMs);\n\t}\n\tRT64_CATCH_EXCEPTION();', '''device->draw(vsyncInterval, deltaTimeMs);
    }
    catch (const std::exception& e) {
        RT64::GlobalLastError = e.what();
        fprintf(stderr, "Draw failed: %s\\n", e.what());
        if (mgpu::config().active) {
            mgpu::experiment().diagnose();
            fflush(stderr);
            ExitProcess(3);
        }
    }''')
    return text


def texture_cpp(text):
    text = text.replace('d3dCommandList->DiscardResource(textureUpload.Get(), nullptr);', '')
    return text.replace('D3D12_RESOURCE_STATE_PIXEL_SHADER_RESOURCE',
                        '(D3D12_RESOURCE_STATE_PIXEL_SHADER_RESOURCE | D3D12_RESOURCE_STATE_NON_PIXEL_SHADER_RESOURCE)')


def tlas_header(text):
    return once(text, 'std::vector<Instance> m_instances;',
                '''std::vector<Instance> m_instances;
  std::vector<D3D12_RAYTRACING_INSTANCE_DESC> m_cpuDescriptors;''')


def tlas_cpp(text):
    # Bitfield assignments can read back the destination. Assemble in cached
    # CPU memory and write the upload heap once, with its exact dirty range.
    start = text.index('  // Copy the descriptors in the target descriptor buffer')
    end = text.index('  // Create the description for each instance', start)
    text = once(text, text[start:end], '''  const auto instanceCount = static_cast<UINT>(m_instances.size());
  const size_t activeBytes = m_instances.size() * sizeof(D3D12_RAYTRACING_INSTANCE_DESC);
  if (activeBytes > m_instanceDescsSizeInBytes)
    throw std::logic_error("Stale TLAS descriptor buffer size");
  m_cpuDescriptors.resize(m_instances.size());
  auto* instanceDescs = m_cpuDescriptors.data();

''')
    return once(text, '  descriptorsBuffer->Unmap(0, nullptr);', '''  const size_t writtenBytes = updateOnly ? activeBytes : static_cast<size_t>(m_instanceDescsSizeInBytes);
  if (writtenBytes != 0)
  {
    D3D12_RANGE noRead{0, 0};
    void* upload = nullptr;
    if (FAILED(descriptorsBuffer->Map(0, &noRead, &upload)) || !upload)
      throw std::logic_error("Cannot map TLAS descriptor buffer");
    if (activeBytes) memcpy(upload, instanceDescs, activeBytes);
    if (writtenBytes > activeBytes)
      memset(static_cast<unsigned char*>(upload) + activeBytes, 0, writtenBytes - activeBytes);
    D3D12_RANGE written{0, writtenBytes};
    descriptorsBuffer->Unmap(0, &written);
  }''')


def emitter_table(text):
    # Keep the existing SRV and all instance indices. Only the material path
    # reads the suffix. Build it before allocation and descriptor creation.
    anchor = 'uint32_t newBufferSize = ROUND_UP(totalInstances * sizeof(RT64_MATERIAL), D3D12_CONSTANT_BUFFER_DATA_PLACEMENT_ALIGNMENT);'
    text = once(text, anchor, '''mgpuEmitters.clear();
    if (mgpu::config().materialPT) {
        unsigned glass=0,water=0;
        bool underwater=false;
        const auto inverseView=DirectX::XMMatrixInverse(nullptr,globalParamsBufferData.view);
        const auto eye=DirectX::XMVector3TransformCoord(DirectX::XMVectorZero(),inverseView);
        for (unsigned slot=0;slot<rtInstances.size();++slot) {
            const auto& inst=rtInstances[slot];
            if (inst.material.refractionFactor>0.f) ++glass;
            if (mgpu::waterMaterial(inst.material)) {
                ++water;
                underwater |= inst.instance->getMesh()->emitterMesh.submerged(inst.transform,eye);
            }
            const auto& e=inst.material.selfLight;
            if (e.x>0 || e.y>0 || e.z>0)
                inst.instance->getMesh()->emitterMesh.append(mgpuEmitters,slot,inst.transform,e);
        }
        mgpu::buildEmitterCdf(mgpuEmitters);
        mgpuMediumFlags=(underwater?2u:0u)|(glass?4u:0u);
        if (mgpu::experiment().capture())
            std::fprintf(stderr,"SM64RT_MEDIUM_V2 %s glass=%u water=%u submerged=%d\\n",
                scene->getDevice()->node.worker?"worker":"master",glass,water,int(underwater));
    }
    totalInstances=mgpu::materialElements(totalInstances,mgpuEmitters.size());
    ''' + anchor)
    text = once(text, 'activeInstancesBufferMaterials.Get()->Unmap(0, nullptr);',
                '''if (!mgpuEmitters.empty())
        std::memcpy(current,mgpuEmitters.data(),mgpuEmitters.size()*sizeof(RT64_MATERIAL));
    activeInstancesBufferMaterials.Get()->Unmap(0, nullptr);''')
    return once(text, 'srvDesc.Buffer.StructureByteStride = sizeof(RT64_MATERIAL);',
                '''srvDesc.Buffer.NumElements = mgpu::materialElements(srvDesc.Buffer.NumElements,mgpuEmitters.size());
        srvDesc.Buffer.StructureByteStride = sizeof(RT64_MATERIAL);''')


def view_cpp(text):
    text = emitter_table(text)
    # Primary and material camera rays must see the same exit when the
    # camera starts inside a refractor. Leave opaque culling unchanged.
    anchor = 'renderInstance.material.diffuseTexIndex = getTextureIndex(instance->getDiffuseTexture());'
    text = once(text, anchor, '''if (mgpu::config().materialPT && renderInstance.material.refractionFactor>0.f)
                renderInstance.flags = D3D12_RAYTRACING_INSTANCE_FLAG_TRIANGLE_CULL_DISABLE;
            ''' + anchor)
    text = once(text, 'DirectX::XMFLOAT2 TexelSize;', '''DirectX::XMFLOAT2 TexelSize;
    uint32_t materialPT;
    uint32_t reserved[3];''')
    text = once(text, 'FilterCB cb;', '''FilterCB cb{};
    cb.materialPT = mgpu::config().materialPT ? 1u : 0u;''')
    bvh = 'srvDesc.RaytracingAccelerationStructure.Location = topLevelASBuffers.result.Get()->GetGPUVirtualAddress();'
    text = once(text, bvh, bvh + '''
            if (mgpu::config().auditDevices && mgpu::experiment().hostFrame)
                mgpu::experiment().devices.bvh(mgpu::experiment().hostFrame, scene->getDevice()->getD3D12Device(),
                    descriptorHeap, HEAP_INDEX(SceneBVH), handle, srvDesc, topLevelASBuffers.result.Get());''')
    text = once(text, 'XMMATRIX upper3x3 = current->objectToWorld;',
                'XMMATRIX upper3x3 = inst.transform;')
    text = once(text, 'this->fovRadians = fovRadians;', '''this->fovRadians = fovRadians;
    if (mgpu::config().pose && scene->getDevice()->node.worker)
        mgpu::experiment().set_camera(viewMatrix.m[1][2], viewMatrix.m[2][2], fovRadians);''')
    text = once(text, 'auto d3d12RenderTarget = scene->getDevice()->getD3D12RenderTarget();',
                'if (node.worker && rtInstances.empty()) throw std::runtime_error("Worker requires a DXR scene");')
    text = once(text, 'drawInstances(rasterBgInstances, (UINT)(rtInstances.size()), true);',
                'if (!node.worker) drawInstances(rasterBgInstances, (UINT)(rtInstances.size()), true);')
    for name in ('rtViewDirection', 'rtShadingPosition'):
        prefix = name + ' = scene->getDevice()->allocateResource(D3D12_HEAP_TYPE_DEFAULT, &resDesc, '
        text = once(text, prefix + 'D3D12_RESOURCE_STATE_PIXEL_SHADER_RESOURCE',
                    prefix + 'D3D12_RESOURCE_STATE_UNORDERED_ACCESS')
    # Both depths are bound as UAVs during history reprojection.
    for a, b in [('PIXEL_SHADER_RESOURCE', 'UNORDERED_ACCESS'), ('UNORDERED_ACCESS', 'PIXEL_SHADER_RESOURCE')]:
        depth = ('CD3DX12_RESOURCE_BARRIER::Transition(rtDepth[rtSwap ? 1 : 0].Get(), '
                 f'D3D12_RESOURCE_STATE_{a}, D3D12_RESOURCE_STATE_{b})')
        text = once(text, depth, depth + ',\n            ' + depth.replace('1 : 0', '0 : 1'))
    barrier = 'CD3DX12_RESOURCE_BARRIER::UAV(rtNormal[rtSwap ? 1 : 0].Get()),'
    text = once(text, barrier, barrier + '\n                CD3DX12_RESOURCE_BARRIER::UAV(rtFlow.Get()),'
                '\n                CD3DX12_RESOURCE_BARRIER::UAV(rtDepth[rtSwap ? 1 : 0].Get()),')
    # Global UAV barriers cover shared gHit* scratch, including reflection iterations.
    for resource in ('rtIndirectLightAccum[rtSwap ? 1 : 0].Get()', 'rtRefraction.Get()'):
        text = once(text, '= CD3DX12_RESOURCE_BARRIER::UAV(' + resource + ');',
                    '= CD3DX12_RESOURCE_BARRIER::UAV(nullptr);')
    start = text.index('CD3DX12_RESOURCE_BARRIER newInputBarriers[] = {')
    end = text.index('};', start)
    text = text[:start] + 'CD3DX12_RESOURCE_BARRIER newInputBarriers[] = { CD3DX12_RESOURCE_BARRIER::UAV(nullptr) ' + text[end:]
    start = text.index('bool denoiseGI =')
    end = text.index('// Compose the output buffer.', start)
    gi = text[start:end]
    pixel = 'D3D12_RESOURCE_STATE_PIXEL_SHADER_RESOURCE'
    compute = 'D3D12_RESOURCE_STATE_NON_PIXEL_SHADER_RESOURCE'
    gi = once(gi, 'COPY_DEST, ' + pixel, f'COPY_DEST, denoiseGI ? {compute} : {pixel}')
    gi = once(gi, 'Get(), ' + pixel, 'Get(), ' + compute)
    gi = once(gi, 'UNORDERED_ACCESS, ' + pixel, f'UNORDERED_ACCESS, i == 4 ? {pixel} : {compute}')
    copy = 'd3dCommandList->CopyResource(dest, source);'
    gi = once(gi, copy, '''if (cfg.auditFilter && experiment.measuring())
                experiment.filterAudit.begin(node.device,experiment.serial(),cfg.dual,source,
                    rtIndirectLightAccum[rtSwap ? 0 : 1].Get(),dest,
                    rtFilteredIndirectLight[0].Get(),rtFilteredIndirectLight[1].Get());
            ''' + copy)
    bind = 'd3dCommandList->SetDescriptorHeaps(1, &indirectFilterHeaps[i % 2]);'
    gi = once(gi, bind, '''auto* filterHeap = indirectFilterHeaps[i % 2];
                const auto filterStart = filterHeap->GetGPUDescriptorHandleForHeapStart();
                d3dCommandList->SetDescriptorHeaps(1, &filterHeap);''')
    gi = once(gi, 'indirectFilterHeaps[i % 2]->GetGPUDescriptorHandleForHeapStart()', 'filterStart')
    launch = 'd3dCommandList->Dispatch(dispatchX, dispatchY, 1);'
    gi = once(gi, launch, '''if (cfg.auditFilter && experiment.measuring())
                    experiment.filterAudit.dispatch(filterHeap,filterStart,dispatchX,dispatchY);
                ''' + launch)
    text = text[:start] + gi + text[end:]
    # Record the resources and slots actually used when writing each descriptor.
    for suffix, image, audit in (
        ('CreateShaderResourceView', 'rtFilteredIndirectLight[1].Get()', 'composition'),
        ('CreateShaderResourceView', 'rtFilteredIndirectLight[i ? 1 : 0].Get()', 'input'),
        ('CreateUnorderedAccessView', 'rtFilteredIndirectLight[i ? 0 : 1].Get()', 'output'),
    ):
        prefix = 'scene->getDevice()->getD3D12Device()->' + suffix + '(' + image + ','
        args = ('composition(scene->getDevice()->getD3D12Device(),composeHeap,handle,' + image + ')'
                if audit=='composition' else
                'descriptor(scene->getDevice()->getD3D12Device(),i,indirectFilterHeaps[i],handle,' +
                image + ',' + ('true' if audit=='output' else 'false') + ')')
        text = once(text, prefix, '''if (mgpu::config().auditFilter && mgpu::experiment().measuring() &&
                !scene->getDevice()->node.worker)
                mgpu::experiment().filterAudit.''' + args + ';\n            ' + prefix)
    text = wrap(text, 'topLevelASGenerator.Generate(', 'Tlas', 'scene->getDevice()')
    # Live views already allocate native buffers in the constructor. Bilinear
    # ignores upscaler settings. Keep the requested values for a later mode
    # change, and never clear a pending resize or resolution-scale change.
    for setting in ('upscalerQuality', 'upscalerResolutionOverride'):
        text = once(text, f'{setting} = v;\n\t\trtRecreateBuffers = true;',
                    f'''{setting} = v;
        if (!mgpu::config().live || rtUpscaleMode != UpscaleMode::Bilinear || rtUpscaleActive)
            rtRecreateBuffers = true;''')
    text = once(text, 'if (rtRecreateBuffers) {\n\t\tcreateOutputBuffers();',
                '''if (rtRecreateBuffers) {
        auto& cpu = scene->getDevice()->node.cpu;
        cpu.measure(cpu.output, [&]{ createOutputBuffers(); });''')
    for call,field in [('createTopLevelAS(rtInstances);','tlas'),
                       ('createInstanceTransformsBuffer();','instances'),
                       ('createInstanceMaterialsBuffer();','instances'),
                       ('createShaderResourceHeap();','heap'),
                       ('createShaderBindingTable();','sbt'),
                       ('updateInstanceTransformsBuffer();','instances'),
                       ('updateInstanceMaterialsBuffer();','instances')]:
        text = once(text, call, '{ auto& cpu = scene->getDevice()->node.cpu; '
                    f'cpu.measure(cpu.{field}, [&]{{ {call} }}); }}')
    text = once(text, 'dlss = new DLSS(scene->getDevice());', '''const auto& bench = mgpu::config();
    if (bench.active) {
        rtSkipReprojection = true;\n        globalParamsBufferData.diSamples = bench.di;
        globalParamsBufferData.giSamples = bench.gi;
        denoiserEnabled = bench.denoise && !scene->getDevice()->node.worker;
        maxReflections = bench.reflections;
    }
    dlss = scene->getDevice()->node.worker ? nullptr : new DLSS(scene->getDevice());''')
    for api in ('FSR', 'XeSS'):
        text = once(text, f'new {api}(scene->getDevice());',
                    f'scene->getDevice()->node.worker ? nullptr : new {api}(scene->getDevice());')
    for name in ('dlss','xess','fsr'):
        text = text.replace(f'return {name}->', f'return {name} && {name}->')
    text = once(text, 'RT64_LOG_PRINTF("Started view render");', '''RT64_LOG_PRINTF("Started view render");
    auto& node = scene->getDevice()->node;
    auto& experiment = mgpu::experiment();
    const auto& cfg = mgpu::config();
    const auto& split = experiment.plan;
    if (cfg.host && experiment.hostFrame) globalParamsBufferData.frameCount = experiment.hostFrame;
    if (experiment.measuring() && ((!cfg.host && globalParamsBufferData.frameCount + 1 != experiment.serial()) ||
                       rtWidth != cfg.width || rtHeight != cfg.height))
        throw std::runtime_error("Frame or internal resolution mismatch");''')
    text = once(text, '\t\tupdateGlobalParamsBuffer();', '''        globalParamsBufferData.mgpuWorkerRows = split.worker_rows;
        globalParamsBufferData.mgpuBounces = cfg.active ? cfg.bounces : 0u;
        globalParamsBufferData.mgpuGlossy = cfg.glossy ? 1u : 0u;
        globalParamsBufferData.mgpuMaterialPT = cfg.materialPT ? (1u | mgpuMediumFlags | (cfg.mediumDebug?8u:0u)) : 0u;
        globalParamsBufferData.mgpuEmitterStart = static_cast<unsigned>(rtInstances.size()+rasterBgInstances.size()+rasterFgInstances.size());
        globalParamsBufferData.mgpuEmitterCount = static_cast<unsigned>(mgpuEmitters.size());
        experiment.materialFrame(node,globalParamsBufferData.mgpuEmitterStart,mgpuEmitters);
        globalParamsBufferData.mgpuAuditPrimary = experiment.audit_primary() ? 1u : 0u;
        globalParamsBufferData.mgpuBatchHistory = cfg.batchHistory ? 1u : 0u;
        globalParamsBufferData.mgpuStripeRows = split.stripe_rows;
        globalParamsBufferData.mgpuIsWorker = node.worker ? 1u : 0u;
        globalParamsBufferData.mgpuRowOffset = split.worker_rows ? split.global_y(0, node.worker) : 0u;
        if (cfg.live && (node.worker || experiment.resetHistory || !perspectiveCanReproject))
            rtSkipReprojection = true;
        // Diagnostic control only. Keep the host pose and submitted geometry
        // intact, replacing the view in this draw's shader constants only.
        const bool horizontal = cfg.levelCamera && experiment.hostFrame >= 8u * cfg.captureStart;
        const auto hostView = globalParamsBufferData.view;
        if (horizontal) {
            if (experiment.hostFrame == 8u * cfg.captureStart && !experiment.resetHistory)
                throw std::runtime_error("Horizontal control must begin at a history reset");
            auto inverseView = XMMatrixInverse(nullptr, hostView);
            auto forwardXZ = XMVectorSet(-XMVectorGetX(inverseView.r[2]), 0.0f,
                                         -XMVectorGetZ(inverseView.r[2]), 0.0f);
            if (!(XMVectorGetX(XMVector3LengthSq(forwardXZ)) > 1e-8f))
                throw std::runtime_error("Camera has no horizontal heading");
            globalParamsBufferData.view = XMMatrixLookToRH(inverseView.r[3], forwardXZ,
                                                           XMVectorSet(0.f, 1.f, 0.f, 0.f));
        }
        updateGlobalParamsBuffer();
        if (horizontal) globalParamsBufferData.view = hostView;
        if (cfg.auditCamera) {
            experiment.camera(node.worker, getViewPosition(), getViewDirection(), fovRadians,
                              rtInstances.size(), rasterBgInstances.size(), rasterFgInstances.size(),
                              globalParamsBufferData.skyPlaneTexIndex);
        }
        if (cfg.dual && !cfg.splitGI && globalParamsBufferData.diReproject)
            throw std::runtime_error("DI reprojection is incompatible with split mode");
        if (cfg.splitGI && (!cfg.live || node.worker) && globalParamsBufferData.giReproject)
            throw std::runtime_error("GI reprojection is incompatible with split mode");''')
    # Keep the original table ordering. The source copy left instance IDs
    # in COPY_SOURCE during DI/GI access even though they are bound as UAVs.
    start = text.index('// Transition the instance ID buffer back')
    end = text.index('// Dispatch rays for refraction.', start)
    barrier = text[start:end]
    text = text[:start] + text[end:]
    text = once(text, '// Dispatch rays for direct light.', barrier + '''// Dispatch rays for direct light.
        auto splitTarget = cfg.splitGI ? rtIndirectLightAccum[rtSwap ? 1 : 0].Get()
                                       : rtDirectLightAccum[rtSwap ? 1 : 0].Get();
        const UINT assigned = node.worker ? split.worker_rows : split.master_rows;
        if (node.worker && !cfg.packed && experiment.serial() > 2)
            mgpu::transition(d3dCommandList, splitTarget, D3D12_RESOURCE_STATE_COMMON,
                             D3D12_RESOURCE_STATE_UNORDERED_ACCESS);
        if (!node.worker || !cfg.splitGI) {
            if (cfg.dual && !cfg.splitGI) desc.Height = assigned;''')
    text = once(text, '// Bind pipeline and dispatch primary rays.', '''// A GI-only worker reads the current pixel, without reprojection.
        if (node.worker && cfg.localPrimary) desc.Height = split.worker_rows;
        if (node.worker) experiment.workerPrimaryRows = desc.Height;
        if (cfg.auditDevices && experiment.hostFrame)
            experiment.devices.dispatch(experiment.hostFrame, node.worker, scene->getDevice(), rtInstances,
                topLevelASBuffers, descriptorHeap, samplerHeap, sbtStorage.Get(), desc);
        // Bind pipeline and dispatch primary rays.''')
    # GI needs the original instance ID UAV, never the first-bounce copy.
    # The global UAV barrier before GI covers these writes in the cropped path.
    text = once(text, '// Barriers for shading buffers before dispatching secondary rays.',
                '''experiment.capture_primary(node, d3dCommandList, rtInstanceId.Get(),
            rtDepth[rtSwap ? 1 : 0].Get(), rtShadingNormal.Get(), rtShadingPosition.Get());
        if (!node.worker || !cfg.localPrimary) {
        // Barriers for shading buffers before dispatching secondary rays.''')
    text = once(text, '// Dispatch rays for direct light.', '}\n        // Dispatch rays for direct light.')
    passes = iter(['Primary','Direct','Indirect','Refract','Reflect'])
    def inject(match):
        name = next(passes)
        indent = match[1]
        return (indent + 'node.timer.begin(d3dCommandList, mgpu::' + name + ');\n' +
                match[0] + '\n' + indent + 'node.timer.end(d3dCommandList);')
    text, count = re.subn(r'^(\s*?)d3dCommandList->DispatchRays\(&desc\);', inject, text, flags=re.M)
    if count != 5:
        raise ValueError("Unexpected DispatchRays sequence")
    text = once(text, '// Dispatch rays for indirect light.', '''}
        D3D12_DISPATCH_RAYS_DESC historyDesc{};
        if (!node.worker || cfg.splitGI) {
            // Primary and indirect any-hit both write the same scratch UAVs.
            const auto scratch = CD3DX12_RESOURCE_BARRIER::UAV(nullptr);
            d3dCommandList->ResourceBarrier(1, &scratch);
            const UINT tailRows = node.worker ? experiment.tail_rows() : 0u;
            desc.Height = cfg.dual && cfg.splitGI ? assigned - tailRows : rtHeight;
        // Dispatch rays for indirect light.''')
    text = once(text, '// Wait until indirect light is done before dispatching reflection or refraction rays.', '''
            historyDesc = desc;
            if (tailRows) {
                experiment.stage_prefix(d3dCommandList, splitTarget);
                scene->getDevice()->continueAfterSubmit();
                experiment.submit_prefix();
                d3dCommandList->SetPipelineState1(scene->getDevice()->getD3D12RtStateObject());
                d3dCommandList->SetDescriptorHeaps(static_cast<UINT>(heaps.size()), heaps.data());
                d3dCommandList->ResourceBarrier(1, &scratch);
                desc.Height = tailRows;
                node.timer.begin(d3dCommandList, mgpu::Indirect);
                d3dCommandList->DispatchRays(&desc);
                node.timer.end(d3dCommandList);
            }
            if (node.worker) node.timer.ready(d3dCommandList);
        }
        desc.Height = rtHeight;
        if (node.worker) {
            experiment.export_light(d3dCommandList, splitTarget);
            for (D3D12_RESOURCE_BARRIER& b : preDispatchBarriers)
                std::swap(b.Transition.StateBefore, b.Transition.StateAfter);
            d3dCommandList->ResourceBarrier(_countof(preDispatchBarriers), preDispatchBarriers);
            rtSwap = !rtSwap;
            rtSkipReprojection = false;
            rtFirstInstanceIdReadbackUpdated = false;
            ++globalParamsBufferData.frameCount;
            return;
        }

        // Wait until indirect light is done before dispatching reflection or refraction rays.''')
    # Primary initializes reflection/refraction to zero. Material PT already
    # includes both; keep the RT64 output transitions outside this branch.
    text = once(text, '// Dispatch rays for refraction.', '''if (!cfg.materialPT) {
        // Dispatch rays for refraction.''')
    text = once(text, '// Copy direct light raw buffer to the first direct filtered buffer.', '''}
        node.timer.ready(d3dCommandList);
        if (cfg.dual && experiment.measuring()) {
            scene->getDevice()->continueAfterSubmit();
            experiment.merge(d3dCommandList, splitTarget, rtFirstInstanceId.Get());
            if (cfg.live && globalParamsBufferData.giReproject) {
                experiment.capture_history(d3dCommandList, splitTarget,
                    rtIndirectLightAccum[rtSwap ? 0 : 1].Get(), rtFlow.Get());
                historyDesc.Height = rtHeight;
                if (cfg.mode == "sample") historyDesc.Depth = 2;
                d3dCommandList->SetPipelineState1(scene->getDevice()->getD3D12RtStateObject());
                d3dCommandList->SetDescriptorHeaps(static_cast<UINT>(heaps.size()), heaps.data());
                auto fence = CD3DX12_RESOURCE_BARRIER::UAV(nullptr);
                d3dCommandList->ResourceBarrier(1, &fence);
                d3dCommandList->DispatchRays(&historyDesc);
                d3dCommandList->ResourceBarrier(1, &fence);
                experiment.resolved = true;
            }
            resetScissor();
            resetViewport();
        }
        if (cfg.live && experiment.measuring() && globalParamsBufferData.giReproject)
            experiment.reprojected = true;
        experiment.capture_light(d3dCommandList, splitTarget);
        node.timer.begin(d3dCommandList, mgpu::Post);
        // Copy direct light raw buffer to the first direct filtered buffer.''')
    text = once(text, '// Compose the output buffer.', '''if (cfg.live && experiment.measuring() && denoiseGI) experiment.filtered = true;
        if (cfg.auditFilter && experiment.measuring())
            experiment.finish_filter(d3dCommandList,rtFilteredIndirectLight[1].Get());
        // Compose the output buffer.''')
    text = once(text, '// Draw the foreground to the screen.', '''if (!rtInstances.empty()) node.timer.end(d3dCommandList);
    // Draw the foreground to the screen.''')
    return text


def mesh_header(text):
    text = once(text, '#include "rt64_common.h"', '#include "rt64_common.h"\n#include "material_emitters.h"')
    return once(text,'Mesh(Device *device, int flags);',
                'mgpu::EmitterMesh emitterMesh;\n\t\tMesh(Device *device, int flags);')


def mesh_cpp(text):
    text = once(text, 'this->device = device;', '''this->device = device;
    if (mgpu::config().auditSlots) mgpu::experiment().devices.slots.create(this,true,device->node.worker);''')
    text = once(text, 'RT64::Mesh::~Mesh() {', '''RT64::Mesh::~Mesh() {
    if (mgpu::config().auditSlots) mgpu::experiment().devices.slots.retire(this,true);''')
    text = once(text, 'mesh->updateBottomLevelAS();', '''mesh->updateBottomLevelAS();
    if (mgpu::config().materialPT && mesh->getBottomLevelASResult())
        mesh->emitterMesh.update(vertexArray,vertexCount,vertexStride,indexArray,indexCount);
    if (mgpu::config().auditSlots) mgpu::experiment().devices.slots.upload(mesh);''')
    return wrap(text, 'bottomLevelAS.Generate(', 'Blas', 'device')


def instance_cpp(text):
    text = once(text, '#include "rt64_scene.h"', '#include "rt64_scene.h"\n#include "rt64_device.h"')
    text = once(text, 'scene->addInstance(this);', '''scene->addInstance(this);
    if (mgpu::config().auditSlots)
        mgpu::experiment().devices.slots.create(this,false,scene->getDevice()->node.worker);''')
    return once(text, 'scene->removeInstance(this);', '''if (mgpu::config().auditSlots)
        mgpu::experiment().devices.slots.retire(this,false);
    scene->removeInstance(this);''')


def sample_cpp(text):
    text = once(text, '#include "rt64.h"', '''#include "../rt64lib/private/runtime.h"
#include "rt64.h"''')
    text = text.replace('\tMessageBox(hWnd, message,', '''    if (mgpu::config().active) {
        fprintf(stderr, "%s\\n", message);
        return;
    }
    MessageBox(hWnd, message,''')
    text = once(text, 'struct {\n\tRT64_LIBRARY lib;', 'struct SampleState {\n\tRT64_LIBRARY lib;')
    text = text.replace('RT64_INSTANCE_DESC instDesc;', 'RT64_INSTANCE_DESC instDesc{};')
    start = text.index('// FIXME: Measure')
    end = text.index('RT64.lib.DrawDevice(RT64.device, 1, DeltaTimeMs);', start)
    end += len('RT64.lib.DrawDevice(RT64.device, 1, DeltaTimeMs);')
    draw = text[start:end].replace('// FIXME: Measure the delta time correctly.', '''
    const auto& cfg = mgpu::config();
    if (cfg.active && cfg.motion)
        RT64.viewMatrix.m[3][0] = 1.5f * sinf(float(frame % 240u) * float(M_PI / 120.0));
    if (cfg.active && (cfg.sweep || cfg.swing)) {
        // Keep the eye at (x,2,10). Pitch continuously, with a cut every
        // 125 frames. Both devices use the frame number, never wall time.
        const unsigned k = frame % 250u;
        const float phase = float(k) * float(M_PI / 125.0);
        const float swingPhase = float(frame % 200u) * float(M_PI / 100.0);
        const float pitch = cfg.swing
            ? 0.05f * cosf(2.f * swingPhase) + (frame % 200u < 100u ? 0.10f : -0.045f)
            : 0.085f * sinf(phase) + (k < 125u ? 0.065f : -0.065f);
        const float c = cosf(pitch), s = sinf(pitch);
        auto& m = RT64.viewMatrix.m;
        m[1][1] = c; m[1][2] = s;
        m[2][1] = -s; m[2][2] = c;
        m[3][0] = cfg.swing ? 2.f * cosf(swingPhase) : 1.5f * sinf(phase);
        m[3][1] = -2.f * c + 10.f * s;
        m[3][2] = -2.f * s - 10.f * c;
    }''')
    draw = once(draw, '1000.0f, true);', '1000.0f, !cfg.active || frame != 0);')
    draw = draw.replace('RT64.device, 1, DeltaTimeMs', 'RT64.device, cfg.active ? 0 : 1, DeltaTimeMs')
    text = text[:start] + 'drawOne(0);' + text[end:]
    text = once(text, '} RT64;', '''};
static SampleState mainState{}, workerState{};
static SampleState* activeState = &mainState;
#define RT64 (*activeState)
static void drawOne(unsigned frame) {
''' + draw + '\n}')
    text = once(text, 'switch (message) {', '''if (mgpu::config().active) {
        if (message == WM_PAINT) { ValidateRect(hWnd, nullptr); return 0; }
        if (message == WM_RBUTTONDOWN || message == WM_KEYDOWN) return 0;
    }
    switch (message) {''')
    text = once(text, 'shaderFlags);', 'shaderFlags);\n    if (!RT64.shader) throw std::runtime_error(RT64.lib.GetLastError());')
    text = once(text, 'STBI_rgb_alpha);', 'STBI_rgb_alpha);\n    if (!texDesc.bytes) throw std::runtime_error(path);')
    text = text.replace('\treturn texture;', '    if (!texture) throw std::runtime_error(path);\n    return texture;')
    text = once(text, '"res/sphere.obj", NULL, true);', '''"res/sphere.obj", NULL, true);
    if (!loaded || shapes.empty()) throw std::runtime_error("Missing sphere.obj");''')
    text = once(text, '// Show a basic message', '''const auto& cfg = mgpu::config();
    if (cfg.active) {
        SetProcessDPIAware();
        if (!SetEnvironmentVariableA("SM64RT_ROLE", "master")) return 2;
    }
    // Show a basic message''')
    text = once(text, 'Width = 1280;', 'Width = cfg.width;')
    text = once(text, 'Height = 720;', 'Height = cfg.height;')
    text = once(text, 'dwStyle = WS_OVERLAPPEDWINDOW | WS_VISIBLE;',
                'dwStyle = (cfg.active ? WS_POPUP : WS_OVERLAPPEDWINDOW) | WS_VISIBLE;')
    text = once(text, 'if (!createRT64(hwnd))', 'if (!hwnd || !createRT64(hwnd))')
    text = once(text, 'int main(int argc, char *argv[]) {\n\tconst auto& cfg', 'int runSample() {\n\tconst auto& cfg')
    text = once(text, 'int runSample() {', '''int runSample();
int main(int, char**) {
    try { return runSample(); }
    catch (const std::exception& e) { fprintf(stderr, "%s\\n", e.what()); return 3; }
}
int runSample() {''')
    return once(text, '// Window message loop.', '''if (cfg.active) {
        HWND hidden = nullptr;
        if (cfg.dual) {
            hidden = CreateWindowA("STATIC", "RT64 worker", WS_POPUP, 0, 0, Width, Height,
                                   nullptr, nullptr, wc.hInstance, nullptr);
            activeState = &workerState;
            if (!hidden || !SetEnvironmentVariableA("SM64RT_ROLE", "worker") || !createRT64(hidden))
                return 2;
            setupRT64Scene();
            activeState = &mainState;
            if (!SetEnvironmentVariableA("SM64RT_ROLE", "master")) return 2;
        }
        for (unsigned frame = 0; frame < cfg.frames; ++frame) {
            MSG event{};
            while (PeekMessage(&event, nullptr, 0, 0, PM_REMOVE)) {
                if (event.message == WM_QUIT) return 4;
                TranslateMessage(&event);
                DispatchMessage(&event);
            }
            if (cfg.dual) {
                activeState = &workerState;
                drawOne(frame);
            }
            activeState = &mainState;
            drawOne(frame);
        }
        destroyRT64();
        if (cfg.dual) {
            activeState = &workerState;
            destroyRT64();
            DestroyWindow(hidden);
        }
        DestroyWindow(hwnd);
        return 0;
    }
    // Window message loop.''')


def apply(src):
    src = Path(src)
    if src.resolve().is_relative_to((HERE.parent / "sm64rt-legacy-renderer").resolve()):
        raise ValueError("Refusing to edit the locked source checkout")
    private = src / 'rt64lib/private'
    helpers = src / 'rt64lib/contrib/nv_helpers_dx12'
    patch_shaders.apply(src)
    for path, transform in (
        (helpers / 'TopLevelASGenerator.h', tlas_header),
        (helpers / 'TopLevelASGenerator.cpp', tlas_cpp),
        (private / 'rt64_device.h', device_header),
        (private / 'rt64_device.cpp', device_cpp),
        (private / 'rt64_view.cpp', view_cpp),
        (private / 'rt64_mesh.h', mesh_header),
        (private / 'rt64_mesh.cpp', mesh_cpp),
        (private / 'rt64_instance.cpp', instance_cpp),
        (private / 'rt64_texture.cpp', texture_cpp),
        (private / 'rt64_mipmaps.cpp', texture_cpp),
        (src / 'sample/main.cpp', sample_cpp),
    ):
        path.write_text(transform(path.read_text(encoding='utf-8')), encoding='utf-8', newline='\n')
    for folder, dest in [(HERE, private), (HERE.parent / 'mgpu_pt_core', private / 'mgpu_pt_core')]:
        dest.mkdir(exist_ok=True)
        for header in folder.glob('*.h'):
            shutil.copyfile(header, dest / header.name)

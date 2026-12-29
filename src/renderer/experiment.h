#pragma once
#include "capture.h"
#include "device_audit.h"
#include "filter_audit.h"
#include "health_trace.h"
#include "mgpu_pt_core/frame_partition.h"
#include "mgpu_pt_core/transfer.h"

namespace mgpu {
// QPC times on the single host submission thread. Substages of update
// and setup are diagnostic and must not be added to their parent times.
struct CpuDraw {
    uint64_t draw = 0, update = 0, record = 0, execute = 0;
    uint64_t tlas = 0, instances = 0, heap = 0, sbt = 0, rtpso = 0;
    uint64_t output = 0;
    void begin(bool enabled) {
        *this = {};
        if (enabled) draw = qpc();
    }
    template<class F> void measure(uint64_t& elapsed, F&& call) {
        if (!draw) { call(); return; }
        const auto start = qpc();
        call();
        elapsed += qpc() - start;
    }
    void write(std::ostream& out, uint64_t end) const {
        if (!draw) { out << ",0,0,0,0,0,0,0,0,0,0"; return; }
        if (!(draw <= update && update <= record && record <= execute && execute <= end))
            throw std::runtime_error("Missing or unordered host draw markers");
        const double tick = 1000. / double(qpc_hz());
        for (auto value : {update-draw,record-update,execute-record,end-execute,
                           tlas,instances,heap,sbt,rtpso,output}) out << ',' << double(value)*tick;
    }
};

// A single Sample owns two RT64 devices. Both are driven from the same
// message-loop thread. No per-process state is used by normal non-benchmark runs.
struct Node {
    bool worker = false;
    bool materialAnnounced = false;
    bool emitterAnnounced = false;
    ID3D12Device* device = nullptr;
    ID3D12CommandQueue* queue = nullptr;
    ID3D12Resource* exported = nullptr;
    Timer timer;
    Converter converter;
    CpuDraw cpu;
};

class Experiment {
    static FramePartitionPolicy partitionPolicy(const Config& settings) {
        using Mode = FramePartitionMode;
        if (!settings.dual) return {Mode::Single};
        if (settings.mode == "sample") return {Mode::Sample};
        if (settings.mode == "stripe") return {Mode::Stripe, settings.stripe};
        if (settings.mode == "dynamic") return {Mode::Dynamic};
        if (settings.mode == "adaptive")
            return {settings.captureSplits.empty() ? Mode::Adaptive : Mode::Replay};
        return {settings.mode == "bottom" ? Mode::Bottom : Mode::Top, settings.split};
    }
    const Config& cfg = config();
    std::unique_ptr<Transfer> transfer;
    FramePartitioner partitioner{partitionPolicy(cfg), cfg.wide, cfg.pose, cfg.bounces,
                                 cfg.gi, cfg.fastRebalance};
    PartitionView partitionView{};
    unsigned tail = 0;
    Node* master = nullptr;
    Node* worker = nullptr;
    std::vector<Row> rows;
    uint64_t completedFrames = 0;
    std::ofstream trace;
    std::ofstream cameraTrace;
    std::vector<unsigned char> workerEmitters;
    uint64_t emitterSerial = 0;
    size_t emitterBase = 0;
    HealthTrace health;
    Capture color, rawLight, importedAudit, hitAudit;
    Capture workerPrefix, workerLast;
    PrimaryCapture masterPrimary, workerPrimary;
    Capture masterPosition, workerPosition;
    Capture historyBatch, historyPrev, historyFlow;
    Capture filteredLight;
    uint64_t historySerial = 0;
    uint64_t start = 0, previous = 0, lastActiveEnd = 0;
    bool pending = false, merged = false;
    double ms(uint64_t a, uint64_t b) const {
        return b > a ? elapsed_ms(a, b, qpc_hz()) : 0.;
    }
public:
    Partition plan{};
    DeviceAudit devices;
    FilterAudit filterAudit;
    // Empty frames never advance the worker ping-pong or transfer serial.
    unsigned hostFrame = 0;
    bool measuring() const { return cfg.active && (!cfg.host || hostFrame != 0); }
    bool tracing() const { return trace.is_open(); }
    bool resetHistory = true;
    bool captureEntry = false;
    bool keepSplit = false;
    unsigned workerPrimaryRows = 0;
    bool resolved = false, reprojected = false, filtered = false;
    uint64_t serial() const { return completedFrames+1; }
    // Both devices traverse the same CPU snapshot. Compare the packed
    // primitive table only on capture frames, never in the timing path.
    template<class T>
    void materialFrame(Node& n,size_t base,const std::vector<T>& emitters) {
        if (!cfg.materialPT || !measuring() || (cfg.live && hostFrame<8)) return;
        if (!n.materialAnnounced || (!n.emitterAnnounced && !emitters.empty())) {
            std::fprintf(stderr,"SM64RT_MATERIAL_PT_V1 %s emitters=%zu\n",
                         n.worker ? "worker" : "master",emitters.size());
            n.materialAnnounced = true;
            n.emitterAnnounced = !emitters.empty();
        }
        if (!cfg.dual || !capture()) return;
        const auto bytes=emitters.size()*sizeof(T);
        if (n.worker) {
            workerEmitters.resize(bytes);
            if (bytes) std::memcpy(workerEmitters.data(),emitters.data(),bytes);
            emitterSerial=serial();
            emitterBase=base;
        } else {
            if (emitterSerial!=serial() || emitterBase!=base || workerEmitters.size()!=bytes ||
                (bytes && std::memcmp(workerEmitters.data(),emitters.data(),bytes)))
                throw std::runtime_error("Mismatched material PT emitter tables");
            emitterSerial=0;
        }
    }
    // Both views are submitted on the host thread. Skip preload and non-DXR frames.
    template<class Vector>
    void camera(bool isWorker, Vector eye, Vector direction, float verticalFov,
                size_t instances, size_t background, size_t foreground, int skyIndex) {
        if (!cfg.auditCamera || hostFrame < 8) return;
        if (!cameraTrace.is_open()) {
            cameraTrace.exceptions(std::ios::failbit | std::ios::badbit);
            cameraTrace.open(cfg.path + ".camera.csv");
            cameraTrace.precision(9);
            cameraTrace << "key,worker,x,y,z,dx,dy,dz,fov,instances,background,foreground,sky_index\n";
        }
        cameraTrace << hostFrame << ',' << int(isWorker) << ','
                    << eye.x << ',' << eye.y << ',' << eye.z << ','
                    << direction.x << ',' << direction.y << ',' << direction.z << ','
                    << verticalFov << ',' << instances << ',' << background << ',' << foreground << ','
                    << skyIndex << '\n';
        cameraTrace.flush();
    }
    bool capture() const {
        if (cfg.live) return cfg.capture && hostFrame >= 8 * cfg.captureStart &&
                             (hostFrame - 8 * cfg.captureStart) % (8 * cfg.capture) == 0;
        if (cfg.host) return cfg.capture && hostFrame == cfg.capture * 8;
        return cfg.capture && serial() > cfg.warmup && ((serial()-cfg.warmup) % cfg.capture == 0);
    }
    void diagnose() const {
        for (auto n : {master, worker}) {
            if (!n || !n->device) continue;
            const auto reason = n->device->GetDeviceRemovedReason();
            std::fprintf(stderr, "%s frame %llu device status %08lX\n",
                         n->worker ? "worker" : "master", serial(), (unsigned long)reason);
            ComPtr<ID3D12DeviceRemovedExtendedData> dred;
            if (SUCCEEDED(reason) || FAILED(n->device->QueryInterface(IID_PPV_ARGS(&dred)))) continue;
            D3D12_DRED_AUTO_BREADCRUMBS_OUTPUT trace{};
            if (SUCCEEDED(dred->GetAutoBreadcrumbsOutput(&trace))) {
                for (auto p = trace.pHeadAutoBreadcrumbNode; p; p = p->pNext) {
                    if (!p->pLastBreadcrumbValue || !p->pCommandHistory) continue;
                    auto pos = *p->pLastBreadcrumbValue;
                    std::fprintf(stderr, "DRED list %u/%u next op %u\n", pos, p->BreadcrumbCount,
                        pos < p->BreadcrumbCount ? unsigned(p->pCommandHistory[pos]) : 0u);
                }
            }
            D3D12_DRED_PAGE_FAULT_OUTPUT fault{};
            if (SUCCEEDED(dred->GetPageFaultAllocationOutput(&fault))) {
                std::fprintf(stderr, "DRED fault address %llx\n", fault.PageFaultVA);
                for (auto p : {fault.pHeadExistingAllocationNode, fault.pHeadRecentFreedAllocationNode})
                    for (; p; p = p->pNext)
                        std::fprintf(stderr, "allocation %u %ls\n", unsigned(p->AllocationType),
                                     p->ObjectNameW ? p->ObjectNameW : L"");
            }
        }
    }
    void attach(Node& n, bool isWorker, ID3D12Device* d, ID3D12CommandQueue* q, IDXGIAdapter1* adapter) {
        if (!cfg.active) return;
        n.worker = isWorker;
        n.device = d;
        n.queue = q;
        n.timer.init(d, q);
        if (cfg.auditHealth) health.attach(cfg,isWorker,adapter,d);
        if (!isWorker) {
            master = &n;
            if (!cfg.live) rows.reserve(cfg.frames);
            else if (!option("HOST_TRACE").empty()) {
                trace.exceptions(std::ios::failbit | std::ios::badbit);
                trace.open(cfg.path + ".live.csv");
                if (cfg.auditDevices) devices.open(cfg.path,cfg.auditSlots);
                if (cfg.auditFilter) filterAudit.open(cfg.path,cfg.width,cfg.height);
                trace << "serial,key,reset,temporal,resolve,filter,split_y,gi_ms,worker_gi_ms,copy_out_ms,copy_in_ms,merge_ms,blas_ms,worker_blas_ms,"
                         "master_ready_ms,worker_ready_ms,pose_cut,keep_split,worker_primary_rows,worker_primary_ms,"
                         "copy_segments,tail_rows,worker_gi_end_ms,export_begin_ms,early_export_ms,early_import_ms,direct_copy,"
                         "payload_bytes,pack_ms,round_gi,prior_gap_ms,submit_ms,present_ms,drain_ms,render_ms,"
                         "master_primary_ms,master_tlas_ms,worker_tlas_ms,di_ms,refraction_ms,reflection_ms,post_ms";
                for (auto side : {"master","worker"})
                    for (auto part : {"setup","update","record","execute","tlas","instances","heap","sbt","rtpso","output"})
                        trace << ',' << side << "_cpu_" << part << "_ms";
                trace << ",fast_rebalance,rate_recovered\n";
                trace << std::setprecision(10);
            }
            if (cfg.packed || cfg.mode == "sample") n.converter.init(d, cfg.width, cfg.height, false);
        } else {
            if (!master || !cfg.dual) throw std::runtime_error("Worker must follow master");
            worker = &n;
            if (cfg.packed) n.converter.init(d, cfg.width, cfg.height, true);
            transfer = std::make_unique<Transfer>(master->device, d, cfg.width, cfg.height,
                cfg.packed ? DXGI_FORMAT_R11G11B10_FLOAT : DXGI_FORMAT_R16G16B16A16_FLOAT, cfg.segments, cfg.stream,
                cfg.directCopy ? master->queue : nullptr, cfg.directCopy ? q : nullptr);
        }
    }
    void set_camera(double s, double c, double radians) {
        partitionView = {s, c, radians};
    }
    void begin(Node& n, UINT width, UINT height) {
        if (!cfg.active) return;
        if (cfg.host) {
            const auto key = number("SM64RT_HOST_FRAME", 0, 0, 10000000);
            if (pending && key != hostFrame) throw std::runtime_error("Host frame pair mismatch");
            hostFrame = key;
            if (cfg.live && (n.worker || !cfg.dual || !key)) {
                resolved = reprojected = filtered = false;
                resetHistory = !key || option("SM64RT_RESET") == "1";
                captureEntry = cfg.auditEntryHistory && key >= 8 && option("SM64RT_ENTRY_DRAW") == "1";
                keepSplit = resetHistory && key && cfg.dual && cfg.mode == "adaptive" &&
                            option("SM64RT_KEEP_SPLIT") == "1";
                if (resetHistory) partitioner.resetCamera(keepSplit);
            }
            if (!key) {
                if (n.worker || pending) throw std::runtime_error("Worker submitted outside demo");
                if (cfg.live) partitioner.idle();
                plan = {0, height, 0, {}};
                previous = 0;
                return;
            }
        }
        if (width != cfg.width || height != cfg.height)
            throw std::runtime_error("Window resized: restart this fixed-size test");
        if (n.cpu.draw) n.cpu.update = qpc();
        if (n.worker || !cfg.dual) {
            if (pending) throw std::runtime_error("Previous frame not consumed");
            start = n.cpu.draw ? n.cpu.update : qpc();
            workerPrimaryRows = 0;
            merged = false;
            std::optional<unsigned> replayRows;
            if (partitioner.mode() == FramePartitionMode::Replay)
                replayRows = cfg.captureSplits.at(serial()-1);
            plan = partitioner.begin(height, partitionView, replayRows);
            if (cfg.mode == "adaptive")
                tail = transfer->tail_rows(plan.worker_rows);
        } else if (!pending) throw std::runtime_error("Master has no matching worker frame");
    }
    unsigned tail_rows() const { return tail; }
    void audit_worker_output(Capture& target, ID3D12GraphicsCommandList* cmd,
                             ID3D12Resource* light, unsigned count) {
        if (!cfg.auditRows || !capture()) return;
        // The second dispatch reuses the first rows of the worker UAV.
        // Copy each dispatch before its data is overwritten or exported.
        const Partition crop{count,0,0,{{0,0,count}}};
        target.record(worker->device,cmd,light,D3D12_RESOURCE_STATE_UNORDERED_ACCESS,&crop);
    }
    void stage_prefix(ID3D12GraphicsCommandList* cmd, ID3D12Resource* light) {
        audit_worker_output(workerPrefix,cmd,light,plan.worker_rows-tail);
        // Copy to a separate resource before reusing the GI UAV for the tail.
        // The previous frame's exported fence protects staging texture reuse.
        auto* prefix = transfer->prefix_texture();
        transition(cmd, light, D3D12_RESOURCE_STATE_UNORDERED_ACCESS, D3D12_RESOURCE_STATE_COPY_SOURCE);
        transition(cmd, prefix, D3D12_RESOURCE_STATE_COMMON, D3D12_RESOURCE_STATE_COPY_DEST);
        auto dst = transfer_detail::subresource(prefix), src = transfer_detail::subresource(light);
        const D3D12_BOX box{0,0,0,cfg.width,plan.worker_rows-tail,1};
        cmd->CopyTextureRegion(&dst,0,0,0,&src,&box);
        transition(cmd, prefix, D3D12_RESOURCE_STATE_COPY_DEST, D3D12_RESOURCE_STATE_COMMON);
        transition(cmd, light, D3D12_RESOURCE_STATE_COPY_SOURCE, D3D12_RESOURCE_STATE_UNORDERED_ACCESS);
    }
    void submit_prefix() { transfer->prefix_ready(worker->queue, serial()); }
    // Keep CPU submission order identical for cropped and full-height
    // worker primary dispatches in the fixed-region live comparison.
    bool deferCopy() const { return cfg.localPrimary || (cfg.live && cfg.mode == "bottom"); }
    void export_light(ID3D12GraphicsCommandList* cmd, ID3D12Resource* light) {
        audit_worker_output(workerLast,cmd,light,tail ? tail : plan.worker_rows);
        if (cfg.packed) {
            worker->timer.begin(cmd, Pack);
            transition(cmd, light, D3D12_RESOURCE_STATE_UNORDERED_ACCESS, D3D12_RESOURCE_STATE_NON_PIXEL_SHADER_RESOURCE);
            worker->converter.bind(cmd, light);
            worker->converter.run(cmd, plan.worker_rows);
            worker->exported = worker->converter.finish(cmd, D3D12_RESOURCE_STATE_COMMON);
            transition(cmd, light, D3D12_RESOURCE_STATE_NON_PIXEL_SHADER_RESOURCE, D3D12_RESOURCE_STATE_UNORDERED_ACCESS);
            worker->timer.end(cmd);
        } else {
            transition(cmd, light, D3D12_RESOURCE_STATE_UNORDERED_ACCESS, D3D12_RESOURCE_STATE_COMMON);
            worker->exported = light;
        }
    }
    void send() {
        if (!worker || !worker->exported || pending) throw std::runtime_error("Invalid worker export");
        // For the cropped GI path, submit both ray tracing command lists
        // before spending CPU time recording the four COPY segments.
        if (!deferCopy())
            transfer->send(worker->queue, worker->exported, serial(), plan.worker_rows);
        pending = true;
    }
    // Called between lists, after submitting all independent work on the master.
    void merge(ID3D12GraphicsCommandList* cmd, ID3D12Resource* light, ID3D12Resource* firstHit) {
        if (!pending || merged) throw std::runtime_error("Missing or repeated import");
        if (deferCopy())
            transfer->send(worker->queue, worker->exported, serial(), plan.worker_rows);
        auto imported = transfer->receive(master->queue, serial());
        if ((cfg.auditImport || cfg.auditRows) && capture()) {
            importedAudit.record(master->device, cmd, imported, D3D12_RESOURCE_STATE_COMMON, &plan, true);
            if (cfg.auditImport)
                hitAudit.record(master->device, cmd, firstHit, D3D12_RESOURCE_STATE_COPY_DEST, &plan);
        }
        auto source = imported;
        master->timer.begin(cmd, Merge);
        if (cfg.packed || cfg.mode == "sample") {
            transition(cmd, imported, D3D12_RESOURCE_STATE_COMMON, D3D12_RESOURCE_STATE_NON_PIXEL_SHADER_RESOURCE);
            transition(cmd, light, D3D12_RESOURCE_STATE_UNORDERED_ACCESS, D3D12_RESOURCE_STATE_NON_PIXEL_SHADER_RESOURCE);
            transition(cmd, firstHit, D3D12_RESOURCE_STATE_COPY_DEST, D3D12_RESOURCE_STATE_NON_PIXEL_SHADER_RESOURCE);
            master->converter.bind(cmd, imported, light, firstHit);
            for (auto span : plan.worker_spans)
                master->converter.run(cmd, span.rows, span.packed_y, span.global_y);
            source = master->converter.finish(cmd, D3D12_RESOURCE_STATE_COPY_SOURCE);
            transition(cmd, firstHit, D3D12_RESOURCE_STATE_NON_PIXEL_SHADER_RESOURCE, D3D12_RESOURCE_STATE_COPY_DEST);
            transition(cmd, imported, D3D12_RESOURCE_STATE_NON_PIXEL_SHADER_RESOURCE, D3D12_RESOURCE_STATE_COMMON);
            transition(cmd, light, D3D12_RESOURCE_STATE_NON_PIXEL_SHADER_RESOURCE, D3D12_RESOURCE_STATE_COPY_DEST);
        } else {
            transition(cmd, imported, D3D12_RESOURCE_STATE_COMMON, D3D12_RESOURCE_STATE_COPY_SOURCE);
            transition(cmd, light, D3D12_RESOURCE_STATE_UNORDERED_ACCESS, D3D12_RESOURCE_STATE_COPY_DEST);
        }
        D3D12_TEXTURE_COPY_LOCATION from{}, to{};
        from.pResource = source;
        to.pResource = light;
        if (cfg.auditFilter) filterAudit.merge(master->device,serial(),imported,light,source);
        from.Type = to.Type = D3D12_TEXTURE_COPY_TYPE_SUBRESOURCE_INDEX;
        for (auto span : plan.worker_spans) {
            D3D12_BOX box{0, span.packed_y, 0, cfg.width, span.packed_y + span.rows, 1};
            cmd->CopyTextureRegion(&to, 0, span.global_y, 0, &from, &box);
        }
        transition(cmd, source, D3D12_RESOURCE_STATE_COPY_SOURCE, D3D12_RESOURCE_STATE_COMMON);
        transition(cmd, light, D3D12_RESOURCE_STATE_COPY_DEST, D3D12_RESOURCE_STATE_UNORDERED_ACCESS);
        master->timer.end(cmd);
        merged = true;
    }
    bool audit_primary() const { return (cfg.auditPrimary || cfg.auditRows) && capture(); }
    void capture_primary(Node& n, ID3D12GraphicsCommandList* cmd, ID3D12Resource* ids,
                         ID3D12Resource* depth, ID3D12Resource* normal, ID3D12Resource* position) {
        if (!audit_primary()) return;
        auto& dst = n.worker ? workerPrimary : masterPrimary;
        dst.record(n.device, cmd, serial(), cfg.localPrimary ? &plan : nullptr, ids, depth, normal);
        if (cfg.auditPositions) {
            auto& target = n.worker ? workerPosition : masterPosition;
            target.record(n.device, cmd, position, D3D12_RESOURCE_STATE_UNORDERED_ACCESS,
                          cfg.localPrimary ? &plan : nullptr);
        }
    }
    void capture_history(ID3D12GraphicsCommandList* cmd, ID3D12Resource* batch,
                         ID3D12Resource* prev, ID3D12Resource* flow) {
        if (!captureEntry && !(cfg.auditHistory && capture())) return;
        if (!merged || batch == prev || historySerial == serial())
            throw std::runtime_error("Invalid history input order or alias");
        constexpr auto state = D3D12_RESOURCE_STATE_UNORDERED_ACCESS;
        historyBatch.record(master->device, cmd, batch, state);
        historyPrev.record(master->device, cmd, prev, state);
        historyFlow.record(master->device, cmd, flow, state);
        historySerial = serial();
    }
    void capture_light(ID3D12GraphicsCommandList* cmd, ID3D12Resource* light) {
        if (captureEntry || capture())
            rawLight.record(master->device, cmd, light, D3D12_RESOURCE_STATE_UNORDERED_ACCESS);
    }
    void finish_filter(ID3D12GraphicsCommandList* cmd, ID3D12Resource* light) {
        filterAudit.finish(serial(),hostFrame,light);
        if (capture()) filteredLight.record(master->device,cmd,light,D3D12_RESOURCE_STATE_PIXEL_SHADER_RESOURCE);
    }
    void capture_frame(ID3D12GraphicsCommandList* cmd, ID3D12Resource* frame) {
        if (capture()) color.record(master->device, cmd, frame, D3D12_RESOURCE_STATE_RENDER_TARGET);
    }
    void release() {
        if (cfg.dual) {
            if (!merged) throw std::runtime_error("No split DXR pass on master");
            transfer->release(master->queue, serial());
        }
    }
    void collect(uint64_t beforePresent, uint64_t afterPresent, uint64_t completed) {
        Row r{};
        r.frame = ms(previous ? previous : start, completed);
        previous = completed;
        r.present = ms(beforePresent, afterPresent);
        r.wait = ms(afterPresent, completed);
        r.rows = plan.worker_rows;
        r.m = master->timer.collect();
        r.master = ms(start, r.m.ready);
        unsigned copySegments = 0;
        if (cfg.dual) {
            r.w = worker->timer.collect();
            const auto in = transfer->timing(serial(), true);
            const auto out = transfer->timing(serial(), false);
            if (cfg.live) {
                for (unsigned i=0; i<transfer_detail::max_segments; ++i) {
                    if (in.starts[i] && out.starts[i]) ++copySegments;
                }
            }
            r.worker = ms(start, in.end_qpc);
            r.copyOut = out.active_ms;
            r.copyIn = in.active_ms;
            const auto& pose = partitioner.pose();
            r.horizon = pose.horizon;
            r.predicted = pose.predicted;
            r.poseRows = pose.rows;
            r.cut = pose.cut;
            r.tail = tail;
            r.giEnd = ms(start, r.w.ready);
            r.copyStart = ms(start, out.begin_qpc);
            r.outBefore = out.before_ms(r.w.ready, qpc_hz());
            r.inBefore = in.before_ms(r.w.ready, qpc_hz());
            partitioner.finish({r.master, r.worker, r.m.ms[Indirect], r.w.ms[Indirect],
                                r.copyOut, double(cfg.width) * r.rows * 8});
            pending = false;
            worker->exported = nullptr;
        }
        if (captureEntry || capture()) {
            // Multiple entry draws can share the same logic tick.
            auto path = cfg.path + "-" + std::to_string(captureEntry ? hostFrame : cfg.live ? hostFrame/8 : serial()-1);
            if (!captureEntry) color.save(path);
            rawLight.save(path);
            if (cfg.auditFilter) filteredLight.save(path + "-filtered");
            if ((captureEntry || cfg.auditHistory) && reprojected) {
                if (!resolved || historySerial != serial()) throw std::runtime_error("Stale history capture");
                historyBatch.save(path + "-batch");
                historyPrev.save(path + "-prev");
                historyFlow.save(path + "-flow");
            }
            if (cfg.auditPrimary || cfg.auditRows) {
                masterPrimary.save(path + "-master", serial());
                workerPrimary.save(path + "-worker", serial());
            }
            if (cfg.auditRows) {
                if (cfg.auditPositions) {
                    masterPosition.save(path + "-master-position");
                    workerPosition.save(path + "-worker-position");
                }
                if (tail) workerPrefix.save(path + "-prefix");
                workerLast.save(path + "-last");
                importedAudit.save(path + "-import");
            }
            if (cfg.auditImport) {
                importedAudit.save(path + "-import");
                hitAudit.save(path + "-hits");
            }
        }
        if (cfg.auditHealth) health.record(serial(),hostFrame,start,beforePresent,afterPresent,completed,qpc_hz());
        ++completedFrames;
        if (trace.is_open()) {
            trace << completedFrames << ',' << hostFrame << ',' << resetHistory << ','
                  << reprojected << ',' << resolved << ',' << filtered << ',' << cfg.height-r.rows << ','
                  << r.m.ms[Indirect] << ',' << r.w.ms[Indirect] << ',' << r.copyOut << ',' << r.copyIn
                  << ',' << r.m.ms[Merge] << ',' << r.m.ms[Blas] << ',' << r.w.ms[Blas]
                  << ',' << r.master << ',' << r.worker << ',' << r.cut << ',' << keepSplit
                  << ',' << workerPrimaryRows << ',' << r.w.ms[Primary] << ',' << copySegments << ',' << r.tail
                  << ',' << r.giEnd << ',' << r.copyStart << ',' << r.outBefore << ',' << r.inBefore
                  << ',' << (transfer && transfer->on_render_queues())
                  << ',' << (transfer ? transfer->payload_bytes(r.rows) : 0) << ',' << r.w.ms[Pack]
                  << ',' << cfg.roundGI
                  << ',' << (lastActiveEnd ? ms(lastActiveEnd, start) : 0.)
                  << ',' << ms(start, beforePresent) << ',' << r.present << ',' << r.wait
                  << ',' << ms(start, completed) << ',' << r.m.ms[Primary] << ',' << r.m.ms[Tlas]
                  << ',' << r.w.ms[Tlas] << ',' << r.m.ms[Direct] << ',' << r.m.ms[Refract]
                  << ',' << r.m.ms[Reflect] << ',' << r.m.ms[Post];
            master->cpu.write(trace, beforePresent);
            // Worker submission includes the handoff until the master draw begins.
            if (worker) worker->cpu.write(trace, master->cpu.draw);
            else CpuDraw{}.write(trace, 0);
            trace << ',' << cfg.fastRebalance << ',' << partitioner.recovered() << std::endl;
            lastActiveEnd = completed;
        }
        if (!cfg.live && rows.size() < cfg.frames) {
            rows.push_back(r);
            if (rows.size() == cfg.frames) write_results(rows, cfg.path, cfg.mode, cfg.height);
        }
    }
    void close() {
        if (cfg.auditHealth) health.close();
        if (transfer) transfer->drain();
        transfer.reset();
        worker = master = nullptr;
    }
};
inline Experiment& experiment() {
    static Experiment instance;
    return instance;
}
}

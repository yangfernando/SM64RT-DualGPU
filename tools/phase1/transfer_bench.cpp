// Windows x64, C++17. See docs/transport.md for CLI and measurement boundaries.
#define NOMINMAX
#include "d3d_context.h"
#include "results.h"
#include <d3d12sdklayers.h>
#include <d3dcompiler.h>
#include <climits>
#include <dxgi1_6.h>
#include <algorithm>
#include <charconv>
#include <iomanip>
#include <iostream>
#include <memory>
#include <vector>

namespace bench {
using namespace mgpu::transfer_detail;
using mgpu::Transfer;
using namespace mgpu::d3d;

struct Options {
    unsigned master = UINT_MAX, worker = UINT_MAX, segments = 1;
    unsigned frames = 0, warmup = 10, delay_ms = 25;
    std::string mode = "verify", load = "all", selected = "all", format = "rgba16f";
    DXGI_FORMAT dxgi = DXGI_FORMAT_R16G16B16A16_FLOAT;
    bool list = false, debug = false;
};

Options parse(int argc, char** argv) {
    Options o;
    for (int i = 1; i < argc; ++i) {
        const std::string key = argv[i];
        if (key == "--list") { o.list = true; continue; }
        if (key == "--debug") { o.debug = true; continue; }
        if (++i == argc) throw std::invalid_argument("missing value for " + key);
        const std::string value = argv[i];
        auto n = [&](unsigned lo, unsigned hi) {
            unsigned v = 0;
            const auto end = value.data() + value.size();
            const auto res = std::from_chars(value.data(), end, v);
            if (res.ec != std::errc{} || res.ptr != end || v < lo || v > hi)
                throw std::invalid_argument("invalid value for " + key);
            return v;
        };
        if (key == "--master") o.master = n(0, 65535);
        else if (key == "--worker") o.worker = n(0, 65535);
        else if (key == "--frames") o.frames = n(1, 10000000);
        else if (key == "--warmup") o.warmup = n(0, 10000000);
        else if (key == "--delay-ms") o.delay_ms = n(0, 5000);
        else if (key == "--segments") o.segments = n(1, max_segments);
        else if (key == "--mode") o.mode = value;
        else if (key == "--case") o.selected = value;
        else if (key == "--load") o.load = value;
        else if (key == "--format") o.format = value;
        else throw std::invalid_argument("unknown option " + key);
    }
    if (o.format == "r11g11b10") o.dxgi = DXGI_FORMAT_R11G11B10_FLOAT;
    else if (o.format != "rgba16f") throw std::invalid_argument("expected rgba16f or r11g11b10");
    if (o.mode != "verify" && o.mode != "perf") throw std::invalid_argument("expected verify or perf");
    if (o.load != "all" && o.load != "idle" && o.load != "master" && o.load != "both")
        throw std::invalid_argument("expected all, idle, master or both");
    if (!o.frames) o.frames = o.mode == "verify" ? 12 : 100;
    if (o.mode == "verify" && (o.frames < 4 || (o.load != "idle" && o.load != "all")))
        throw std::invalid_argument("verify requires >=4 frames and idle load");
    return o;
}

struct Image {
    Layout layout;
    D3D12_RESOURCE_DESC desc;
    D3D12_PLACED_SUBRESOURCE_FOOTPRINT fp;
    std::uint64_t size;

    Image(ID3D12Device* d, Case c, const Options& o)
        : layout(c.width, c.height, pixel_size(o.dxgi), o.segments),
          desc(texture_desc(layout, o.dxgi)), fp(footprint(d, desc)),
          size(std::uint64_t(fp.Footprint.RowPitch) * c.height) {}

    ComPtr<ID3D12Resource> staging(ID3D12Device* d, bool upload) const {
        return local(d, buffer_desc(size),
                     upload ? D3D12_HEAP_TYPE_UPLOAD : D3D12_HEAP_TYPE_READBACK,
                     upload ? D3D12_RESOURCE_STATE_GENERIC_READ : D3D12_RESOURCE_STATE_COPY_DEST);
    }

    void fill(ID3D12Resource* buffer, std::uint64_t serial) const {
        void* data = nullptr;
        D3D12_RANGE empty{};
        check(buffer->Map(0, &empty, &data), "map upload");
        const auto slot = serial ? Ring::index(serial) : 0;
        for (unsigned y = 0; y < layout.height; ++y) {
            auto* p = static_cast<std::uint32_t*>(data) + y * (fp.Footprint.RowPitch / 4);
            for (unsigned x = 0; x < layout.width * layout.bytes_per_pixel / 4; ++x)
                p[x] = serial ? pattern(serial, slot, y, x) : guard;
        }
        buffer->Unmap(0, nullptr);
    }

    void verify(ID3D12Resource* buffer, std::uint64_t serial, unsigned rows) const {
        void* data = nullptr;
        D3D12_RANGE bytes{0, static_cast<SIZE_T>(size)}, empty{};
        check(buffer->Map(0, &bytes, &data), "map readback");
        const auto slot = Ring::index(serial);
        for (unsigned y = 0; y < layout.height; ++y) {
            const auto* p = static_cast<const std::uint32_t*>(data) + y * (fp.Footprint.RowPitch / 4);
            for (unsigned x = 0; x < layout.width * layout.bytes_per_pixel / 4; ++x) {
                const auto expected = y < rows ? pattern(serial, slot, y, x) : guard;
                if (p[x] != expected) {
                    const auto actual = p[x];
                    buffer->Unmap(0, &empty);
                    std::ostringstream s;
                    s << "frame " << serial << ", slot " << slot << ", row " << y
                      << ", word " << x << ", expected " << expected << ", got " << actual;
                    throw std::runtime_error(s.str());
                }
            }
        }
        buffer->Unmap(0, &empty);
    }

    void write(ID3D12GraphicsCommandList* cmd, ID3D12Resource* texture, ID3D12Resource* upload,
               D3D12_RESOURCE_STATES before = D3D12_RESOURCE_STATE_COMMON) const {
        transition(cmd, texture, before, D3D12_RESOURCE_STATE_COPY_DEST);
        auto dst = subresource(texture), src = linear(upload, fp);
        cmd->CopyTextureRegion(&dst, 0, 0, 0, &src, nullptr);
        transition(cmd, texture, D3D12_RESOURCE_STATE_COPY_DEST, D3D12_RESOURCE_STATE_COMMON);
    }
};

struct Source {
    Image image;
    ComPtr<ID3D12Resource> texture, upload;
    Batch producer;
    Source(ID3D12Device* d, Case c, const Options& o)
        : image(d, c, o),
          texture(local(d, image.desc, D3D12_HEAP_TYPE_DEFAULT, D3D12_RESOURCE_STATE_COMMON)),
          upload(image.staging(d, true)), producer(d) {}

    void prepare(ID3D12CommandQueue* q, std::uint64_t serial) {
        producer.wait(); // The CPU may now overwrite the upload allocation.
        image.fill(upload.Get(), serial);
        image.write(producer.begin(), texture.Get(), upload.Get());
        producer.close();
        producer.submit(q);
    }
};

struct Readback {
    ComPtr<ID3D12Resource> buffer;
    Batch consumer;
    std::uint64_t serial = 0;
    Readback(ID3D12Device* d, const Image& image) : buffer(image.staging(d, false)), consumer(d) {}
    void collect(const Record& run, const Image& image, unsigned delay) {
        if (!serial) return;
        consumer.wait();
        const auto result = [&](bool ok) { run.verified(serial, serial == 4 ? delay : 0, ok); };
        try { image.verify(buffer.Get(), serial, run.c.rows); }
        catch (...) { result(false); throw; }
        result(true);
        serial = 0;
    }
};

// Hold the first consumer while frames 2..4 are submitted. If submission
// fails, open the gate before draining queues during stack unwinding.
struct DelayedConsumer {
    ComPtr<ID3D12Fence> gate;
    explicit DelayedConsumer(ID3D12Device* d) : gate(fence(d)) {}
    bool open = false;
    ~DelayedConsumer() { if (!open) gate->Signal(1); }
    void release(unsigned delay) {
        Sleep(delay);
        check(gate->Signal(1), "release delayed DIRECT");
        open = true;
    }
};

void verify(const Devices& d, Case c, const Options& o) {
    auto* m = d.m.device.Get();
    auto* w = d.w.device.Get();
    auto* mq = d.direct_m.Get();
    auto* wq = d.direct_w.Get();
    Source source(w, c, o);
    Image image(m, c, o);
    auto clear = image.staging(m, true);
    image.fill(clear.Get(), 0);
    constexpr unsigned depth = slot_count + 1;
    std::array<std::unique_ptr<Readback>, depth> frames;
    for (auto& f : frames) f = std::make_unique<Readback>(m, image);
    Transfer transfer(m, w, c.width, c.height, o.dxgi, o.segments);
    Record run{std::cout, c, "idle", o.format, d.m.id, d.w.id,
               o.segments, pixel_size(o.dxgi), transfer.slot_bytes(), d.m.render_pci, d.w.render_pci};
    DelayedConsumer gate(m);

    // Seed every import with the guard before partial copies. Restore it after
    // every readback so over-copying even a single tail row is observable.
    source.prepare(wq, 0);
    for (unsigned i = 1; i <= slot_count; ++i) {
        transfer.send(wq, source.texture.Get(), i, c.height);
        transfer.receive(mq, i);
        transfer.release(mq, i);
    }
    transfer.drain();
    if (o.delay_ms) check(mq->Wait(gate.gate.Get(), 1), "hold delayed DIRECT");
    for (unsigned i = 0; i < o.frames; ++i) {
        const auto serial = i + slot_count + 1;
        auto& frame = *frames[i % depth];
        frame.collect(run, image, o.delay_ms);
        source.prepare(wq, serial);
        transfer.send(wq, source.texture.Get(), serial, c.rows);
        auto* texture = transfer.receive(mq, serial);
        auto* list = frame.consumer.begin();
        transition(list, texture, D3D12_RESOURCE_STATE_COMMON, D3D12_RESOURCE_STATE_COPY_SOURCE);
        const auto dst = linear(frame.buffer.Get(), image.fp), src = subresource(texture);
        list->CopyTextureRegion(&dst, 0, 0, 0, &src, nullptr);
        image.write(list, texture, clear.Get(), D3D12_RESOURCE_STATE_COPY_SOURCE);
        frame.consumer.close();
        frame.consumer.submit(mq);
        transfer.release(mq, serial);
        frame.serial = serial;
        if (i + 1 == depth && o.delay_ms) gate.release(o.delay_ms);
    }
    for (unsigned i = 0; i < depth; ++i) frames[(o.frames + i) % depth]->collect(run, image, o.delay_ms);
    transfer.drain();
}

// A synthetic, independent ALU dispatch. It measures contention, not DI speed.
class Load {
    ComPtr<ID3D12RootSignature> root_;
    ComPtr<ID3D12PipelineState> pipeline_;
    ComPtr<ID3D12Resource> output_;
    Timestamps timer_;
public:
    double total_ms = 0, overlap_ms = 0;
    unsigned samples = 0;

    Load(ID3D12Device* d, ID3D12CommandQueue* q) {
        static constexpr char shader[] = R"(
            RWByteAddressBuffer outputData : register(u0);
            [numthreads(64, 1, 1)]
            void main(uint3 id : SV_DispatchThreadID) {
                float4 v = frac(float(id.x) * float4(.01, .02, .03, .04));
                [loop] for (uint k = 0; k < 512; ++k)
                    v = frac(v.wxyz * 1.721f + v.yzwx);
                outputData.Store4(id.x * 16, asuint(v));
            }
        )";
        ComPtr<ID3DBlob> code, errors;
        const auto hr = D3DCompile(shader, sizeof shader - 1, nullptr, nullptr, nullptr, "main",
                                   "cs_5_0", D3DCOMPILE_OPTIMIZATION_LEVEL3, 0, &code, &errors);
        if (FAILED(hr) && errors) std::cerr << static_cast<const char*>(errors->GetBufferPointer());
        check(hr, "compile synthetic compute");
        D3D12_ROOT_PARAMETER param{};
        param.ParameterType = D3D12_ROOT_PARAMETER_TYPE_UAV;
        param.ShaderVisibility = D3D12_SHADER_VISIBILITY_ALL;
        D3D12_ROOT_SIGNATURE_DESC desc{};
        desc.NumParameters = 1;
        desc.pParameters = &param;
        ComPtr<ID3DBlob> signature;
        check(D3D12SerializeRootSignature(&desc, D3D_ROOT_SIGNATURE_VERSION_1, &signature, nullptr),
              "serialize root signature");
        check(d->CreateRootSignature(0, signature->GetBufferPointer(), signature->GetBufferSize(),
                                     IID_PPV_ARGS(&root_)), "create root signature");
        D3D12_COMPUTE_PIPELINE_STATE_DESC pso{};
        pso.pRootSignature = root_.Get();
        pso.CS = {code->GetBufferPointer(), code->GetBufferSize()};
        check(d->CreateComputePipelineState(&pso, IID_PPV_ARGS(&pipeline_)), "compute PSO");
        auto data = buffer_desc(4096u * 64 * 16);
        data.Flags = D3D12_RESOURCE_FLAG_ALLOW_UNORDERED_ACCESS;
        output_ = local(d, data, D3D12_HEAP_TYPE_DEFAULT, D3D12_RESOURCE_STATE_UNORDERED_ACCESS);
        timer_.init(d, q);
    }

    void record(ID3D12GraphicsCommandList* list) {
        list->SetPipelineState(pipeline_.Get());
        list->SetComputeRootSignature(root_.Get());
        list->SetComputeRootUnorderedAccessView(0, output_->GetGPUVirtualAddress());
        timer_.mark(list, 0);
        list->Dispatch(4096, 1, 1);
        timer_.mark(list, 1);
        timer_.resolve(list);
    }

    void measure(ID3D12CommandQueue* q, UINT64 begin, UINT64 end, UINT64 hz) {
        const auto t = timer_.read(q);
        if (!t.begin_qpc || !t.end_qpc) return;
        ++samples;
        total_ms += t.active_ms;
        const auto left = std::max(t.begin_qpc, begin), right = std::min(t.end_qpc, end);
        if (right > left) overlap_ms += double(right - left) * 1000.0 / double(hz);
    }

    void report(const char* role) const {
        std::cerr << role << " compute samples=" << samples;
        if (samples)
            std::cerr << " mean_ms=" << total_ms / samples
                      << " mean_overlap_with_transfer_ms=" << overlap_ms / samples;
        std::cerr << '\n';
    }
};

inline UINT64 qpc() {
    LARGE_INTEGER t{};
    if (!QueryPerformanceCounter(&t)) throw std::runtime_error("QPC failed");
    return static_cast<UINT64>(t.QuadPart);
}

void perf(const Devices& d, Case c, const Options& o, const char* load) {
    auto* m = d.m.device.Get();
    auto* w = d.w.device.Get();
    auto* mq = d.direct_m.Get();
    auto* wq = d.direct_w.Get();
    LARGE_INTEGER frequency{};
    if (!QueryPerformanceFrequency(&frequency)) throw std::runtime_error("missing QPC frequency");
    const auto hz = static_cast<UINT64>(frequency.QuadPart);
    const auto ms = [hz](UINT64 delta) { return double(delta) * 1000.0 / double(hz); };

    Source source(w, c, o);
    Batch marker(w), before(m), after(m);
    Timestamps start, wait;
    start.init(w, wq);
    wait.init(m, mq);
    std::unique_ptr<Load> master_load, worker_load;
    ComPtr<ID3D12CommandQueue> compute;
    std::unique_ptr<Batch> extra;
    if (std::string(load) != "idle") master_load = std::make_unique<Load>(m, mq);
    if (std::string(load) == "both") {
        compute = queue(w, D3D12_COMMAND_LIST_TYPE_COMPUTE);
        extra = std::make_unique<Batch>(w, D3D12_COMMAND_LIST_TYPE_COMPUTE);
        worker_load = std::make_unique<Load>(w, compute.Get());
        worker_load->record(extra->begin());
        extra->close();
    }

    // Reuse immutable lists only after previous submissions have completed.
    auto* list = marker.begin();
    start.mark(list, 0);
    start.mark(list, 1);
    start.resolve(list);
    marker.close();
    list = before.begin();
    if (master_load) master_load->record(list);
    wait.mark(list, 0);
    before.close();
    list = after.begin();
    wait.mark(list, 1);
    wait.resolve(list);
    after.close();
    Transfer transfer(m, w, c.width, c.height, o.dxgi, o.segments);
    Record run{std::cout, c, load, o.format, d.m.id, d.w.id,
               o.segments, pixel_size(o.dxgi), transfer.slot_bytes(), d.m.render_pci, d.w.render_pci};
    source.prepare(wq, 1);
    source.producer.wait();

    for (unsigned serial = 1; serial <= o.frames + o.warmup; ++serial) {
        if (extra) extra->submit(compute.Get());
        const auto begin = qpc();
        marker.submit(wq);
        transfer.send(wq, source.texture.Get(), serial, c.rows);
        before.submit(mq);
        transfer.receive(mq, serial);
        after.submit(mq);
        transfer.release(mq, serial);
        transfer.await_import(serial);
        const auto host_import = ms(qpc() - begin);
        after.wait();
        const auto wall = ms(qpc() - begin);
        marker.wait();
        if (extra) extra->wait();
        if (serial <= o.warmup) continue;

        const auto stamp = start.read(wq), stall = wait.read(mq);
        const auto out = transfer.timing(serial, false), in = transfer.timing(serial, true);
        // Reject inconsistent calibration rather than publishing negative or
        // causally impossible intervals between independent queue clocks.
        const bool gpu = stamp.end_qpc && out.begin_qpc && in.begin_qpc && stall.begin_qpc &&
                         out.begin_qpc >= stamp.end_qpc && in.end_qpc >= out.end_qpc &&
                         in.end_qpc > stamp.end_qpc && stall.end_qpc >= in.end_qpc;
        const auto elapsed = gpu ? ms(in.end_qpc - stamp.end_qpc) : host_import;
        run.measured(serial, elapsed, wall, gpu, out.active_ms, in.active_ms, stall.active_ms);
        if (gpu) {
            if (master_load) master_load->measure(mq, stamp.end_qpc, in.end_qpc, hz);
            if (worker_load) worker_load->measure(compute.Get(), stamp.end_qpc, in.end_qpc, hz);
        }
    }
    transfer.drain();
    if (master_load) master_load->report("master");
    if (worker_load) worker_load->report("worker");
}

void check_device(const Adapter& a, bool debug) {
    check(a.device->GetDeviceRemovedReason(), "device health");
    if (!debug) return;
    ComPtr<ID3D12InfoQueue> info;
    check(a.device.As(&info), "D3D12 info queue");
    const auto count = info->GetNumStoredMessagesAllowedByRetrievalFilter();
    bool failed = false;
    for (UINT64 i = 0; i < count; ++i) {
        SIZE_T bytes = 0;
        check(info->GetMessage(i, nullptr, &bytes), "size of debug message");
        std::vector<unsigned char> data(bytes);
        auto* msg = reinterpret_cast<D3D12_MESSAGE*>(data.data());
        check(info->GetMessage(i, msg, &bytes), "read debug message");
        if (msg->Severity <= D3D12_MESSAGE_SEVERITY_WARNING)
            std::cerr << a.id << " D3D12 " << msg->ID << ' ' << msg->pDescription << '\n';
        if (msg->Severity <= D3D12_MESSAGE_SEVERITY_ERROR) failed = true;
    }
    info->ClearStoredMessages();
    if (failed) throw std::runtime_error("D3D12 debug layer reported errors");
}

int run(const Options& o) {
    if (o.debug) {
        ComPtr<ID3D12Debug> debug;
        check(D3D12GetDebugInterface(IID_PPV_ARGS(&debug)), "D3D12 debug layer");
        debug->EnableDebugLayer();
    }
    const auto adapters = enumerate();
    if (o.list) {
        std::cout << "index,luid,primary_display,device8_fl12_1_dxr,render_pci\n";
        for (const auto& a : adapters)
            std::cout << a.index << ',' << a.id << ',' << a.primary << ',' << bool(a.device)
                      << ',' << a.render_pci << '\n';
        return 0;
    }
    const Devices d(adapters, o.master, o.worker);
    std::cerr << "master=" << d.m.id << " worker=" << d.w.id << " debug=" << o.debug << '\n';
    Record::header(std::cout, true);
    std::vector<Case> cases;
    for (auto mb : {16u, 32u, 64u, 128u}) cases.push_back(payload_case(mb, pixel_size(o.dxgi)));
    for (auto c : images) cases.push_back(c);
    bool found = false;
    for (auto c : cases) {
        if (o.selected != "all" && o.selected != c.name) continue;
        found = true;
        if (o.mode == "verify") {
            std::cerr << "verify " << c.name << '\n';
            verify(d, c, o);
        }
        else {
            for (const auto* load : {"idle", "master", "both"}) {
                if (o.load != "all" && o.load != load) continue;
                std::cerr << "perf " << c.name << ' ' << load << '\n';
                perf(d, c, o, load);
            }
        }
        check_device(d.m, o.debug);
        check_device(d.w, o.debug);
        std::cout.flush();
        if (!std::cout) throw std::runtime_error("cannot flush transfer CSV");
    }
    if (!found) throw std::invalid_argument("unknown --case");
    return 0;
}
} // namespace bench

int main(int argc, char** argv) {
    try { return bench::run(bench::parse(argc, argv)); }
    catch (const std::exception& e) {
        std::cerr << "transfer_bench: " << e.what() << '\n';
        return 1;
    }
}

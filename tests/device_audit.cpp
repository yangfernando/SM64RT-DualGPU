#include "../src/renderer/device_audit.h"
#include "../src/renderer/filter_audit.h"
#include <array>
#include <cassert>

template<class Check> void rejects(Check check) {
    try { check(); }
    catch (const std::runtime_error&) { return; }
    throw std::logic_error("Accepted a corrupt DXR record");
}

int main() {
    using Slots=mgpu::SlotAudit;
    Slots slots;
    int instance[4]{},mesh[3]{};
    slots.create(instance,false,false);
    slots.create(instance+1,false,true);
    slots.create(mesh,true,false);
    slots.create(mesh+1,true,true);
    rejects([&]{slots.create(nullptr,true,false);});
    rejects([&]{slots.create(instance,false,true);});
    rejects([&]{slots.upload(mesh+2);});
    rejects([&]{slots.identify(instance,mesh,false);});
    slots.upload(mesh);
    slots.upload(mesh+1);
    const Slots::Slot initial{1,1,1};
    assert(slots.identify(instance,mesh,false)==initial);
    assert(slots.identify(instance+1,mesh+1,true)==initial);
    rejects([&]{slots.identify(instance+1,mesh,false);});
    rejects([&]{slots.identify(instance,mesh+1,false);});
    slots.upload(mesh);
    assert(slots.identify(instance,mesh,false)!=slots.identify(instance+1,mesh+1,true));
    slots.retire(instance,false);
    slots.retire(mesh,true);
    rejects([&]{slots.identify(instance,mesh,false);});
    slots.create(instance,false,false);
    slots.create(mesh,true,false);
    rejects([&]{slots.identify(instance,mesh,false);});
    slots.upload(mesh);
    const Slots::Slot replacement{2,2,1};
    assert(slots.identify(instance,mesh,false)==replacement);
    slots.retire(mesh+2,true);
    rejects([&]{slots.identify(instance,mesh,false);});

    using Filter=mgpu::FilterAudit;
    for (unsigned pass=0;pass<5;++pass) {
        Filter::check_pass(pass,pass%2,1281,721,161,91);
        rejects([&]{Filter::check_pass(pass,1-pass%2,1281,721,161,91);});
        rejects([&]{Filter::check_pass(pass,pass%2,1281,721,160,91);});
        rejects([&]{Filter::check_pass(pass,pass%2,1281,721,161,90);});
    }
    rejects([]{Filter::check_pass(5,1,1281,721,161,91);});
    auto verifyTextures=[](const std::array<int,6>& t) {
        Filter::distinct(t[0],t[1],t[2],t[3],t[4],t[5]);
    };
    verifyTextures({1,2,3,4,0,0}); // single
    verifyTextures({1,2,3,4,5,0}); // spatial merge
    verifyTextures({1,2,3,4,5,6}); // sample merge
    for (size_t i=0;i<6;++i) {
        for (size_t j=0;j<i;++j) {
            std::array<int,6> bad{1,2,3,4,5,6};
            bad[i]=bad[j];
            rejects([&]{verifyTextures(bad);});
        }
    }
    using Audit=mgpu::DeviceAudit;
    const auto world=DirectX::XMMatrixTranslation(2.f,3.f,4.f);
    const auto transpose=DirectX::XMMatrixTranspose(world);
    D3D12_RAYTRACING_INSTANCE_DESC valid{};
    std::memcpy(valid.Transform,&transpose,sizeof(valid.Transform));
    valid.InstanceID=5;
    valid.InstanceContributionToHitGroupIndex=10;
    valid.InstanceMask=255;
    valid.Flags=1;
    valid.AccelerationStructure=0x100000200ull;
    auto verify=[&](const auto& d) { Audit::instance(d,5,1,world,0x100000200ull); };
    verify(valid);
    // Each byte, including the upper bits of GPU addresses, is significant.
    for (size_t i=0;i<sizeof(valid);++i) {
        auto wrong=valid;
        reinterpret_cast<unsigned char*>(&wrong)[i]^=1;
        rejects([&]{verify(wrong);});
    }
    std::array<unsigned char,32> id{};
    std::array<unsigned char,64> row{};
    id[3]=0x7f;
    std::memcpy(row.data(),id.data(),id.size());
    UINT64 args[]={0x100000200ull,0x200000200ull,36,47};
    std::memcpy(row.data()+id.size(),args,sizeof(args));
    auto hit=[&]{Audit::record(row.data(),id.data(),{args[0],args[1],args[2],args[3]});};
    hit();
    Audit::record(row.data(),id.data(),{});
    rejects([&]{Audit::record(row.data(),nullptr,{});});
    for (auto& byte : row) {
        byte^=1;
        rejects(hit);
        byte^=1;
    }
    return 0;
}

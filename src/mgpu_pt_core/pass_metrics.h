#pragma once
#include "frame_metrics.h"
#include <array>
#include <fstream>
#include <string>
#include <vector>

namespace mgpu {
enum Pass { Blas, Tlas, Primary, Direct, Indirect, Refract, Reflect, Merge, Post, Pack, PassCount };
struct Readings {
    std::array<double, PassCount> ms{};
    uint64_t ready = 0;
};
struct Row {
    double frame, present, wait, master, worker;
    double copyOut, copyIn;
    double horizon, predicted, giEnd, copyStart, outBefore, inBefore;
    int poseRows;
    unsigned tail;
    bool cut;
    unsigned rows;
    Readings m, w;
};
inline void write_results(const std::vector<Row>& rows, const std::string& path, const std::string& mode, unsigned height) {
    std::ofstream base(path + ".csv"), details(path + ".passes.csv");
    base.exceptions(std::ios::failbit | std::ios::badbit);
    details.exceptions(std::ios::failbit | std::ios::badbit);
    CsvWriter writer(base);
    details.imbue(std::locale::classic());
    details << std::setprecision(16)
            << "frame,blas_ms,tlas_ms,primary_ms,di_ms,gi_ms,refraction_ms,reflection_ms,"
            << "merge_ms,post_ms,present_ms,wait_ms,split_y,worker_rows,master_ready_ms,"
            << "worker_ready_ms,worker_blas_ms,worker_tlas_ms,worker_primary_ms,worker_di_ms,pack_ms,copy_out_ms,copy_in_ms,worker_gi_ms,"
            << "horizon,predicted_horizon,pose_rows,pose_cut,tail_rows,worker_gi_end_ms,export_begin_ms,early_export_ms,early_import_ms\n";
    for (size_t i = 0; i < rows.size(); ++i) {
        const auto& r = rows[i];
        const auto& m = r.m.ms;
        const double trace = m[Direct] + m[Indirect] + m[Refract] + m[Reflect];
        writer.append({i, r.frame, m[Blas] + m[Tlas], m[Primary], trace, m[Post]});
        details << i;
        for (int j = Blas; j <= Post; ++j) details << ',' << m[j];
        details << ',' << r.present << ',' << r.wait << ','
                << (mode == "bottom" || mode == "adaptive" ? height-r.rows :
                    (mode == "fixed" || mode == "dynamic" ? r.rows : 0))
                << ',' << r.rows << ',';
        if (r.master > 0) details << r.master;
        details << ',';
        if (r.worker > 0) details << r.worker;
        for (auto j : {Blas,Tlas,Primary,Direct,Pack}) details << ',' << r.w.ms[j];
        details << ',';
        if (r.copyOut > 0) details << r.copyOut;
        details << ',';
        if (r.copyIn > 0) details << r.copyIn;
        details << ',' << r.w.ms[Indirect];
        details << ',' << r.horizon << ',' << r.predicted << ',' << r.poseRows << ',' << r.cut << ',' << r.tail
                << ',' << r.giEnd << ',' << r.copyStart << ',' << r.outBefore << ',' << r.inBefore;
        details << '\n';
    }
    base.close();
    details.close();
}
}

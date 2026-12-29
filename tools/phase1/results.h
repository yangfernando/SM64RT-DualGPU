#pragma once
#include "pattern.h"
#include <iomanip>
#include <locale>
#include <ostream>
#include <stdexcept>
#include <string>

namespace bench {

// Hardware records extend the portable synthetic CSV with both PCI addresses.
struct Record {
    std::ostream& out;
    Case c;
    std::string load, format, master_luid, worker_luid;
    unsigned segments, bytes;
    std::uint64_t slot_bytes;
    std::string master_pci{}, worker_pci{};

    static void header(std::ostream& stream, bool hardware = false) {
        stream.imbue(std::locale::classic());
        stream << std::setprecision(10)
               << "case,mode,load,frame,slot,width,height,rows,format,segments,payload_bytes,"
                  "slot_bytes,delay_ms,verified,source,copy_out_ms,copy_in_ms,transfer_ms,"
                  "wait_ms,host_ms,gbps,master_luid,worker_luid";
        if (hardware) stream << ",master_pci,worker_pci";
        stream << '\n';
    }

    void verified(std::uint64_t serial, unsigned delay, bool ok) const {
        start(serial, "verify");
        out << delay << ',' << (ok ? 1 : 0) << ",,,,,,,";
        finish();
    }

    void measured(std::uint64_t serial, double elapsed, double host, bool gpu,
                  double copy_out, double copy_in, double wait) const {
        if (!(elapsed > 0) || !(host > 0)) throw std::runtime_error("invalid transfer duration");
        start(serial, "perf");
        if (gpu) out << "0,,gpu," << copy_out << ',' << copy_in << ',' << elapsed << ',' << wait;
        else out << "0,,host,,," << elapsed << ',';
        out << ',' << host << ',' << double(payload()) / (elapsed * 1.0e6);
        finish();
    }

private:
    std::uint64_t payload() const { return std::uint64_t(c.width) * c.rows * bytes; }

    void start(std::uint64_t serial, const char* mode) const {
        out << c.name << ',' << mode << ',' << load << ',' << serial << ','
            << (serial - 1) % 3 << ',' << c.width << ',' << c.height << ','
            << c.rows << ',' << format << ',' << segments << ',' << payload() << ','
            << slot_bytes << ',';
    }
    void finish() const {
        out << ',' << master_luid << ',' << worker_luid;
        if (!master_pci.empty() || !worker_pci.empty()) {
            if (master_pci.empty() || worker_pci.empty() || master_pci == worker_pci)
                throw std::runtime_error("expected two distinct render PCI addresses");
            out << ',' << master_pci << ',' << worker_pci;
        }
        out << '\n';
        if (!out) throw std::runtime_error("cannot write transfer CSV");
    }
};

} // namespace bench

// sg_hailo_perf: a plain C entry point around HailoRT's C++ Device::query_performance_stats, for Python's ctypes.
//
// Why: pyhailort's Device.query_performance_stats keeps Python's GIL while the chip measures (the sampling period,
// 100 ms by default), so every read would stop all of SayGuard's Python threads for that long. ctypes lets go of
// the GIL for the whole foreign call, so SayGuard keeps running while the chip measures. HailoRT's C API (hailort.h,
// 5.3 to 5.5) has no performance-stats function, hence this small C++ shim against the C++ API.
//
// Version 2: each sg_perf_query opens its own connection to the chip, measures and closes it before it returns.
// No connection stays open between readings (one kept open slowed SayGuard's detector: sayguard/chip_perf.py), and
// the DLL keeps no HailoRT object that a static destructor would have to close while Windows unloads the DLL.
//
// Build (laptop 2, VS 2019 x64, HailoRT 5.3.2 SDK): build.cmd.  Links libhailort.dll, the same DLL pyhailort uses.
#include <hailo/hailort.hpp>

#include <chrono>
#include <cstring>
#include <memory>
#include <mutex>
#include <string>

extern "C" {
typedef struct {
    float cpu_utilization;              // percent; -1: that stat could not be read
    long long ram_size_total;           // KiB
    long long ram_size_used;            // KiB
    float nnc_utilization;              // percent: the neural-network core
    int ddr_noc_total_transactions;     // per second (HailoRT: not implemented)
    int dsp_utilization;                // percent
} sg_perf_t;
}

namespace {
std::mutex g_lock;                      // one reading at a time
}

extern "C" __declspec(dllexport) int sg_perf_version() { return 2; }

// The device ids, one per line, into buf. Returns a hailo_status (0 = success), -1 on an exception.
extern "C" __declspec(dllexport) int sg_perf_scan(char *buf, int size)
{
    try {
        auto ids = hailort::Device::scan();
        if (!ids) {
            return static_cast<int>(ids.status());
        }
        std::string all;
        for (const auto &i : ids.value()) {
            if (!all.empty()) {
                all += "\n";
            }
            all += i;
        }
        if (buf && size > 0) {
            std::strncpy(buf, all.c_str(), static_cast<size_t>(size) - 1);
            buf[size - 1] = 0;
        }
        return 0;
    } catch (...) {
        return -1;
    }
}

// One measurement over sampling_ms on a connection of its own: open, measure, close. The connection is closed when
// this returns, also after an error or an exception (the Device lives only in this scope).
// device_id: the physical device id; null or empty: the one device there is.
// Returns a hailo_status (0 = success), -1 on an exception, -2 for a null out pointer.
extern "C" __declspec(dllexport) int sg_perf_query(const char *device_id, unsigned int sampling_ms, sg_perf_t *out)
{
    if (!out) {
        return -2;
    }
    std::lock_guard<std::mutex> lock(g_lock);
    try {
        auto created = (device_id && *device_id) ? hailort::Device::create(std::string(device_id))
                                                 : hailort::Device::create();
        if (!created) {
            return static_cast<int>(created.status());
        }
        std::unique_ptr<hailort::Device> device = created.release();
        auto s = device->query_performance_stats(std::chrono::milliseconds(sampling_ms));
        if (!s) {
            return static_cast<int>(s.status());
        }
        const hailo_performance_stats_t &v = s.value();
        out->cpu_utilization = v.cpu_utilization;
        out->ram_size_total = static_cast<long long>(v.ram_size_total);
        out->ram_size_used = static_cast<long long>(v.ram_size_used);
        out->nnc_utilization = v.nnc_utilization;
        out->ddr_noc_total_transactions = static_cast<int>(v.ddr_noc_total_transactions);
        out->dsp_utilization = static_cast<int>(v.dsp_utilization);
        return 0;
    } catch (...) {
        return -1;
    }
}

// Version 1 kept the connection open until this was called. Kept for callers of version 1: nothing is open now.
extern "C" __declspec(dllexport) void sg_perf_close() {}

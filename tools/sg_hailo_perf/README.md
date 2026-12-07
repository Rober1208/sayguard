# sg_hailo_perf

A small C++ DLL with a plain C entry point around HailoRT's C++ `Device::query_performance_stats`, so that
`sayguard/chip_perf.py` can read the UGen300's own utilization (neural-network core, the chip's CPU, the chip's
memory) through `ctypes`, which lets go of Python's GIL for the whole call.

Why not pyhailort: `Device.control.query_performance_stats` keeps the GIL while the chip measures. On the demo laptop
(12/5) every Python thread stopped for longer than the sample and the detector's batch took much longer. Through this
DLL no Python thread waited longer than with no reading at all. HailoRT's C API (5.3 to 5.5) has no performance-stats
call. The HailoRT docs say "Linux only", but on the UGen300 the call goes to the chip's own system and works on
Windows. The measured numbers are in the PR, not here (AGENTS.md section 8, item 9).

Each `sg_perf_query` opens its own connection to the chip, measures and closes it before it returns (version 2,
`sg_perf_version()`): a connection kept open between readings slowed SayGuard's detector, and the DLL then holds
nothing that would have to be closed while Windows unloads it. `sg_perf_close` stays for callers of version 1 and
does nothing.

Build on a Windows PC with the HailoRT SDK (`C:\Program Files\HailoRT\include`, `lib\libhailort.lib`) and the
Visual Studio C++ tools: `build.cmd` (Release, `/MD`). Install the result as `sayguard\native\sg_hailo_perf.dll`
(or point `SAYGUARD_CHIP_PERF_DLL` at it). Without it SayGuard reports `chip_perf.state: not_installed`.
The DLL must match the installed HailoRT (built against 5.3.2).

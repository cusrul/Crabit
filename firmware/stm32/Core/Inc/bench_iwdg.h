#pragma once

// Development-only software IWDG for the explicit one-shot bench fault.
// The production build does not compile or call this module, and no option
// byte is written here. Arming is restricted to the USB WDT test request in
// stm32_usb_dfu.cpp, so an ordinary long Flash/BW16 bridge operation is never
// interrupted by a watchdog that the UI owner could not feed.

#include <stdint.h>

#ifndef CRABIT_BENCH_IWDG
#define CRABIT_BENCH_IWDG 0
#endif

#if CRABIT_BENCH_IWDG
class BenchIwdg {
public:
    // Start the IWDG with an ~8 s timeout at the nominal 32 kHz LSI.
    // Returns false if a register update timed out. The IWDG is still running
    // with its reset configuration in that case, so the caller must not fall
    // back to a direct reset.
    static bool start();

};
#endif

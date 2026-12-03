#include "bench_iwdg.h"

#if !CRABIT_BENCH_IWDG
#error "bench_iwdg.cpp is only valid with CRABIT_BENCH_IWDG=1"
#endif

#ifndef CRABIT_POWER_SCREEN_ONLY
#define CRABIT_POWER_SCREEN_ONLY 0
#endif
#if !CRABIT_POWER_SCREEN_ONLY
#error "CRABIT_BENCH_IWDG requires CRABIT_POWER_SCREEN_ONLY; STOP2 must not hide progress"
#endif

#include "main.h"

namespace {
constexpr uint32_t kPrescaler = 4u;  // LSI / 64
constexpr uint32_t kReload = 4000u;  // ~8.0 s at 32 kHz LSI, ~9.8 s at 26 kHz
bool waitForUpdate(uint32_t flags) {
    for (uint32_t i = 0; i < 100000u; ++i) {
        if ((IWDG->SR & flags) == 0u)
            return true;
    }
    return false;
}
}

bool BenchIwdg::start() {
    // Only called by the one-shot fault, with IRQs disabled. No option write.
    IWDG->KR = 0xCCCCu;
    IWDG->KR = 0x5555u;
    if (!waitForUpdate(IWDG_SR_PVU | IWDG_SR_RVU | IWDG_SR_WVU))
        return false;
    IWDG->PR = kPrescaler;
    if (!waitForUpdate(IWDG_SR_PVU))
        return false;
    IWDG->RLR = kReload;
    if (!waitForUpdate(IWDG_SR_RVU))
        return false;
    IWDG->KR = 0xAAAAu;
    return true;
}

#pragma once
#include "NanoUI/NanoUI.h"

struct StmSensorSnapshot {
    struct { bool is_valid; uint32_t timestamp; int percent; bool is_charging; } battery;
    struct { bool is_valid; uint32_t timestamp; float temperature; } pressure;
};
inline bool STM32_GetUiSensorSnapshot(StmSensorSnapshot& snapshot) {
    const auto now = hal_get_ticks();
    snapshot = {{true, now, 78, false}, {true, now, 24.0f}};
    return true;
}

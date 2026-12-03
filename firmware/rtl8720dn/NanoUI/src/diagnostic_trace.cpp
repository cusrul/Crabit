#include "diagnostic_trace.h"

#if CRABIT_BW16_DIAG_HISTORY
#include <Arduino.h>
#include "FreeRTOS.h"
#include "task.h"

namespace Bw16Diag {
namespace {
constexpr uint32_t Capacity = 32;
Entry entries[Capacity];
uint32_t last;

// Periodic samples stay out of the cursor stream; boot milestones are also
// recorded in that stream, but their first occurrence survives ring wrap.
constexpr Event snapshotEvents[] = {
    Event::Waiting, Event::UiAlive, Event::BleAlive, Event::UartRx,
    Event::SetupBegin, Event::HalReady, Event::ServicesReady, Event::UartReady,
    Event::UartFailed, Event::BootReady, Event::OtaBegin, Event::UiInitBegin,
    Event::UiOledReady, Event::AppManagerReady, Event::UiLauncherReady,
    Event::StartOwner, Event::PrefsBegin, Event::PrefsDone, Event::BleInitBegin,
    Event::BleInitDone, Event::PeripheralBegin, Event::PeripheralDone,
};
constexpr unsigned PeriodicCount = 4;
constexpr unsigned SnapshotCount = sizeof(snapshotEvents) / sizeof(snapshotEvents[0]);
static_assert(SnapshotCount <= 32, "snapshot validity mask too small");
Entry snapshots[SnapshotCount];
uint32_t snapshotValid;

unsigned snapshotIndex(Event event) {
    for (unsigned i = 0; i < SnapshotCount; ++i) {
        if (snapshotEvents[i] == event) return i;
    }
    return SnapshotCount;
}
}

void record(Event event, uint16_t request, uint32_t a, uint32_t b, uint32_t c) {
    // Task context only: Arduino loop and UART worker. No I/O or allocation.
    const unsigned slot = snapshotIndex(event);
    const bool periodic = slot < PeriodicCount;
    taskENTER_CRITICAL();
    Entry row{0, millis(), a, b, c, request, event};
    if (slot < SnapshotCount) {
        const uint32_t bit = uint32_t{1} << slot;
        if (periodic || !(snapshotValid & bit)) {
            snapshots[slot] = row;
            snapshotValid |= bit;
        }
    }
    if (!periodic && last != UINT32_MAX) {
        row.sequence = last + 1;
        entries[last % Capacity] = row;
        ++last;
    }
    taskEXIT_CRITICAL();
}

bool readAfter(uint32_t cursor, Entry& entry) {
    taskENTER_CRITICAL();
    const bool found = cursor < last;
    if (found) {
        const uint32_t first = last > Capacity ? last - Capacity + 1 : 1;
        const uint32_t next = cursor < first ? first : cursor + 1;
        entry = entries[(next - 1) % Capacity];
    }
    taskEXIT_CRITICAL();
    return found;
}

bool readSnapshot(Event event, Entry& entry) {
    const unsigned slot = snapshotIndex(event);
    if (slot == SnapshotCount) return false;
    taskENTER_CRITICAL();
    const bool found = (snapshotValid & (uint32_t{1} << slot)) != 0;
    if (found) entry = snapshots[slot];
    taskEXIT_CRITICAL();
    return found;
}
}
#endif

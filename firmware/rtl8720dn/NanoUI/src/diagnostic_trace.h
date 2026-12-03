#pragma once

#include "CrabitBuildProfile.h"
#include <stdint.h>

#ifndef CRABIT_BW16_DIAG_HISTORY
#define CRABIT_BW16_DIAG_HISTORY 0
#endif

namespace Bw16Diag {
enum class Event : uint8_t {
    SetupBegin, HalReady, ServicesReady, UartReady, UartFailed, BootReady,
    Waiting, UiAlive, OtaBegin, UiInitBegin, UiOledReady, AppManagerReady,
    UiLauncherReady, BleAlive, UartRx,
    CommandRx, StartOwner, PrefsBegin, PrefsDone, BleInitBegin, BleInitDone,
    PeripheralBegin, PeripheralDone, CommandQueued, CommandRejected,
    AttachOwner, AttachRejected, AttachRamBeginDone, AttachRamReady,
    AttachReplyQueued, AttachReplyRejected, AttachReplyBegin, AttachReplySent, AttachReplyFail,
};

struct Entry {
    uint32_t sequence, at, a, b, c;
    uint16_t request;
    Event event;
};

#if CRABIT_BW16_DIAG_HISTORY
void record(Event event, uint16_t request = 0, uint32_t a = 0, uint32_t b = 0, uint32_t c = 0);
// Non-destructive. On success the returned sequence exposes any overwritten gap.
bool readAfter(uint32_t cursor, Entry& entry);
// First boot milestone or latest periodic sample, keyed by event. Snapshot
// rows have sequence 0 and do not participate in history cursor accounting.
bool readSnapshot(Event event, Entry& entry);
#else
inline void record(Event, uint16_t = 0, uint32_t = 0, uint32_t = 0, uint32_t = 0) {}
inline bool readAfter(uint32_t, Entry&) { return false; }
inline bool readSnapshot(Event, Entry&) { return false; }
#endif
}

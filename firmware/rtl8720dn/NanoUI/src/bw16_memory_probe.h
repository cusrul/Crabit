#ifndef CRABIT_BW16_MEMORY_PROBE_H
#define CRABIT_BW16_MEMORY_PROBE_H

// Development-only BW16 runtime memory probe (SDK A9 preparation).
//
// Off by default: an ordinary product or SDK App image compiles no sampler, no
// reporter and no static state. Enabling it measures only what the installed
// FreeRTOS configuration can actually expose:
//
//   * the one shared FreeRTOS heap_5 pool (NanoUI, Apps and the vendor
//     radio/network stack all allocate from it): current free bytes and the
//     minimum-ever free bytes since boot, via xPortGetFreeHeapSize() and
//     xPortGetMinimumEverFreeHeapSize();
//   * the FreeRTOS stack watermark of the Arduino main task ("init"), which
//     runs setup()/loop() and therefore every NanoUI and App frame, and of
//     "UART_TSK", via vTaskGetInfo(..., pdTRUE, eInvalid).usStackHighWaterMark.
//
// vTaskGetInfo() is used because the installed FreeRTOSConfig.h sets
// INCLUDE_uxTaskGetStackHighWaterMark to 0 while configUSE_TRACE_FACILITY is 1;
// uxTaskGetStackHighWaterMark() is not linked into the image. The configured
// pool size (configTOTAL_HEAP_SIZE) and configured task stack sizes are NOT
// measured values and are never reported by this module. Neither is the
// interrupt/MSP stack or any vendor task; a single heap low-water cannot be
// attributed to the App alone.
//
// The host side reads the existing diag/radio topic; two bounded lines are
// emitted at UI entry, once per sample period and once when the UI session
// ends:
//
//   MEMH <heap_free>,<heap_min>        decimal bytes
//   MEMS <main_stack_min>,<uart_stack_min>
//
// `na` means "not measured" and must never be converted to 0 by a reader.
// A line is emitted only when at least one of its two fields was measured.
// Both heap and stack low-water marks are cumulative since boot/task creation;
// they cannot be reset per session through a supported API.
// A build that enables this probe without a matching STM32 parse branch records
// the lines as unlabelled diagnostic traffic, so ordinary images stay off.
//
// The platform pair is injected by main_entry.cpp. This header includes no
// Arduino or FreeRTOS header, so host tests compile the real logic with fakes.

#include <stddef.h>
#include <stdint.h>

#ifndef CRABIT_BW16_MEM_PROBE
#define CRABIT_BW16_MEM_PROBE 0
#endif

#ifndef CRABIT_BW16_MEM_PROBE_PERIOD_MS
#define CRABIT_BW16_MEM_PROBE_PERIOD_MS 5000u
#endif

#if CRABIT_BW16_MEM_PROBE_PERIOD_MS < 1000u
#error "BW16 memory probe period must stay >= 1 s"
#endif

namespace Bw16Memory {

struct Sample {
    enum : uint8_t {
        Heap = 1u,
        MainStack = 2u,
        UartStack = 4u,
    };
    uint32_t heap_free;
    uint32_t heap_min_ever;
    uint32_t main_stack_min;
    uint32_t uart_stack_min;
    uint8_t measured;
};

struct Port {
    size_t (*heapFree)();
    size_t (*heapMinEver)();
    // True only when the watermark was read. *bytes may legitimately be 0
    // (a fully consumed stack); that is still a measurement, not "unknown".
    bool (*taskStackMin)(void* task, uint32_t* bytes);
};

namespace detail {

struct State {
    Port port;
    void* main_task;
    void* uart_task;
    State() : port{nullptr, nullptr, nullptr}, main_task(nullptr), uart_task(nullptr) {}
};

inline State& state() {
    static State instance;
    return instance;
}

inline bool toUint32(size_t value, uint32_t& out) {
    const unsigned long long wide = static_cast<unsigned long long>(value);
    if (wide > 0xFFFFFFFFull) return false;
    out = static_cast<uint32_t>(wide);
    return true;
}

inline char* putText(char* cursor, const char* end, const char* text) {
    while (*text) {
        if (cursor >= end) return nullptr;
        *cursor++ = *text++;
    }
    return cursor;
}

inline char* putUint(char* cursor, const char* end, uint32_t value) {
    char digits[10];
    unsigned count = 0;
    do {
        digits[count++] = static_cast<char>('0' + value % 10u);
        value /= 10u;
    } while (value);
    while (count) {
        if (cursor >= end) return nullptr;
        *cursor++ = digits[--count];
    }
    return cursor;
}

inline uint16_t none(char* out, size_t capacity) {
    if (out && capacity) out[0] = '\0';
    return 0;
}

// tag + " " + first-or-na + "," + second-or-na, NUL terminated. A null pointer
// means that value was not measured. Returns 0 and writes an empty string when
// the buffer cannot hold the whole line.
inline uint16_t pair(char* out, size_t capacity, const char* tag,
                     const uint32_t* first, const uint32_t* second) {
    if (!out || capacity < 2) return 0;
    out[0] = '\0';
    char* end = out + capacity - 1;
    char* cursor = putText(out, end, tag);
    cursor = cursor ? putText(cursor, end, " ") : nullptr;
    cursor = cursor ? (first ? putUint(cursor, end, *first) : putText(cursor, end, "na")) : nullptr;
    cursor = cursor ? putText(cursor, end, ",") : nullptr;
    cursor = cursor ? (second ? putUint(cursor, end, *second) : putText(cursor, end, "na")) : nullptr;
    if (!cursor) {
        out[0] = '\0';
        return 0;
    }
    *cursor = '\0';
    return static_cast<uint16_t>(cursor - out);
}

} // namespace detail

inline void install(const Port& port, void* main_task, void* uart_task) {
    detail::State& current = detail::state();
    current.port = port;
    current.main_task = main_task;
    current.uart_task = uart_task;
}

// Reads every field it can; fields whose source is missing or impossible stay
// unset. Returns false only when nothing at all was measured.
inline bool sample(Sample& out) {
    out = Sample{};
    const detail::State& current = detail::state();
    if (current.port.heapFree && current.port.heapMinEver) {
        uint32_t free_bytes = 0;
        uint32_t min_bytes = 0;
        // A minimum above the current free value cannot come from a valid
        // FreeRTOS pair; report neither instead of inventing a correction.
        if (detail::toUint32(current.port.heapFree(), free_bytes) &&
            detail::toUint32(current.port.heapMinEver(), min_bytes) &&
            min_bytes <= free_bytes) {
            out.heap_free = free_bytes;
            out.heap_min_ever = min_bytes;
            out.measured = static_cast<uint8_t>(out.measured | Sample::Heap);
        }
    }
    if (current.port.taskStackMin && current.main_task) {
        uint32_t bytes = 0;
        if (current.port.taskStackMin(current.main_task, &bytes)) {
            out.main_stack_min = bytes;
            out.measured = static_cast<uint8_t>(out.measured | Sample::MainStack);
        }
    }
    if (current.port.taskStackMin && current.uart_task) {
        uint32_t bytes = 0;
        if (current.port.taskStackMin(current.uart_task, &bytes)) {
            out.uart_stack_min = bytes;
            out.measured = static_cast<uint8_t>(out.measured | Sample::UartStack);
        }
    }
    return out.measured != 0;
}

inline uint16_t formatHeap(char* out, size_t capacity, const Sample& values) {
    const bool measured = (values.measured & Sample::Heap) != 0;
    if (!measured) return detail::none(out, capacity);
    return detail::pair(out, capacity, "MEMH", &values.heap_free, &values.heap_min_ever);
}

inline uint16_t formatStack(char* out, size_t capacity, const Sample& values) {
    const bool main = (values.measured & Sample::MainStack) != 0;
    const bool uart = (values.measured & Sample::UartStack) != 0;
    if (!main && !uart) return detail::none(out, capacity);
    return detail::pair(out, capacity, "MEMS",
                        main ? &values.main_stack_min : nullptr,
                        uart ? &values.uart_stack_min : nullptr);
}

// Wrap-safe for any period below 2^31 ms. The caller owns the last-emitted
// timestamp; this module has no clock.
inline bool due(uint32_t now_ms, uint32_t last_ms, uint32_t period_ms) {
    if (period_ms == 0) return true;
    return static_cast<uint32_t>(now_ms - last_ms) >= period_ms;
}

} // namespace Bw16Memory

#endif // CRABIT_BW16_MEMORY_PROBE_H

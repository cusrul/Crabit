#ifndef CRABIT_STM32_MSP_PROBE_H
#define CRABIT_STM32_MSP_PROBE_H

// Development-only STM32 MSP/interrupt stack watermark (SDK A9 preparation).
//
// Off by default: an ordinary image compiles no paint, no scan, no query and
// no state, and its linked bytes and RAM layout are unchanged.  Enabling the
// option for one bench image paints the still-unused part of the main stack
// once, right after the protected DFU early-boot decision and before
// HAL_Init(), and later measures how far down that paint was overwritten.  On
// Cortex-M every exception handler and every HAL call made from a handler uses
// this MSP, so the same measurement covers the interrupt stack as well as any
// pre-scheduler main() work.
//
// What this can and cannot say:
//
//   * `region` is the guaranteed MSP capacity: from the higher of the linker's
//     static-data end and the newlib heap floor (`_estack - _Min_Stack_Size`)
//     to RAM end.  It is NOT total free RAM.  `boot` is the top part above the
//     paint point that was never painted, so it is neither used nor free
//     evidence.  `used` and `free` partition the painted part only.
//   * Cube sysmem.c lets `_sbrk` grow the newlib heap from `_end` up to
//     `_estack - _Min_Stack_Size`.  The probe therefore never paints below that
//     floor: even a constructor or library allocation cannot be counted as
//     stack use.  When the static end is already at or above the floor, the
//     static end is used instead ('floor=static').
//   * The paint point is the stack pointer at paint time minus a fixed guard.
//     Earlier reset/startup/DFU stack use is not measured (even if it reached
//     below the paint point). `used` is a lower bound, not an exact peak.
//   * When `free` reaches 0 the watermark has reached the conservative floor.
//     That is exhaustion evidence ("the peak is at least `used`"), not the
//     exact peak, and it must not be extended by painting into the heap.
//   * Painting happens before HAL_Init() enables SysTick and before any
//     peripheral IRQ exists, so it cannot race a handler.  The sample scan
//     does NOT mask interrupts: a 32-bit aligned word read is atomic on
//     Cortex-M. A handler that interrupts the scan may overwrite a word already
//     read, so the newest low-water mark may appear only in a later sample.
//   * A word that the stack happened to overwrite with the same pattern is
//     indistinguishable from untouched paint.  The selected pattern is
//     deliberately not zero, so cleared or ordinary data is detected.
//   * STOP2/RAM retention: SRAM1 keeps its contents, so the paint survives a
//     STOP2 wake.  A reset starts a new measurement.
//
// This header is free of CMSIS, HAL, FreeRTOS and linker symbols so host
// tests compile the real paint/scan logic with fakes.  The thin STM32 glue is
// Core/Src/msp_probe.c.

#include <stdint.h>

#ifndef CRABIT_MSP_PROBE
#define CRABIT_MSP_PROBE 0
#endif

// Space between the sampled stack pointer and the highest painted word.  It
// covers this module's own frame and any callee; it is reported as `boot`, not
// as free space.
#ifndef CRABIT_MSP_PROBE_GUARD_BYTES
#define CRABIT_MSP_PROBE_GUARD_BYTES 64u
#endif

#define CRABIT_MSP_PROBE_PATTERN 0xCD3A5A3Cu

#if CRABIT_MSP_PROBE_GUARD_BYTES < 64u
#error "CRABIT_MSP_PROBE_GUARD_BYTES must cover the paint call frame (>= 64)"
#endif

typedef struct CrabitMspRange {
    uint32_t bottom;        // lowest painted address (never inside the newlib heap)
    uint32_t painted_top;   // one past the highest painted address
    uint32_t region_top;    // RAM end (_estack)
    uint8_t heap_limited;   // 1 when the newlib floor, not the static end, set bottom
} CrabitMspRange;

typedef struct CrabitMspWatermark {
    uint32_t region;        // bytes from bottom to RAM end (the measured MSP capacity)
    uint32_t used;          // painted bytes overwritten since the paint point
    uint32_t free;          // painted bytes still untouched below the low-water mark
    uint32_t boot;          // unpainted bytes above the paint point (unknown, not 0)
    uint8_t valid;          // 1 only after a successful paint, otherwise 0
    uint8_t heap_limited;   // copied from the range for the wire's floor= field
} CrabitMspWatermark;

// Every bound must describe one ordered, 8-byte aligned painted range.
static inline int crabitMspLayoutValid(uint32_t bottom, uint32_t painted_top,
                                       uint32_t region_top) {
    return (bottom & 7u) == 0u && (painted_top & 7u) == 0u && (region_top & 7u) == 0u &&
           bottom < painted_top && painted_top <= region_top;
}

// Writes [bottom, painted_top).  Both bounds are 8-byte aligned, so the last
// write is always a complete word.
static inline void crabitMspPaint(uint32_t bottom, uint32_t painted_top) {
    for (uint32_t address = bottom; address < painted_top; address += 4u) {
        *(volatile uint32_t*)(uintptr_t)address = CRABIT_MSP_PROBE_PATTERN;
    }
}

// Lowest address that is no longer painted, or painted_top when nothing below
// the guard has been used.  Reads only; safe to run with interrupt handlers
// active because an aligned 32-bit load cannot tear; this is not an atomic
// snapshot of the whole region.
static inline uint32_t crabitMspLowestTouched(uint32_t bottom, uint32_t painted_top) {
    for (uint32_t address = bottom; address < painted_top; address += 4u) {
        if (*(const volatile uint32_t*)(uintptr_t)address != CRABIT_MSP_PROBE_PATTERN) {
            return address;
        }
    }
    return painted_top;
}

// Plans the one painted range from raw linker/runtime values.  `bottom` is the
// higher (8-byte aligned) of the static-data end and the newlib heap floor, so
// the paint can never overlap the heap.  Returns 0 and a zeroed range when the
// stack pointer leaves no usable painted space or the bounds are unusable;
// callers must then report "not measured", never a fabricated zero.
static inline int crabitMspPlan(uint32_t static_end, uint32_t stack_floor, uint32_t sp,
                                uint32_t guard, uint32_t region_top, CrabitMspRange* out) {
    if (!out) return 0;
    out->bottom = 0;
    out->painted_top = 0;
    out->region_top = 0;
    out->heap_limited = 0;
    if (sp <= guard || stack_floor > region_top) return 0;
    const uint32_t static_bottom = (static_end + 7u) & ~7u;
    const uint32_t floor = (stack_floor + 7u) & ~7u;
    const uint32_t bottom = floor > static_bottom ? floor : static_bottom;
    const uint32_t painted_top = (sp - guard) & ~7u;
    if (!crabitMspLayoutValid(bottom, painted_top, region_top)) return 0;
    out->bottom = bottom;
    out->painted_top = painted_top;
    out->region_top = region_top;
    out->heap_limited = floor > static_bottom;
    return 1;
}

// Returns 1 and fills the watermark, or 0 with a zeroed invalid result when the
// range is unusable or the output pointer is null.  Callers must never treat an
// invalid result as a measured zero.
static inline int crabitMspWatermark(const CrabitMspRange* range, CrabitMspWatermark* out) {
    if (!out) return 0;
    out->region = 0;
    out->used = 0;
    out->free = 0;
    out->boot = 0;
    out->valid = 0;
    out->heap_limited = 0;
    if (!range ||
        !crabitMspLayoutValid(range->bottom, range->painted_top, range->region_top)) {
        return 0;
    }
    const uint32_t lowest =
        crabitMspLowestTouched(range->bottom, range->painted_top);
    out->region = range->region_top - range->bottom;
    out->used = range->painted_top - lowest;
    out->free = lowest - range->bottom;
    out->boot = range->region_top - range->painted_top;
    out->valid = 1;
    out->heap_limited = range->heap_limited;
    return 1;
}

#if CRABIT_MSP_PROBE

// Paints the unused MSP region once.  Called in main() after the protected DFU
// early-boot decision, before HAL_Init() and before interrupts are enabled.
void CrabitMspProbe_Paint(void);

// Reads the cumulative watermark.  Returns 0 (and *out.valid = 0) when this
// image never painted, so a caller cannot publish a fabricated reading.
int CrabitMspProbe_Sample(CrabitMspWatermark* out);

#endif // CRABIT_MSP_PROBE

#endif // CRABIT_STM32_MSP_PROBE_H

// Thin STM32 glue for the development-only MSP/interrupt stack watermark.
// See Core/Inc/msp_probe.h for the measurement contract.  This file exists
// only in a build that sets CRABIT_MSP_PROBE; an ordinary image never compiles
// it.  It performs no peripheral access, no clock or power change, no RTOS call
// and no allocation.

#include "msp_probe.h"

#if CRABIT_MSP_PROBE

#include "main.h"

// Linker-provided bounds.  _end starts the reserved ._user_heap_stack region
// (after .bss and the NOLOAD reset ticket), _estack is RAM end, and
// _Min_Stack_Size is the same absolute reserve that Cube sysmem.c uses to stop
// _sbrk.  The newlib heap therefore owns [_end, _estack - _Min_Stack_Size) and
// is never painted.
extern uint8_t _end;
extern uint8_t _estack;
extern uint32_t _Min_Stack_Size;

static CrabitMspRange s_range;
static uint8_t s_painted;

void CrabitMspProbe_Paint(void) {
    // At reset no peripheral interrupt is enabled yet, but SysTick may already
    // be configured if this is called later; mask only for the paint itself so
    // no handler can run on words this loop is about to rewrite.
    const uint32_t primask = __get_PRIMASK();
    __disable_irq();

    s_painted = 0;
    const uint32_t sp = __get_MSP();
    const uint32_t region_top = (uint32_t)(uintptr_t)&_estack;
    const uint32_t min_stack = (uint32_t)(uintptr_t)&_Min_Stack_Size;
    if (min_stack <= region_top) {
        CrabitMspRange range;
        if (crabitMspPlan((uint32_t)(uintptr_t)&_end, region_top - min_stack, sp,
                          (uint32_t)CRABIT_MSP_PROBE_GUARD_BYTES, region_top, &range)) {
            crabitMspPaint(range.bottom, range.painted_top);
            s_range = range;
            s_painted = 1;
        }
    }

    __set_PRIMASK(primask);
}

int CrabitMspProbe_Sample(CrabitMspWatermark* out) {
    if (!out) return 0;
    if (!s_painted) {
        crabitMspWatermark(0, out);
        return 0;
    }
    return crabitMspWatermark(&s_range, out);
}

#endif // CRABIT_MSP_PROBE

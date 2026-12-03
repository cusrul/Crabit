#ifndef CRABIT_SDK_VERIFY_OBSERVER_H
#define CRABIT_SDK_VERIFY_OBSERVER_H

// Development-only bridge between an instrumented bundled SDK App and the
// STM32 runtime proof.
//
// This header is included by an App only when the firmware build defines
// CRABIT_SDK_VERIFY.  A normal preview or product build never sees it, so the
// App source and behaviour stay unchanged there.
//
// The App calls reportDashboardSamples() on the UI task, immediately after its
// display model consumed one typed sample set.  The proof accepts the call only
// while it owns the launched page and only after that page has been entered;
// calls from onCreate, from another page, or from a non-owner are ignored.

#include "crabit/sensors.h"

namespace crabit {
namespace sdk {
namespace internal {

// `owner` must be the exact App instance whose page the proof entered.  The
// three samples must be the same objects passed to the display model, not a
// second read or a host-provided value.
void reportDashboardSamples(const Application* owner,
                            const sensors::AccelerationSample& acceleration,
                            const sensors::PressureSample& pressure,
                            const sensors::TemperatureSample& temperature);

} // namespace internal
} // namespace sdk
} // namespace crabit

#endif // CRABIT_SDK_VERIFY_OBSERVER_H

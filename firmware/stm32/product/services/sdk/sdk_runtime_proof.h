#ifndef CRABIT_SDK_RUNTIME_PROOF_H
#define CRABIT_SDK_RUNTIME_PROOF_H

// Development-only runtime proof for the one SDK App compiled into the firmware.
//
// This is not part of the public SDK and is compiled only when the build
// supplies a 32-hex CRABIT_SDK_VERIFY_BUILD_ID (see firmware/stm32/CMakeLists.txt).
// A build without that identity has no diagnostic command and no proof state.
//
// One CDC request starts one bounded session on the UI task:
//
//   request  CRABIT:SDK:VERIFY:<32 lowercase build hex> <8 hex nonce>
//   reply    CRABIT:SDK:VERIFY <nonce> QUEUED | BUSY | UNAVAILABLE
//   report   CRABIT:SDK:PROOF <nonce> step=arm|enter|input|update|exit|root|done ...
//
// An instrumented bundled App may additionally report the exact typed sensor
// samples its display model consumed.  The proof accepts such a report only
// after it owns the launched page, then replaces the Timer-style input/update
// stages with the Dashboard contract:
//
//   report   ... step=arm|enter|frame|accel|pressure|temperature|exit|root|done
//
// If no post-entry observation arrives, the proof keeps the Timer path and
// never invents a Dashboard stage; the host selects the Dashboard contract
// explicitly.  Selecting the Dashboard branch never depends on the App ID.
//
// Entry calls the same launchSelectedApp() the launcher's "SDK APP" menu item
// calls.  Input is the same UIEvent the WindowManager receives from its
// InputDriver, delivered through WindowManager::dispatchEvent(), so the real
// Widget/Button handlers run.  Exit is the existing system BACK path
// (AppManager::exitCurrentApp).  A successful "update" step is measured from
// the panel buffer changing on its own after the injected OK, not from a test
// hook inside the App.
// The arm and root lines may both include memory snapshots. Stack and RTOS
// heap low-water values are since boot; root also includes the UI pool's
// minimum free payload between the arm and root snapshots.
//
// The proof never writes Flash, settings or App storage, never moves BW16,
// UART, display, power or input ownership. It can use the existing screen-only
// diagnostic wake after entry admission, never deep-sleep or fault recovery.
// The host decides pass or
// fail; firmware never retries a failed session and never reports success for
// a step it did not observe.

#include <stdint.h>

#ifdef __cplusplus

#include <NanoUI/NanoUI.h>

namespace Crabit {
namespace SdkRuntimeProof {

struct MemorySample {
    uint32_t ui_free;
    uint32_t ui_largest;
    uint32_t rtos_free;
    uint32_t rtos_min;
    uint32_t stack_min;
    uint32_t ui_min;
};

// Platform callbacks.  All run on the UI task, in the normal UI iteration.
struct Port {
    // nullptr when only the root page is open and the SDK App may be entered,
    // otherwise a short lowercase reason token (usb, uart, bw16, ...).
    const char* (*enterGate)();
    // nullptr while the session may keep drawing, otherwise the abort reason.
    const char* (*runGate)();
    // Digest of the current panel buffer. Equal values mean nothing repainted.
    uint32_t (*frameDigest)();
    // One non-blocking CDC write.  False means busy; the proof retries briefly
    // and then drops the line rather than delaying the UI.
    bool (*send)(const char* line, uint16_t length);
    // Optional, once after arm admission. nullptr result means screen ready.
    const char* (*prepareScreen)();
    // Optional, before launch and after root restoration; all units are bytes.
    // beginSession resets the UI pool low-water mark to the entry baseline.
    MemorySample (*sampleMemory)(bool beginSession);
};

// Installed once by the platform port before the UI loop starts.
void install(const Port& port);

// True when a build identity and a port are present.
bool available();

// One step of the active session; call once per normal UI iteration.
void tick(WindowManager& window);

const char* appId();
const char* buildId();

} // namespace SdkRuntimeProof
} // namespace Crabit

extern "C" {
#endif

enum {
    CRABIT_SDK_VERIFY_QUEUED = 0,
    CRABIT_SDK_VERIFY_BUSY = 1,
    CRABIT_SDK_VERIFY_UNAVAILABLE = 2
};

// Existing USB diagnostic dispatcher, UI task only.  The 8-hex text nonce is
// parsed by the dispatcher; the value is the whole session identity.
// Queues at most one session and never starts work from the USB interrupt.
uint8_t CrabitSdkVerify_Request(uint32_t nonce);

#ifdef __cplusplus
}
#endif

#endif // CRABIT_SDK_RUNTIME_PROOF_H

// STM32 port for the development-only SDK App runtime proof.
//
// Entry never boots, stops or hands over BW16, never claims the UART, and never
// writes Flash. Screen preparation reuses the existing USB diagnostic wake
// after checking the same BW16 owner conditions.

#include "sdk_runtime_proof_stm32.h"

#include "sdk_runtime_proof.h"

#include "NanoUI/NanoUI.h"

#include "ameba_session.h"
#include "app_real/components/bw16_power_state.h"
#include "companion_ble.h"
#include "display.h"
#include "sys_power.h"
#include "uart_owner.h"
#include "usb.h"

extern WindowManager wm;
extern STM32Canvas oled;
extern volatile bool g_coproc_active;

#ifndef CRABIT_SDK_VERIFY
#error "sdk_runtime_proof_stm32.cpp requires CRABIT_SDK_VERIFY"
#endif

namespace Crabit {
namespace SdkRuntimeProof {
namespace {

// The panel buffer is the SSD1306 page layout owned by STM32Canvas.
constexpr size_t kFrameBytes = 1024;

// Conditions that must hold before the SDK App may replace the root page.
const char* enterGate() {
    if (!Usb::configured())
        return "usb";
    if (!UartOwner_Normal())
        return "uart";
    if (Crabit::amebaSessionActive() || g_coproc_active)
        return "bw16";
    if (Crabit::CompanionBle::hardwareActive() || Crabit::CompanionBle::hardwareTransitioning())
        return "bw16";
    if (AppManager::frameAppActive())
        return "frame_app";
    if (Crabit::Bw16Power::availability() != Crabit::Bw16Power::Availability::Off)
        return "bw16";
    if (!Display::ready())
        return "display";
    return nullptr;
}

const char* prepareScreen() {
    return SysPower::prepareDiagnosticUi() ? nullptr : "screen";
}

// Same normal-ownership conditions, re-read before every visible step.
const char* runGate() {
    if (const char* reason = enterGate())
        return reason;
    if (!SysPower::isActive())
        return "screen";
    return nullptr;
}

// FNV-1a over the live panel buffer.  Only equality matters: a different value
// means the App repainted different pixels, which is the measurable update.
uint32_t frameDigest() {
    const uint8_t* buffer = oled.pixels();
    uint32_t hash = 2166136261u;
    for (size_t i = 0; i < kFrameBytes; ++i) {
        hash ^= buffer[i];
        hash *= 16777619u;
    }
    return hash;
}

bool sendLine(const char* text, uint16_t length) {
    return Usb::transmit(reinterpret_cast<const uint8_t*>(text), length);
}

} // namespace

void installStm32Port() {
    const Port port{enterGate, runGate, frameDigest, sendLine, prepareScreen, sampleUiMemory};
    install(port);
}

} // namespace SdkRuntimeProof
} // namespace Crabit

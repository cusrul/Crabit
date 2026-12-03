#include "bw16_usb_bridge_control.h"

#include <stdio.h>
#include <string.h>

#include "main.h"
#include "uart_owner.h"
#include "usb.h"
#include "usb_keyboard.h"
#include "../NanoUI/app_real/components/bw16_power_state.h"

extern "C" bool BW16_Dedicated_Bridge();

namespace {
constexpr uint32_t kRequestLifetimeMs = 2000;
constexpr uint32_t kReplyTimeoutMs = 500;
constexpr char kControlReply[] = "CRABIT:BW16:CONTROL 1\n";
char pending_nonce[9];
uint32_t requested_at;
char session_nonce[9];
volatile bool probe_pending;
volatile uint32_t probe_started;
bool enter_armed;
uint32_t armed_at;
// BREAK is latched by the USB ISR. Only the task can arm a software session.
volatile bool break_armed;
volatile bool exit_lines;
volatile bool exit_requested;

bool transmit(const char* text, uint16_t length, bool raw) {
    const auto* line = reinterpret_cast<const uint8_t*>(text);
    const uint32_t started = HAL_GetTick();
    do {
        if (!Usb::configured()) return false;
        if (raw ? Usb::transmitBridge(line, length) : Usb::transmit(line, length)) return true;
        HAL_Delay(1);
    } while (HAL_GetTick() - started < kReplyTimeoutMs);
    return false;
}

bool reply(const char* status, bool raw = false) {
    char line[40];
    const int length = snprintf(line, sizeof(line), "CRABIT:BW16:%s %s\n", status, session_nonce);
    if (length <= 0 || length >= static_cast<int>(sizeof(line))) return false;
    return transmit(line, static_cast<uint16_t>(length), raw);
}
}

void BW16_UsbBridgeRequest(const char* nonce) {
    // The diagnostic parser calls this with IRQs masked. Keep a single
    // short-lived request; never run hardware work from the USB receive path.
    if (!enter_armed || HAL_GetTick() - armed_at >= kRequestLifetimeMs ||
        pending_nonce[0] != '\0') return;
    enter_armed = false;
    memcpy(pending_nonce, nonce, sizeof(pending_nonce));
    requested_at = HAL_GetTick();
}

void BW16_UsbBridgeCancelPending() {
    const uint32_t mask = __get_PRIMASK();
    __disable_irq();
    pending_nonce[0] = '\0';
    probe_pending = false;
    enter_armed = false;
    __set_PRIMASK(mask);
}

void BW16_UsbBridgeControlLines(uint16_t value) {
    exit_lines = break_armed && value == 1u;  // CDC bit 0 DTR, bit 1 RTS
}

void BW16_UsbBridgeBreak(uint16_t value) {
    if (value == 0) return;
    if (break_armed && exit_lines) exit_requested = true;
    else if (UartOwner_Normal() && !probe_pending) {
        probe_started = HAL_GetTick();
        probe_pending = true;
    }
}

bool BW16_UsbBridgeReady() {
    if (!BW16_UsbBridgeAutomatic()) return true;
    exit_lines = false;
    break_armed = true;
    if (reply("READY", true)) return true;
    break_armed = false;
    return false;
}

bool BW16_UsbBridgeAutomatic() {
    return session_nonce[0] != '\0';
}

bool BW16_UsbBridgeExitRequested() {
    return exit_requested;
}

bool BW16_UsbBridgeMayStart() {
    const uint32_t mask = __get_PRIMASK();
    __disable_irq();
    const uint32_t now = HAL_GetTick();
    const bool reserved = (enter_armed && now - armed_at < kRequestLifetimeMs) ||
                          (pending_nonce[0] != '\0' && now - requested_at < kRequestLifetimeMs);
    __set_PRIMASK(mask);
    return session_nonce[0] != '\0' || !reserved;
}

void BW16_UsbBridgePoll() {
    const uint32_t mask = __get_PRIMASK();
    __disable_irq();
    const bool valid = pending_nonce[0] != '\0' &&
                       HAL_GetTick() - requested_at < kRequestLifetimeMs;
    if (valid) memcpy(session_nonce, pending_nonce, sizeof(session_nonce));
    pending_nonce[0] = '\0';
    const bool probe = probe_pending && HAL_GetTick() - probe_started < kReplyTimeoutMs;
    probe_pending = false;
    if (!valid && probe && Usb::configured() && UartOwner_Normal()) {
        // Arm before sending proof, and enqueue with IRQs still masked so a USB
        // reset cannot separate the proof from the corresponding permission.
        armed_at = HAL_GetTick();
        enter_armed = Usb::transmit(reinterpret_cast<const uint8_t*>(kControlReply),
                                    sizeof(kControlReply) - 1);
        // An older CDC IN transfer may still be completing.
        if (!enter_armed) probe_pending = true;
    }
    __set_PRIMASK(mask);
    if (!valid) return;

    if (Usb::configured()) {
        using Crabit::Bw16Power::Availability;
        if (!UartOwner_Normal() || CrabitUsb_KeyboardBusy() ||
            Crabit::CompanionBle::hardwareActive() || Crabit::CompanionBle::hardwareTransitioning()) {
            reply("BUSY");
        } else {
            const auto power = Crabit::Bw16Power::availability();
            if (power != Availability::Off) {
                reply(power == Availability::Running ? "BUSY" : "FAILED");
            } else if (Usb::configured()) {
                exit_requested = false;
                const bool restored = BW16_Dedicated_Bridge();
                break_armed = false;
                exit_lines = false;
                const bool host_exit = exit_requested;
                exit_requested = false;
                // The existing power-down API has no status. Check the
                // rail before telling the host this off-to-off cycle is done.
                reply(host_exit && restored && Crabit::Bw16Power::availability() == Availability::Off
                          ? "EXITED" : "FAILED");
            }
        }
    }
    session_nonce[0] = '\0';
}

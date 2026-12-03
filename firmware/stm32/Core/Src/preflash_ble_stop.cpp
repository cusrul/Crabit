#include "preflash_ble_stop.h"

#include <stdio.h>
#include <string.h>

#include "companion_ble.h"
#include "main.h"
#include "uart_owner.h"
#include "usb.h"
#include "usb_keyboard.h"

namespace {
constexpr uint32_t kRequestLifetimeMs = 2000;
// The reply is one short line. Retry it on later UI polls instead of waiting
// for a previous CDC IN transfer; the host fails closed if it never arrives.
constexpr uint32_t kReplyLifetimeMs = 200;

char pending_nonce[9];
uint32_t requested_at;
volatile uint32_t cancel_generation;
volatile bool pending;

char reply_line[48];
uint16_t reply_length;
uint32_t reply_started;
uint32_t reply_generation;
volatile bool reply_pending;

void clear_reply_locked() {
    reply_pending = false;
    reply_length = 0;
}

void clear_reply() {
    const uint32_t mask = __get_PRIMASK();
    __disable_irq();
    clear_reply_locked();
    __set_PRIMASK(mask);
}

void queue_reply(const char* nonce, const char* status, uint32_t generation) {
    char line[sizeof(reply_line)];
    const int length = snprintf(line, sizeof(line), "CRABIT:PREFLASH:BLE %s %s\n", nonce, status);
    if (length <= 0 || length >= static_cast<int>(sizeof(line)))
        return;
    const uint32_t mask = __get_PRIMASK();
    __disable_irq();
    // One request and one reply slot: a new host request waits for the bounded
    // reply window instead of replacing an answer that is already in flight.
    // A request canceled after the snapshot is never answered.
    if (!reply_pending && cancel_generation == generation) {
        memcpy(reply_line, line, static_cast<size_t>(length));
        reply_length = static_cast<uint16_t>(length);
        reply_started = HAL_GetTick();
        reply_generation = generation;
        reply_pending = true;
    }
    __set_PRIMASK(mask);
}

void flush_reply_once() {
    // Usb::transmit copies the line into the driver's own TX buffer before it
    // starts the IN transfer, so reply_line may be reused immediately. This is
    // one nonblocking attempt; a busy IN transfer is retried by a later poll.
    const uint32_t mask = __get_PRIMASK();
    __disable_irq();
    const bool queued = reply_pending;
    const uint32_t started = reply_started;
    const uint32_t generation = reply_generation;
    __set_PRIMASK(mask);
    if (!queued)
        return;
    if (generation != cancel_generation || HAL_GetTick() - started >= kReplyLifetimeMs) {
        clear_reply();
        return;
    }
    if (!Usb::configured())
        return;
    // Check cancellation and start the copied IN transfer in one critical
    // section so a USB reset cannot separate the answer from its permission.
    const uint32_t tx_mask = __get_PRIMASK();
    __disable_irq();
    if (generation == cancel_generation &&
        Usb::transmit(reinterpret_cast<const uint8_t*>(reply_line), reply_length)) {
        clear_reply_locked();
    }
    __set_PRIMASK(tx_mask);
}
}  // namespace

void PreflashBleStop_Request(const char* nonce) {
    // The diagnostic parser calls this with IRQs masked. Keep one short-lived
    // request; the UI task performs every session, UI and reply operation.
    const uint32_t mask = __get_PRIMASK();
    __disable_irq();
    if (!pending && !reply_pending) {
        memcpy(pending_nonce, nonce, sizeof(pending_nonce) - 1u);
        pending_nonce[sizeof(pending_nonce) - 1u] = '\0';
        requested_at = HAL_GetTick();
        pending = true;
    }
    __set_PRIMASK(mask);
}

void PreflashBleStop_Cancel(void) {
    const uint32_t mask = __get_PRIMASK();
    __disable_irq();
    pending = false;
    pending_nonce[0] = '\0';
    clear_reply_locked();
    ++cancel_generation;
    __set_PRIMASK(mask);
}

void PreflashBleStop_Poll(void) {
    flush_reply_once();
    {
        const uint32_t mask = __get_PRIMASK();
        __disable_irq();
        const bool queued = reply_pending;
        __set_PRIMASK(mask);
        // Keep the one reply slot ordered ahead of any new request.
        if (queued)
            return;
    }

    // Snapshot the nonce, timestamp and cancel generation together. A request
    // accepted in between must not change the age or validity of this one.
    char nonce[sizeof(pending_nonce)];
    uint32_t snapshot_at;
    uint32_t snapshot_generation;
    const uint32_t mask = __get_PRIMASK();
    __disable_irq();
    const bool requested = pending;
    if (requested) {
        memcpy(nonce, pending_nonce, sizeof(nonce));
        snapshot_at = requested_at;
        snapshot_generation = cancel_generation;
        pending_nonce[0] = '\0';
        pending = false;
    }
    __set_PRIMASK(mask);
    if (!requested)
        return;

    // USB reset or ownership loss after the request: drop it instead of
    // answering or acting on a request from a connection that no longer exists.
    if (snapshot_generation != cancel_generation)
        return;
    if (!Usb::configured())
        return;
    if (snapshot_generation != cancel_generation)
        return;

    if (HAL_GetTick() - snapshot_at >= kRequestLifetimeMs) {
        queue_reply(nonce, "REFUSED", snapshot_generation);
        flush_reply_once();
        return;
    }

    // Same normal-owner inputs the existing DFU and BW16 bridge gates use. A
    // request while another exclusive owner holds the stream is not actionable.
    if (!UartOwner_Normal() || CrabitUsb_KeyboardBusy() || !Crabit::CompanionBle::bound()) {
        queue_reply(nonce, "REFUSED", snapshot_generation);
        flush_reply_once();
        return;
    }
    if (!Crabit::CompanionBle::hardwareActive() && !Crabit::CompanionBle::hardwareTransitioning()) {
        queue_reply(nonce, "OFF", snapshot_generation);  // Idempotent: no stop, power or UI call.
        flush_reply_once();
        return;
    }
    if (Crabit::CompanionBle::hardwareTransitioning()) {
        // Startup, stop and failure transitions own their own completion; do
        // not inject a second request into them.
        queue_reply(nonce, "BUSY", snapshot_generation);
        flush_reply_once();
        return;
    }
    // Existing UI-task graceful stop. Its guard order, deadlines, UART STOP and
    // power sequencing stay unchanged; this call only asks for that stop.
    if (snapshot_generation != cancel_generation)
        return;
    if (!Crabit::CompanionBle::stop()) {
        queue_reply(nonce, "REFUSED", snapshot_generation);
        flush_reply_once();
        return;
    }
    // Confirm cancellation did not arrive while the session was being asked to
    // stop; the stop itself already belongs to the existing companion owner.
    if (snapshot_generation != cancel_generation)
        return;
    queue_reply(nonce, "BUSY", snapshot_generation);
    flush_reply_once();
}

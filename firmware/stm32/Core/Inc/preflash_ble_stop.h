#pragma once

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/*
 * Development-only managed pre-flash BLE stop.
 *
 * The host asks the normal-owner CDC endpoint for one explicit answer before it
 * starts an STM32 ROM DFU handoff or the BW16 flash bridge:
 *
 *   CRABIT:PREFLASH:BLE <8-hex nonce>
 *   CRABIT:PREFLASH:BLE <8-hex nonce> OFF|BUSY|REFUSED
 *
 * OFF     companion BLE is not active and not transitioning; repeating the
 *         request answers OFF again without touching radio or power.
 * BUSY    a graceful stop was just requested, or an existing BLE transition
 *         owns completion. The host must not proceed and may ask again.
 * REFUSED the normal owner, USB keyboard or companion ports cannot accept the
 *         request, or the existing companion stop refused; the host must not
 *         proceed.
 *
 * This module never calls a power, GPIO, BOOT, AXP or UART API and never
 * bypasses the companion module. A BUSY answer only requests the same UI-task
 * CompanionBle::stop() the user-facing control uses; its unchanged transition
 * and deadlines keep owning the physical stop. A missing OFF is never treated
 * as success by the host.
 *
 * The reply is queued into one bounded slot and tried once per UI poll. A busy
 * CDC IN transfer is retried by a later poll; the module never waits, loops or
 * calls HAL_Delay around the UI/I2C task. Usb::transmit copies the line into
 * the USB driver buffer before starting the transfer, so the line can be
 * released as soon as the call returns.
 */

/* CDC parser, IRQ masked: one bounded request, no hardware or UI work. */
void PreflashBleStop_Request(const char* nonce);

/* USB reset: drop a request or unsent reply and invalidate any in-progress
 * snapshot whose answer has not been produced yet. */
void PreflashBleStop_Cancel(void);

/* UI task only: one nonblocking reply attempt, then answer one pending request
 * once, outside the parser's mask. Never waits for a CDC IN transfer. */
void PreflashBleStop_Poll(void);

#ifdef __cplusplus
}
#endif

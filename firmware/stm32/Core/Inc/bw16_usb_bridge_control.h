#pragma once

#include <stdint.h>
#include <stdbool.h>

#if CRABIT_BW16_USB_BRIDGE_CONTROL
#ifdef __cplusplus
extern "C" {
#endif

// The diagnostic parser supplies a validated, null-terminated nonce.
void BW16_UsbBridgeRequest(const char* nonce);
void BW16_UsbBridgeCancelPending(void);
// USB IRQ only. BREAK probes in normal mode; during an automatic bridge it
// can request exit only with a fresh DTR-on/RTS-off control-line request.
void BW16_UsbBridgeControlLines(uint16_t value);
void BW16_UsbBridgeBreak(uint16_t value);
// UI task, with its existing I2C lock held.
void BW16_UsbBridgePoll(void);

// Bridge owner task, after UART setup and before any raw CDC forwarding.
bool BW16_UsbBridgeReady(void);
bool BW16_UsbBridgeAutomatic(void);
bool BW16_UsbBridgeExitRequested(void);
// Prevent a button press racing the short USB entry reservation.
bool BW16_UsbBridgeMayStart(void);

#ifdef __cplusplus
}
#endif
#endif

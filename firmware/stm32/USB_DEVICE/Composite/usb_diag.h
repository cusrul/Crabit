#ifndef CRABIT_USB_DIAG_H
#define CRABIT_USB_DIAG_H
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif
/* RX/reset run in USB IRQ; Tick runs in the existing UI task. */
void CrabitUsb_DiagReceive(const uint8_t *bytes, uint32_t length);
void CrabitUsb_DiagReset(void);
void CrabitUsb_DiagTick(void);
#if CRABIT_DIAG_UI_START
/* UI owner only; returns one request after its acknowledgement is accepted by CDC. */
uint8_t CrabitUsb_DiagTakeUiStart(uint32_t *token);
#endif
#if CRABIT_SDK_CDC_INPUT
enum {
  CRABIT_BW16_KEY_NONE, CRABIT_BW16_KEY_UP, CRABIT_BW16_KEY_DOWN,
  CRABIT_BW16_KEY_OK, CRABIT_BW16_KEY_BACK
};
/* UI-task only. The session is not eligible for input until correlated UI_READY. */
uint8_t CrabitUsb_DiagTakeBw16Start(uint32_t *token);
uint8_t CrabitUsb_DiagBw16SessionValid(uint32_t token);
void CrabitUsb_DiagBw16Ready(uint32_t token);
uint8_t CrabitUsb_DiagTakeBw16Key(uint32_t token);
void CrabitUsb_DiagEndBw16Session(uint32_t token);
/* STM32-side menu session: no App is launched; keys go to the live UI task. */
uint8_t CrabitUsb_DiagTakeUiKey(uint8_t *key);
uint8_t CrabitUsb_DiagUiSessionValid(void);
uint32_t CrabitUsb_DiagUiSessionToken(void);
void CrabitUsb_DiagEndUiSession(uint32_t token);
#endif
uint16_t CrabitWakeHistory_Read(char *out, uint16_t capacity, uint32_t index);
#ifdef __cplusplus
}
#endif
#endif

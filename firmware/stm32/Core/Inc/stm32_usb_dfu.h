#pragma once

#include <stdint.h>

#ifndef CRABIT_BENCH_IWDG
#define CRABIT_BENCH_IWDG 0
#endif

#ifdef __cplusplus
extern "C" {
#endif

void CrabitDfu_EarlyBoot(void);
/* CDC parser: short operations under its existing IRQ mask. */
void CrabitDfu_Arm(const char* nonce);
void CrabitDfu_Request(const char* nonce);
void CrabitDfu_Cancel(void);
/* Read-only snapshot; use under the parser's IRQ mask. */
const char* CrabitDfu_Status(void);
/* UI task, with the I2C lock, before any new BW16 work. */
void CrabitDfu_Poll(void);
#if CRABIT_BENCH_IWDG
/* Explicit one-shot bench fault; same admission gates as Request, no reset ticket. */
void CrabitDfu_RequestWdt(const char* nonce);
/* Read-only resident recovery marker (BKP3R), never cleared by the app. */
uint32_t CrabitDfu_IwdgMarker(void);
#endif

#ifdef __cplusplus
}
#endif

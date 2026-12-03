#pragma once

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* The cursor is the last record consumed, or zero for the oldest available. */
uint16_t CrabitDiag_Read(char* out, uint16_t capacity, const char* nonce, uint32_t cursor);

#ifdef __cplusplus
}
#endif

#pragma once

#include <stdint.h>

/*
 * Shared commit-record contract between the resident boot stage and host
 * tooling. The record lives at the start of the 2 KiB commit page and is
 * written only after the application bytes have been read back exactly.
 *
 * CRC is the STM32 CRC unit's default CRC-32 (poly 0x04C11DB7, init
 * 0xFFFFFFFF, MSB-first, no input/output reflection, no final xor). The
 * application CRC covers its bytes padded with 0xFF to a 32-bit boundary.
 */
#define CRABIT_BOOT_MAGIC 0x31424352u /* "RCB1" */
#define CRABIT_BOOT_VERSION 1u
#define CRABIT_BOOT_FLAG_VALID 1u
#define CRABIT_BOOT_RECORD_WORDS 8u
#define CRABIT_BOOT_RECORD_BYTES (CRABIT_BOOT_RECORD_WORDS * 4u)
#define CRABIT_BOOT_CRC_WORDS 7u

#define CRABIT_APP_BASE 0x08004800u
#define CRABIT_APP_END 0x0803C000u
#define CRABIT_COMMIT_BASE 0x08004000u
#define CRABIT_FLASH_PAGE 0x800u

typedef struct {
    uint32_t magic;
    uint32_t version;
    uint32_t app_bytes;
    uint32_t app_crc;
    uint32_t initial_msp;
    uint32_t reset_vector;
    uint32_t flags;
    uint32_t record_crc;
} CrabitBootRecord;

#if defined(__cplusplus)
static_assert(sizeof(CrabitBootRecord) == CRABIT_BOOT_RECORD_BYTES,
              "commit record must be exactly eight words");
#else
_Static_assert(sizeof(CrabitBootRecord) == CRABIT_BOOT_RECORD_BYTES,
               "commit record must be exactly eight words");
#endif

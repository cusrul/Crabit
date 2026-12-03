/*
 * Data-only identity for the offline A7 three-page pair. It changes no
 * hardware, boot, watchdog, USB or power behavior and is never read at
 * runtime. The offline ELF extractor and the build receipt use these strings
 * to distinguish the update and rollback artifacts by role and build ID.
 */
#include <stdint.h>

#ifndef CRABIT_A7_OFFLINE_ROLE
#error "The A7 offline layout requires an explicit update or rollback role"
#endif
#ifndef CRABIT_A7_OFFLINE_BUILD_ID
#error "The A7 offline layout requires a 32-character lowercase hex build ID"
#endif

__attribute__((used, section(".rodata.crabit_a7_identity")))
const char crabit_a7_offline_role[] = CRABIT_A7_OFFLINE_ROLE;

__attribute__((used, section(".rodata.crabit_a7_identity")))
const char crabit_a7_offline_build_id[] = CRABIT_A7_OFFLINE_BUILD_ID;

__attribute__((used, section(".rodata.crabit_a7_identity")))
const uint32_t crabit_a7_offline_layout_version = 3u;

#ifdef CRABIT_A7_SDK_UPDATE
__attribute__((used, section(".rodata.crabit_a7_identity")))
const char crabit_a7_sdk_update[] = "CRABIT-A7-SDK-UPDATE-v1";
#endif

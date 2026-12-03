#ifndef CRABIT_APP_KV_SNAPSHOT_H
#define CRABIT_APP_KV_SNAPSHOT_H

#include <stdbool.h>
#include <stdint.h>

enum { APP_KV_PAGE_BYTES = 2048, APP_KV_QUOTA = 256, APP_KV_ID_BYTES = 48 };

typedef enum {
    APP_KV_READ_OK, APP_KV_READ_UNREADABLE, APP_KV_READ_IO,
} AppKvReadResult;

/* Private backend. UNREADABLE means a fault conclusively isolated to this
 * slot with the peer still safe to read; use IO for every unknown failure.
 * Callers serialize operations and supply two provisioned
 * pages. A failed operation may have changed any part of its requested range.
 * Program takes exactly one 8-byte granule; no other pages may be affected. */
typedef struct {
    void *context;
    AppKvReadResult (*read)(void *, unsigned page, unsigned offset, void *, unsigned length);
    bool (*erase)(void *, unsigned page);
    bool (*program)(void *, unsigned page, unsigned offset, const void *);
} AppKvFlash;

typedef enum {
    APP_KV_OK, APP_KV_NOT_FOUND, APP_KV_INVALID, APP_KV_FULL,
    APP_KV_FOREIGN, APP_KV_CORRUPT, APP_KV_IO, APP_KV_RECOVERED,
} AppKvResult;

/* One opaque, bounded KV snapshot for the one linked App. Another App ID
 * cannot read or replace a committed snapshot. RECOVERED returns readable
 * data, possibly stale; put refuses with IO rather than modifying either slot.
 * APP_KV_IO after the commit attempt is ambiguous: read back to resolve it. */
AppKvResult app_kv_get(const AppKvFlash *, const char *id, void *dst,
                       unsigned capacity, unsigned *length);
AppKvResult app_kv_put(const AppKvFlash *, const char *id, const void *src,
                       unsigned length);

#endif

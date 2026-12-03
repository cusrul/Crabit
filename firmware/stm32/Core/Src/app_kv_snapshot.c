#include "app_kv_snapshot.h"

#include <stddef.h>
#include <string.h>

/* Private little-endian v1 encoding. The commit marker occupies a separate
 * program granule; it is never included in a body download. */
typedef struct {
    uint32_t sequence;
    uint32_t length;
    char id[APP_KV_ID_BYTES];
    uint8_t data[APP_KV_QUOTA];
    uint32_t format;
    uint32_t crc;
} Record;

enum { GRANULE = 8, FORMAT_V1 = 0x31564b41 };
static const uint8_t commit[GRANULE] = {0x43, 0x52, 0x41, 0x42, 0x4b, 0x56, 0x31, 0x3c};
_Static_assert(sizeof(Record) == 320 && offsetof(Record, crc) == 316, "v1 format");
_Static_assert(sizeof(Record) + sizeof(commit) <= APP_KV_PAGE_BYTES, "record must fit");

static uint32_t crc_body(const Record *record)
{
    const uint8_t *p = (const uint8_t *)record;
    uint32_t crc = UINT32_MAX;
    for (unsigned i = 0; i < offsetof(Record, crc); ++i) {
        crc ^= p[i];
        for (unsigned bit = 0; bit < 8; ++bit)
            crc = (crc >> 1) ^ (0xedb88320u & (0u - (crc & 1u)));
    }
    return ~crc;
}

static unsigned id_length(const char *id)
{
    if (!id || *id < 'a' || *id > 'z') return 0;
    unsigned n = 1;
    while (n < APP_KV_ID_BYTES && id[n]) {
        const char c = id[n++];
        if (!(c >= 'a' && c <= 'z') && !(c >= '0' && c <= '9') && c != '_' && c != '-')
            return 0;
    }
    return id[n] ? 0 : n;
}

static bool owns(const Record *record, const char *id, unsigned n)
{
    return !memcmp(record->id, id, n) &&
           (n == APP_KV_ID_BYTES || record->id[n] == '\0');
}

static AppKvResult scan(const AppKvFlash *flash, Record *out, unsigned *active)
{
    uint8_t mark[GRANULE];
    Record candidate;
    bool damaged = false, unreadable = false;
    *active = 2;
    for (unsigned page = 0; page < 2; ++page) {
        AppKvReadResult result = flash->read(flash->context, page, sizeof(candidate),
                                             mark, sizeof(mark));
        if (result == APP_KV_READ_OK) {
            if (memcmp(mark, commit, sizeof(mark))) continue;
            result = flash->read(flash->context, page, 0, &candidate, sizeof(candidate));
        }
        if (result == APP_KV_READ_UNREADABLE) {
            unreadable = true;
            continue;
        }
        if (result != APP_KV_READ_OK) return APP_KV_IO;
        if (candidate.crc != crc_body(&candidate)) {
            damaged = true;
            continue;
        }
        // Preserve a validly checksummed but unsupported record, even if the
        // other page still has a readable v1 snapshot.
        if (candidate.format != FORMAT_V1 || candidate.length > APP_KV_QUOTA)
            return APP_KV_CORRUPT;
        if (*active < 2) {
            if (memcmp(candidate.id, out->id, sizeof(candidate.id))) return APP_KV_CORRUPT;
            if (out->sequence == candidate.sequence + 1u) continue;
            if (candidate.sequence != out->sequence + 1u) return APP_KV_CORRUPT;
        }
        *out = candidate;
        *active = page;
    }
    if (*active < 2) return unreadable || damaged ? APP_KV_RECOVERED : APP_KV_OK;
    if (unreadable) return APP_KV_IO;
    return damaged ? APP_KV_CORRUPT : APP_KV_NOT_FOUND;
}

AppKvResult app_kv_get(const AppKvFlash *flash, const char *id, void *dst,
                      unsigned capacity, unsigned *length)
{
    const unsigned n = id_length(id);
    if (!n || !length || (!dst && capacity)) return APP_KV_INVALID;
    Record record;
    unsigned active;
    AppKvResult status = scan(flash, &record, &active);
    if (status != APP_KV_OK && status != APP_KV_RECOVERED) return status;
    if (!owns(&record, id, n)) return APP_KV_FOREIGN;
    if (record.length > capacity) return APP_KV_FULL;
    if (record.length) memcpy(dst, record.data, record.length);
    *length = record.length;
    return status;
}

AppKvResult app_kv_put(const AppKvFlash *flash, const char *id, const void *src,
                      unsigned length)
{
    const unsigned n = id_length(id);
    if (!n || (!src && length)) return APP_KV_INVALID;
    if (length > APP_KV_QUOTA) return APP_KV_FULL;
    Record record;
    unsigned active;
    AppKvResult status = scan(flash, &record, &active);
    if (status == APP_KV_RECOVERED) return APP_KV_IO;
    if (status != APP_KV_OK && status != APP_KV_NOT_FOUND) return status;
    if (status == APP_KV_OK && !owns(&record, id, n)) return APP_KV_FOREIGN;
    const unsigned target = active == 0 ? 1 : 0;
    const uint32_t sequence = status == APP_KV_OK ? record.sequence + 1u : 0;
    memset(&record, 0, sizeof(record));
    record.sequence = sequence;
    record.length = length;
    memcpy(record.id, id, n);
    if (length) memcpy(record.data, src, length);
    record.format = FORMAT_V1;
    record.crc = crc_body(&record);

    void *ctx = flash->context;
    const uint8_t *bytes = (const uint8_t *)&record;
    uint8_t check[GRANULE];
    if (!flash->erase(ctx, target)) return APP_KV_IO;
    // Ensure a stale marker cannot make an uncommitted body visible.
    if (flash->read(ctx, target, sizeof(record), check, sizeof(check)) != APP_KV_READ_OK)
        return APP_KV_IO;
    for (unsigned i = 0; i < sizeof(check); ++i)
        if (check[i] != 0xff) return APP_KV_IO;
    for (unsigned i = 0; i < sizeof(record); i += GRANULE)
        if (!flash->program(ctx, target, i, bytes + i)) return APP_KV_IO;
    for (unsigned i = 0; i < sizeof(record); i += GRANULE)
        if (flash->read(ctx, target, i, check, sizeof(check)) != APP_KV_READ_OK ||
            memcmp(check, bytes + i, sizeof(check))) return APP_KV_IO;
    if (!flash->program(ctx, target, sizeof(record), commit) ||
        flash->read(ctx, target, sizeof(record), check, sizeof(check)) != APP_KV_READ_OK ||
        memcmp(check, commit, sizeof(check))) return APP_KV_IO;
    return APP_KV_OK;
}

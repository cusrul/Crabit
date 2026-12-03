#ifndef CRABIT_SDK_STORAGE_H
#define CRABIT_SDK_STORAGE_H

#include <stdint.h>

namespace crabit {
namespace sdk {
namespace storage {

// SDK interface for the STM32 A7 three-page layout. One opaque
// snapshot for the linked App ID. The two KV pages do not keep a separate
// snapshot for every ID: switching IDs does not expose or overwrite the
// previous owner's data.
constexpr unsigned kQuota = 256;
enum class Result : uint8_t {
    Ok, NotSupported, NotFound, Invalid, Full, Foreign, Corrupt, Io, Busy, Recovered,
};

// UI task only, synchronous, not from paint or interrupt context.
// Recovered is a read-only success: data may be stale because a slot is damaged.
// load leaves size unchanged on failure; null data is allowed only with zero
// capacity. save accepts an empty snapshot. Io after commit is ambiguous;
// read again to determine which snapshot is visible. No implicit retries.
// Only STM32 A7 builds with the adapter enabled provide persistent storage.
#if defined(CRABIT_SDK_KV_ADAPTER_PROBE)
namespace detail {
extern "C" Result crabit_sdk_kv_load(void*, unsigned, unsigned&);
extern "C" Result crabit_sdk_kv_save(const void*, unsigned);
}
inline Result load(void* data, unsigned capacity, unsigned& size) {
    return detail::crabit_sdk_kv_load(data, capacity, size);
}
inline Result save(const void* data, unsigned size) {
    return detail::crabit_sdk_kv_save(data, size);
}
#else
inline Result load(void*, unsigned, unsigned&) { return Result::NotSupported; }
inline Result save(const void*, unsigned) { return Result::NotSupported; }
#endif

} // namespace storage
} // namespace sdk
} // namespace crabit

#endif

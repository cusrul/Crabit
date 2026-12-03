#include "crabit/storage.h"
#include "flash_store.h"

extern "C" {
#include "app_kv_snapshot.h"
}

#if !defined(CRABIT_SDK_KV_ADAPTER_PROBE) || !defined(CRABIT_SDK_APP_ID)
#error "The storage port requires the offline probe and a validated manifest ID"
#endif

namespace crabit {
namespace sdk {
namespace storage {
namespace {

constexpr uint32_t kFlashBase = 0x08000000u;
constexpr uint32_t kFirstPage = 118;
constexpr uint32_t kBase = kFlashBase + kFirstPage * APP_KV_PAGE_BYTES;
constexpr unsigned kGranule = 8;
static_assert(kBase == 0x0803B000u && kBase + 2 * APP_KV_PAGE_BYTES == 0x0803C000u,
              "must match the A7 v3 KV reservation, pages 118-119");
static_assert(kQuota == APP_KV_QUOTA, "public quota must match the snapshot");

bool inPage(unsigned page, unsigned offset, unsigned size) {
    return page < 2 && offset <= APP_KV_PAGE_BYTES && size <= APP_KV_PAGE_BYTES - offset;
}

AppKvReadResult read(void*, unsigned page, unsigned offset, void* data, unsigned size) {
    // Raw mapped Flash cannot promise recovery from an uncorrectable ECC NMI.
    return inPage(page, offset, size) &&
           FlashStore::read(kBase + page * APP_KV_PAGE_BYTES + offset, data, size) ==
               FlashStore::Result::Ok ? APP_KV_READ_OK : APP_KV_READ_IO;
}

bool erase(void* context, unsigned page) {
    return page < 2 &&
           static_cast<FlashStore::Transaction*>(context)->erasePages(kFirstPage + page, 1) ==
               FlashStore::Result::Ok;
}

bool program(void* context, unsigned page, unsigned offset, const void* data) {
    return offset % kGranule == 0 && inPage(page, offset, kGranule) &&
           static_cast<FlashStore::Transaction*>(context)->program(
               kBase + page * APP_KV_PAGE_BYTES + offset, data, kGranule) ==
               FlashStore::Result::Ok;
}

Result translate(AppKvResult result) {
    switch (result) {
        case APP_KV_OK: return Result::Ok;
        case APP_KV_NOT_FOUND: return Result::NotFound;
        case APP_KV_INVALID: return Result::Invalid;
        case APP_KV_FULL: return Result::Full;
        case APP_KV_FOREIGN: return Result::Foreign;
        case APP_KV_CORRUPT: return Result::Corrupt;
        case APP_KV_IO: return Result::Io;
        case APP_KV_RECOVERED: return Result::Recovered;
    }
    return Result::Io;
}

} // namespace

namespace detail {
extern "C" Result crabit_sdk_kv_load(void* data, unsigned capacity, unsigned& size) {
    if (!data && capacity)
        return Result::Invalid;
    if (!FlashStore::tryHoldForAppKvRead())
        return Result::Busy;
    const AppKvFlash flash{nullptr, read, nullptr, nullptr};
    const auto result = app_kv_get(&flash, CRABIT_SDK_APP_ID, data, capacity, &size);
    FlashStore::releaseAppKvRead();
    return translate(result);
}

extern "C" Result crabit_sdk_kv_save(const void* data, unsigned size) {
    if (!data && size)
        return Result::Invalid;
    if (size > kQuota)
        return Result::Full;
    // A UI caller does not wait for a competing FlashStore owner.
    FlashStore::Transaction transaction(0);
    if (!transaction.entered())
        return Result::Busy;
    if (transaction.status() != FlashStore::Result::Ok)
        return Result::Io;
    const AppKvFlash flash{&transaction, read, erase, program};
    const auto result = app_kv_put(&flash, CRABIT_SDK_APP_ID, data, size);
    return transaction.close() == FlashStore::Result::Ok ? translate(result) : Result::Io;
}
} // namespace detail
} // namespace storage
} // namespace sdk
} // namespace crabit

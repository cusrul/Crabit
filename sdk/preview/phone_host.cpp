#include "phone_fixture.h"
#include "../internal/crabit_sdk_phone_view.h"

namespace crabit {
namespace sdk {
namespace {
phone::Snapshot snapshot = phone::detail::makeSnapshot(phone::Connection::Offline, 0, 0, {});
}

namespace host {
void setPhoneFixture(phone::Connection connection, uint32_t updated_at_unix_s,
                     uint32_t now_unix_s, phone::Forecast first_day) {
    snapshot = phone::detail::makeSnapshot(connection, updated_at_unix_s, now_unix_s, first_day);
}
} // namespace host

namespace phone {
Snapshot latest() { return snapshot; }
} // namespace phone
} // namespace sdk
} // namespace crabit

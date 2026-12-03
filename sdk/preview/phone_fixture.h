#ifndef CRABIT_SDK_PHONE_FIXTURE_H
#define CRABIT_SDK_PHONE_FIXTURE_H

#include "crabit/phone.h"

namespace crabit {
namespace sdk {
namespace host {

// Host fixture only. Preview defaults to disconnected with no accepted data.
void setPhoneFixture(phone::Connection connection, uint32_t updated_at_unix_s = 0,
                     uint32_t now_unix_s = 0, phone::Forecast first_day = {});

} // namespace host
} // namespace sdk
} // namespace crabit

#endif

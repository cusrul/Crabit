#ifndef CRABIT_SDK_PHONE_VIEW_H
#define CRABIT_SDK_PHONE_VIEW_H

#include "crabit/phone.h"

namespace crabit {
namespace sdk {
namespace phone {
namespace detail {

inline Snapshot makeSnapshot(Connection connection, uint32_t updated_at_unix_s,
                             uint32_t now_unix_s, Forecast first_day) {
    Snapshot result{};
    result.connection = connection;
    if (connection == Connection::NotSupported)
        return result;
    result.updated_at_unix_s = updated_at_unix_s;
    if (!updated_at_unix_s) {
        result.weather = WeatherStatus::NoSample;
    } else if (now_unix_s < updated_at_unix_s ||
               now_unix_s - updated_at_unix_s >= kWeatherFreshnessSeconds) {
        result.weather = WeatherStatus::Stale;
    } else {
        result.weather = WeatherStatus::Fresh;
        result.first_day = first_day;
    }
    return result;
}

} // namespace detail
} // namespace phone
} // namespace sdk
} // namespace crabit

#endif

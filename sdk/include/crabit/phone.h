#ifndef CRABIT_SDK_PHONE_H
#define CRABIT_SDK_PHONE_H

#include <stdint.h>

namespace crabit {
namespace sdk {
namespace phone {

enum class Connection : uint8_t { NotSupported, Offline, Connected, Authenticated };
enum class WeatherStatus : uint8_t { NotSupported, NoSample, Fresh, Stale };

constexpr uint32_t kWeatherFreshnessSeconds = 86400;

struct Forecast {
    uint32_t date = 0;  // YYYYMMDD, first day of the accepted forecast.
    uint16_t code = 0;  // Weather interpretation code (WMO).
    int16_t low_deci_c = 0;
    int16_t high_deci_c = 0;
    uint8_t rain_percent = 0;
};

struct Snapshot {
    Connection connection = Connection::NotSupported;
    WeatherStatus weather = WeatherStatus::NotSupported;
    Forecast first_day{};  // Only meaningful when weather is Fresh.
    uint32_t updated_at_unix_s = 0;  // Accepted phone sync time, zero if absent.
};

// UI thread only. Copies existing connection state and the committed phone
// forecast. Does not connect, request sync, or change radio/power state.
// Freshness is independent of connectivity; offline can still have a forecast.
Snapshot latest();

} // namespace phone
} // namespace sdk
} // namespace crabit

#endif

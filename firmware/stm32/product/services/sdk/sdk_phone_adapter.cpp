// STM32 port for the read-only Crabit SDK phone/weather view.
//
// This adapter only copies existing state:
//   - the typed companion-link accessor (no start/stop/admission/pair change),
//   - the committed phone forecast cache in NetworkWeather (never the mutable
//     legacy Wi-Fi cache, never phoneLabel(), which advances a transaction),
//   - the STM32 RTC calendar and the offset of its latest successful write.
//
// It performs no radio, power, sensor, driver, task or storage work and never
// sends anything.  Symbol names and phone identifiers are not part of the view.
//
// Freshness
// ---------
// The accepted forecast carries the phone's UTC epoch; the RTC holds local
// wall-clock time.  The RTC runs from the uncalibrated LSI in the backup
// domain, so its calendar keeps counting through STOP2 and reset while the
// application tick does not (the STOP2 path stops TIM1 and does not compensate
// task deadlines).  Freshness therefore comes from the calendar, never uptime.
//
// Invalid/unavailable time, unknown offset and observed rollback are Stale.
// RTC drift and clock edits outside the network path can affect age accuracy.
// The forecast cache is RAM-only; reset leaves NoSample.

#include "crabit/phone.h"
#include "crabit_sdk_phone_view.h"

#include "companion_ble.h"
#include "network_weather.h"
#include "rtc.h"

namespace {

using crabit::sdk::phone::Connection;
using crabit::sdk::phone::Forecast;
using crabit::sdk::phone::Snapshot;

// Observed state for the forecast currently in the committed cache.  Static
// state is intentional: it survives app switches and is discarded on reset,
// which is why it cannot replace the RTC.
uint32_t observedForecast = 0;
uint32_t utcHighWater = 0;

int64_t daysFromCivil(int year, unsigned month, unsigned day) {
    // Howard Hinnant's civil-days algorithm; the product range is 2024..2099,
    // so int64 arithmetic cannot overflow and no fold is needed.
    const int y = year - (month <= 2 ? 1 : 0);
    const int era = (y >= 0 ? y : y - 399) / 400;
    const unsigned yoe = unsigned(y - era * 400);
    const unsigned mp = month > 2 ? month - 3u : month + 9u;
    const unsigned doy = (153u * mp + 2u) / 5u + day - 1u;
    const unsigned doe = yoe * 365u + yoe / 4u - yoe / 100u + doy;
    return int64_t(era) * 146097 + int64_t(doe) - 719468;
}

bool calendarSeconds(const RTC_TimeTypeDef& time, const RTC_DateTypeDef& date,
                     uint32_t& seconds) {
    const unsigned year = 2000u + date.Year;
    const unsigned month = date.Month, day = date.Date;
    if (year < 2024u || year > 2099u || month < 1u || month > 12u || day < 1u ||
            day > CrabitWeather::monthDays(year, month))
        return false;
    if (time.Hours > 23u || time.Minutes > 59u || time.Seconds > 59u)
        return false;
    const int64_t days = daysFromCivil(int(year), month, day);
    const int64_t value = days * 86400 + int64_t(time.Hours) * 3600 +
                          int64_t(time.Minutes) * 60 + int64_t(time.Seconds);
    if (value < 0 || value > int64_t(UINT32_MAX))
        return false;
    seconds = uint32_t(value);
    return true;
}

// RTC-derived UTC, or 0 when freshness cannot be established.
uint32_t currentUnixS(uint32_t updated_at_unix_s) {
    int16_t offset = 0;
    if (!Crabit::NetworkWeather::rtcOffsetMinutes(offset))
        return 0;

    RTC_TimeTypeDef time{};
    RTC_DateTypeDef date{};
    const auto time_result = HAL_RTC_GetTime(&hrtc, &time, RTC_FORMAT_BIN);
    // Reading the date releases the STM32 RTC shadow registers after the time
    // read; keep the same order the clock app relies on, and call it even if
    // the time read failed so the calendar is not left locked.
    const auto date_result = HAL_RTC_GetDate(&hrtc, &date, RTC_FORMAT_BIN);
    if (time_result != HAL_OK || date_result != HAL_OK)
        return 0;

    uint32_t local = 0;
    if (!calendarSeconds(time, date, local))
        return 0;
    const int64_t utc = int64_t(local) - int64_t(offset) * 60;
    if (utc <= 0 || utc > int64_t(UINT32_MAX))
        return 0;
    const uint32_t now = uint32_t(utc);

    // Never make a forecast younger on an observed RTC rollback.
    if (observedForecast != updated_at_unix_s) {
        observedForecast = updated_at_unix_s;
        utcHighWater = 0;
    }
    if (now < utcHighWater)
        return 0;
    utcHighWater = now;
    return now;
}

Connection mapConnection(Crabit::CompanionBle::LinkState state) {
    // One-to-one: the SDK enum mirrors the platform view so no inference (and
    // no extra admission rule) happens here.
    switch (state) {
    case Crabit::CompanionBle::LinkState::Connected:
        return Connection::Connected;
    case Crabit::CompanionBle::LinkState::Authenticated:
        return Connection::Authenticated;
    case Crabit::CompanionBle::LinkState::Offline:
        return Connection::Offline;
    default:
        return Connection::NotSupported;
    }
}

} // namespace

namespace crabit {
namespace sdk {
namespace phone {

Snapshot latest() {
    const Connection connection = mapConnection(Crabit::CompanionBle::linkState());
    // Only the committed phone relay cache counts; the legacy Wi-Fi cache has
    // no verified sync timestamp and is never a fallback.
    const uint32_t updated = Crabit::NetworkWeather::lastUpdated();
    const unsigned count = Crabit::NetworkWeather::phoneCount();
    const bool has_sample = updated != 0 && count != 0;

    Forecast first_day{};
    if (has_sample) {
        const CrabitWeather::Day& day = Crabit::NetworkWeather::phoneDay(0);
        first_day.date = day.date;
        first_day.code = day.code;
        first_day.low_deci_c = day.low;
        first_day.high_deci_c = day.high;
        first_day.rain_percent = day.rain;
    }

    // No sample needs no clock read; the shared view keeps NoSample.
    const uint32_t now = has_sample ? currentUnixS(updated) : 0;
    return detail::makeSnapshot(connection, has_sample ? updated : 0, now, first_day);
}

} // namespace phone
} // namespace sdk
} // namespace crabit

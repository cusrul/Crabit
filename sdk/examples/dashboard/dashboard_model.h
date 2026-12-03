#ifndef CRABIT_SDK_EXAMPLE_DASHBOARD_MODEL_H
#define CRABIT_SDK_EXAMPLE_DASHBOARD_MODEL_H

#include "crabit/phone.h"
#include "crabit/sensors.h"

#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

namespace crabit {
namespace sdk {
namespace example {

// Target-independent text model for the sensor dashboard.
//
// The model owns only bounded buffers and formatting; it does not read a
// sensor, draw a widget or retain a Canvas.  The app feeds it the latest typed
// samples, so the same formatting logic is exercised by host tests and the
// watch build.
class DashboardModel {
   public:
    void reset() {
        copy(phone_, sizeof(phone_), "BLE --");
        copy(accel_xy_, sizeof(accel_xy_), "X --  Y --");
        copy(accel_z_, sizeof(accel_z_), "Z --");
        copy(pressure_, sizeof(pressure_), "P --");
        copy(temperature_, sizeof(temperature_), "T --");
        copy(accel_status_, sizeof(accel_status_), "ACC NO DATA");
        copy(baro_status_, sizeof(baro_status_), "BARO NO DATA");
    }

    // Returns true when any displayed buffer changed.
    bool update(const sensors::AccelerationSample& acceleration,
                const sensors::PressureSample& pressure,
                const sensors::TemperatureSample& temperature) {
        bool changed = false;

        char next_xy[24];
        char next_z[16];
        if (hasValue(acceleration.status)) {
            char x[12];
            char y[12];
            formatSigned2(acceleration.x, x, sizeof(x));
            formatSigned2(acceleration.y, y, sizeof(y));
            snprintf(next_xy, sizeof(next_xy), "X %s  Y %s", x, y);
            char z[12];
            formatSigned2(acceleration.z, z, sizeof(z));
            snprintf(next_z, sizeof(next_z), "Z %s M/S2", z);
        } else {
            copy(next_xy, sizeof(next_xy), "X --  Y --");
            copy(next_z, sizeof(next_z), "Z --");
        }
        changed |= assign(accel_xy_, sizeof(accel_xy_), next_xy);
        changed |= assign(accel_z_, sizeof(accel_z_), next_z);

        char pressure_line[24];
        if (hasValue(pressure.status)) {
            char value[16];
            formatDecimal1(pressure.pascals / 100.0f, value, sizeof(value));
            snprintf(pressure_line, sizeof(pressure_line), "P %s HPA", value);
        } else {
            copy(pressure_line, sizeof(pressure_line), "P --");
        }
        changed |= assign(pressure_, sizeof(pressure_), pressure_line);

        char temperature_line[24];
        if (hasValue(temperature.status)) {
            char value[16];
            formatDecimal1(temperature.celsius, value, sizeof(value));
            snprintf(temperature_line, sizeof(temperature_line), "T %s C", value);
        } else {
            copy(temperature_line, sizeof(temperature_line), "T --");
        }
        changed |= assign(temperature_, sizeof(temperature_), temperature_line);

        char next_accel_status[24];
        formatStatusLine("ACC", acceleration.status, acceleration.age_ms,
                         next_accel_status, sizeof(next_accel_status));
        changed |= assign(accel_status_, sizeof(accel_status_), next_accel_status);

        // Pressure and temperature share the barometer source.  If only one is
        // supported, report the supported one rather than hiding it.
        const sensors::Status baro_status =
            pressure.status == sensors::Status::NotSupported ? temperature.status
                                                             : pressure.status;
        const uint32_t baro_age =
            pressure.status == sensors::Status::NotSupported ? temperature.age_ms
                                                             : pressure.age_ms;
        char next_baro_status[24];
        formatStatusLine("BARO", baro_status, baro_age, next_baro_status,
                         sizeof(next_baro_status));
        changed |= assign(baro_status_, sizeof(baro_status_), next_baro_status);

        return changed;
    }

    bool updatePhone(const phone::Snapshot& snapshot) {
        const char* link = "--";
        switch (snapshot.connection) {
        case phone::Connection::Connected: link = "LINK"; break;
        case phone::Connection::Authenticated: link = "AUTH"; break;
        case phone::Connection::Offline: link = "OFF"; break;
        case phone::Connection::NotSupported: break;
        }
        char line[22];
        if (snapshot.weather == phone::WeatherStatus::Fresh) {
            const auto& day = snapshot.first_day;
            snprintf(line, sizeof(line), "BLE %s %d/%dC", link,
                     wholeDegrees(day.low_deci_c), wholeDegrees(day.high_deci_c));
        } else {
            const char* weather = "WX --";
            if (snapshot.weather == phone::WeatherStatus::Stale)
                weather = "WX STALE";
            else if (snapshot.weather == phone::WeatherStatus::NoSample)
                weather = "NO WX";
            snprintf(line, sizeof(line), "BLE %s %s", link, weather);
        }
        return assign(phone_, sizeof(phone_), line);
    }

    const char* phoneLine() const { return phone_; }
    const char* accelXY() const { return accel_xy_; }
    const char* accelZ() const { return accel_z_; }
    const char* pressure() const { return pressure_; }
    const char* temperature() const { return temperature_; }
    const char* accelStatus() const { return accel_status_; }
    const char* baroStatus() const { return baro_status_; }

   private:
    static int wholeDegrees(int tenths) { return (tenths + (tenths < 0 ? -5 : 5)) / 10; }

    char phone_[22] = {};

    static bool hasValue(sensors::Status status) {
        return status == sensors::Status::Valid || status == sensors::Status::Stale;
    }

    static void copy(char* out, size_t out_size, const char* text) {
        if (!out || out_size == 0)
            return;
        snprintf(out, out_size, "%s", text ? text : "");
    }

    static bool assign(char* out, size_t out_size, const char* text) {
        if (!out || out_size == 0 || !text)
            return false;
        if (strncmp(out, text, out_size) == 0)
            return false;
        snprintf(out, out_size, "%s", text);
        return true;
    }

    static int32_t roundedScaled(float value, int32_t scale) {
        const float scaled = value * static_cast<float>(scale);
        return static_cast<int32_t>(scaled >= 0.0f ? scaled + 0.5f : scaled - 0.5f);
    }

    static void formatSigned2(float value, char* out, size_t out_size) {
        const int32_t hundredths = roundedScaled(value, 100);
        const char sign = hundredths < 0 ? '-' : '+';
        const uint32_t magnitude = hundredths < 0
                                       ? static_cast<uint32_t>(-hundredths)
                                       : static_cast<uint32_t>(hundredths);
        snprintf(out, out_size, "%c%u.%02u", sign,
                 static_cast<unsigned>(magnitude / 100u),
                 static_cast<unsigned>(magnitude % 100u));
    }

    static void formatDecimal1(float value, char* out, size_t out_size) {
        const int32_t tenths = roundedScaled(value, 10);
        const char* sign = tenths < 0 ? "-" : "";
        const uint32_t magnitude = tenths < 0 ? static_cast<uint32_t>(-tenths)
                                              : static_cast<uint32_t>(tenths);
        snprintf(out, out_size, "%s%u.%u", sign,
                 static_cast<unsigned>(magnitude / 10u),
                 static_cast<unsigned>(magnitude % 10u));
    }

    static void formatAge(uint32_t age_ms, char* out, size_t out_size) {
        uint32_t tenths = (age_ms + 50u) / 100u;
        if (tenths > 9999u)
            tenths = 9999u;
        snprintf(out, out_size, "%u.%uS", static_cast<unsigned>(tenths / 10u),
                 static_cast<unsigned>(tenths % 10u));
    }

    static const char* statusLabel(sensors::Status status) {
        switch (status) {
        case sensors::Status::Valid:
            return "OK";
        case sensors::Status::Stale:
            return "STALE";
        case sensors::Status::Fault:
            return "FAULT";
        case sensors::Status::NoSample:
            return "NO DATA";
        case sensors::Status::NotSupported:
        default:
            return "N/A";
        }
    }

    static void formatStatusLine(const char* prefix, sensors::Status status,
                                 uint32_t age_ms, char* out, size_t out_size) {
        if (status == sensors::Status::Valid || status == sensors::Status::Stale ||
            status == sensors::Status::Fault) {
            char age[12];
            formatAge(age_ms, age, sizeof(age));
            snprintf(out, out_size, "%s %s %s", prefix, statusLabel(status), age);
            return;
        }
        snprintf(out, out_size, "%s %s", prefix, statusLabel(status));
    }

    char accel_xy_[24] = "X --  Y --";
    char accel_z_[16] = "Z --";
    char pressure_[24] = "P --";
    char temperature_[24] = "T --";
    char accel_status_[24] = "ACC NO DATA";
    char baro_status_[24] = "BARO NO DATA";
};

} // namespace example
} // namespace sdk
} // namespace crabit

#endif // CRABIT_SDK_EXAMPLE_DASHBOARD_MODEL_H

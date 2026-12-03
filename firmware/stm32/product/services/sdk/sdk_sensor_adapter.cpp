// STM32 port for the read-only Crabit SDK sensor API.
//
// This adapter copies the existing sensor snapshot.  It never calls I2C, a
// driver update, a task or a power path, so opening an SDK app cannot change
// sampling or wake behavior.  Per-source timestamps come from the drivers and
// are used for freshness; snapshot.published_at is the cycle's timestamp.

#include "crabit/sensors.h"

#include "sensor_snapshot.h"

namespace {

constexpr float kStandardGravity = 9.80665f;

uint32_t nextSequence(uint8_t index, uint32_t sampled_at_ms, bool valid) {
    static bool initialized[3] = {};
    static uint32_t last_timestamp[3] = {};
    static uint32_t sequence[3] = {};

    if (index >= 3)
        return 0;
    // A valid read proves tick zero is a sample, not a default timestamp.
    if (!initialized[index] && sampled_at_ms == 0 && !valid)
        return 0;
    if (!initialized[index] || last_timestamp[index] != sampled_at_ms) {
        initialized[index] = true;
        last_timestamp[index] = sampled_at_ms;
        if (++sequence[index] == 0)
            ++sequence[index];
    }
    return sequence[index];
}

bool snapshotReady(StmSensorSnapshot* snapshot) {
    // SDK callbacks are on the UI thread. Reuse the last complete copy on
    // publication contention, but calculate freshness against the current clock.
    static StmSensorSnapshot cached{};
    static bool have_copy = false;
    if (STM32_ReadSensorSnapshot(snapshot)) {
        cached = *snapshot;
        have_copy = true;
        return true;
    }
    if (have_copy)
        *snapshot = cached;
    return have_copy;
}

} // namespace

namespace crabit {
namespace sdk {
namespace sensors {
namespace port {

bool readAcceleration(AccelerationSample* out, uint32_t max_age_ms) {
    if (!out)
        return false;

    StmSensorSnapshot snapshot;
    if (!snapshotReady(&snapshot)) {
        *out = AccelerationSample{};
        return false;
    }

    // Sample the clock after copying: the publisher can preempt the UI.
    const uint32_t now_ms = nowMs();
    const NanoUI::SensorDataIMU& imu = snapshot.imu;
    *out = AccelerationSample{};
    out->published_at_ms = snapshot.published_at;
    out->sampled_at_ms = imu.timestamp;
    out->sequence = nextSequence(0, imu.timestamp, imu.is_valid);
    const bool has_sample = out->sequence != 0;
    if (has_sample)
        out->age_ms = detail::ageMs(now_ms, imu.timestamp);
    if (has_sample && imu.is_valid) {
        // The existing driver converts raw counts to g in the board axis
        // convention; the SDK exposes SI units without another axis change.
        out->x = imu.ax * kStandardGravity;
        out->y = imu.ay * kStandardGravity;
        out->z = imu.az * kStandardGravity;
    }
    out->status = detail::classify(true, has_sample, imu.is_valid, imu.timestamp, now_ms,
                                   max_age_ms);
    return true;
}

bool readPressure(PressureSample* out, uint32_t max_age_ms) {
    if (!out)
        return false;

    StmSensorSnapshot snapshot;
    if (!snapshotReady(&snapshot)) {
        *out = PressureSample{};
        return false;
    }

    const uint32_t now_ms = nowMs();
    const NanoUI::SensorDataPress& pressure = snapshot.pressure;
    *out = PressureSample{};
    out->published_at_ms = snapshot.published_at;
    out->sampled_at_ms = pressure.timestamp;
    // BMP280 sets is_valid on initialization before reading any sample. At
    // tick zero, require a nonzero pressure to distinguish data from defaults.
    out->sequence = nextSequence(1, pressure.timestamp,
                                 pressure.is_valid && pressure.pressure > 0.0f);
    const bool has_sample = out->sequence != 0;
    if (has_sample)
        out->age_ms = detail::ageMs(now_ms, pressure.timestamp);
    if (has_sample && pressure.is_valid) {
        // The product BMP280 driver publishes hPa; the SDK contract is Pa.
        out->pascals = pressure.pressure * 100.0f;
    }
    out->status = detail::classify(true, has_sample, pressure.is_valid, pressure.timestamp,
                                   now_ms, max_age_ms);
    return true;
}

bool readTemperature(TemperatureSample* out, uint32_t max_age_ms) {
    if (!out)
        return false;

    StmSensorSnapshot snapshot;
    if (!snapshotReady(&snapshot)) {
        *out = TemperatureSample{};
        return false;
    }

    const uint32_t now_ms = nowMs();
    const NanoUI::SensorDataPress& pressure = snapshot.pressure;
    *out = TemperatureSample{};
    out->published_at_ms = snapshot.published_at;
    out->sampled_at_ms = pressure.timestamp;
    out->sequence = nextSequence(2, pressure.timestamp,
                                 pressure.is_valid && pressure.pressure > 0.0f);
    const bool has_sample = out->sequence != 0;
    if (has_sample)
        out->age_ms = detail::ageMs(now_ms, pressure.timestamp);
    if (has_sample && pressure.is_valid)
        out->celsius = pressure.temperature;
    out->status = detail::classify(true, has_sample, pressure.is_valid, pressure.timestamp,
                                   now_ms, max_age_ms);
    return true;
}

} // namespace port
} // namespace sensors
} // namespace sdk
} // namespace crabit

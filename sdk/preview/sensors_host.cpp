// Windows preview port for the read-only Crabit SDK sensor API.
//
// Samples come from SensorFixture, not from a device.  The values advance
// deterministically with the preview clock so screen captures and host tests
// are repeatable.

#include "sensor_fixture.h"

namespace crabit {
namespace sdk {
namespace host {

namespace {

// Small fixed patterns keep the fixture deterministic without math library
// rounding differences between compilers.
constexpr int8_t kAccelX[8] = {0, 1, 2, 1, 0, -1, -2, -1};
constexpr int8_t kAccelY[8] = {2, 1, 0, -1, -2, -1, 0, 1};
constexpr int8_t kAccelZ[4] = {0, 1, 1, 0};

constexpr uint32_t kAccelerationIntervalMs = 100;
constexpr uint32_t kBarometerIntervalMs = 1000;

} // namespace

SensorFixture& SensorFixture::instance() {
    static SensorFixture fixture;
    return fixture;
}

void SensorFixture::reset() {
    acceleration_supported_ = true;
    barometer_supported_ = true;
    pumped_ = false;
    published_at_ms_ = 0;
    last_acceleration_ms_ = 0;
    last_barometer_ms_ = 0;
    acceleration_ = AccelerationState{};
    barometer_ = BarometerState{};
}

void SensorFixture::generateAcceleration(uint32_t now_ms) {
    const uint32_t phase = (now_ms / 250u) & 7u;
    const uint32_t z_phase = (now_ms / 500u) & 3u;
    acceleration_.has_sample = true;
    acceleration_.valid = true;
    acceleration_.x = static_cast<float>(kAccelX[phase]) * 0.12f;
    acceleration_.y = static_cast<float>(kAccelY[phase]) * 0.06f;
    acceleration_.z = 9.81f + static_cast<float>(kAccelZ[z_phase]) * 0.02f;
    acceleration_.sampled_at_ms = now_ms;
    ++acceleration_.sequence;
}

void SensorFixture::generateBarometer(uint32_t now_ms) {
    const uint32_t phase = (now_ms / 1000u) & 3u;
    barometer_.has_sample = true;
    barometer_.valid = true;
    barometer_.pascals = 101325.0f + static_cast<float>(phase) * 25.0f;
    barometer_.celsius = 23.5f + static_cast<float>(phase) * 0.5f;
    barometer_.sampled_at_ms = now_ms;
    ++barometer_.sequence;
}

void SensorFixture::pump(uint32_t now_ms) {
    published_at_ms_ = now_ms;
    if (!pumped_) {
        pumped_ = true;
        generateAcceleration(now_ms);
        generateBarometer(now_ms);
        last_acceleration_ms_ = now_ms;
        last_barometer_ms_ = now_ms;
        return;
    }
    if (now_ms - last_acceleration_ms_ >= kAccelerationIntervalMs) {
        generateAcceleration(now_ms);
        last_acceleration_ms_ = now_ms;
    }
    if (now_ms - last_barometer_ms_ >= kBarometerIntervalMs) {
        generateBarometer(now_ms);
        last_barometer_ms_ = now_ms;
    }
}

void SensorFixture::setAcceleration(bool valid, float x, float y, float z,
                                    uint32_t sampled_at_ms) {
    const bool new_timestamp =
        !acceleration_.has_sample || acceleration_.sampled_at_ms != sampled_at_ms;
    acceleration_.has_sample = true;
    acceleration_.valid = valid;
    acceleration_.x = x;
    acceleration_.y = y;
    acceleration_.z = z;
    acceleration_.sampled_at_ms = sampled_at_ms;
    if (new_timestamp)
        ++acceleration_.sequence;
    last_acceleration_ms_ = sampled_at_ms;
    pumped_ = true;
    published_at_ms_ = nowMs();
}

void SensorFixture::setBarometer(bool valid, float pascals, float celsius,
                                 uint32_t sampled_at_ms) {
    const bool new_timestamp =
        !barometer_.has_sample || barometer_.sampled_at_ms != sampled_at_ms;
    barometer_.has_sample = true;
    barometer_.valid = valid;
    barometer_.pascals = pascals;
    barometer_.celsius = celsius;
    barometer_.sampled_at_ms = sampled_at_ms;
    if (new_timestamp)
        ++barometer_.sequence;
    last_barometer_ms_ = sampled_at_ms;
    pumped_ = true;
    published_at_ms_ = nowMs();
}

} // namespace host

namespace sensors {
namespace port {

bool readAcceleration(AccelerationSample* out, uint32_t max_age_ms) {
    if (!out)
        return false;
    const host::SensorFixture& fixture = host::SensorFixture::instance();
    const host::SensorFixture::AccelerationState& state = fixture.acceleration();
    const uint32_t now_ms = nowMs();

    *out = AccelerationSample{};
    if (fixture.accelerationSupported() && state.has_sample && state.valid) {
        out->x = state.x;
        out->y = state.y;
        out->z = state.z;
    }
    out->sampled_at_ms = state.sampled_at_ms;
    out->published_at_ms = fixture.publishedAtMs();
    out->age_ms = state.has_sample ? detail::ageMs(now_ms, state.sampled_at_ms) : 0;
    out->sequence = state.sequence;
    out->status = detail::classify(fixture.accelerationSupported(), state.has_sample, state.valid,
                                   state.sampled_at_ms, now_ms, max_age_ms);
    return true;
}

bool readPressure(PressureSample* out, uint32_t max_age_ms) {
    if (!out)
        return false;
    const host::SensorFixture& fixture = host::SensorFixture::instance();
    const host::SensorFixture::BarometerState& state = fixture.barometer();
    const uint32_t now_ms = nowMs();

    *out = PressureSample{};
    if (fixture.barometerSupported() && state.has_sample && state.valid)
        out->pascals = state.pascals;
    out->sampled_at_ms = state.sampled_at_ms;
    out->published_at_ms = fixture.publishedAtMs();
    out->age_ms = state.has_sample ? detail::ageMs(now_ms, state.sampled_at_ms) : 0;
    out->sequence = state.sequence;
    out->status = detail::classify(fixture.barometerSupported(), state.has_sample, state.valid,
                                   state.sampled_at_ms, now_ms, max_age_ms);
    return true;
}

bool readTemperature(TemperatureSample* out, uint32_t max_age_ms) {
    if (!out)
        return false;
    const host::SensorFixture& fixture = host::SensorFixture::instance();
    const host::SensorFixture::BarometerState& state = fixture.barometer();
    const uint32_t now_ms = nowMs();

    *out = TemperatureSample{};
    if (fixture.barometerSupported() && state.has_sample && state.valid)
        out->celsius = state.celsius;
    out->sampled_at_ms = state.sampled_at_ms;
    out->published_at_ms = fixture.publishedAtMs();
    out->age_ms = state.has_sample ? detail::ageMs(now_ms, state.sampled_at_ms) : 0;
    out->sequence = state.sequence;
    out->status = detail::classify(fixture.barometerSupported(), state.has_sample, state.valid,
                                   state.sampled_at_ms, now_ms, max_age_ms);
    return true;
}

} // namespace port
} // namespace sensors
} // namespace sdk
} // namespace crabit

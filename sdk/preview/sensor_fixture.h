#ifndef CRABIT_SDK_PREVIEW_SENSOR_FIXTURE_H
#define CRABIT_SDK_PREVIEW_SENSOR_FIXTURE_H

// Deterministic host sensor fixture for the Windows preview and host tests.
//
// It is not a hardware model and does not claim to match a real board.  It
// only supplies repeatable acceleration/pressure/temperature samples so the
// same app source can show valid, stale, fault and unsupported states without
// a watch.  The fixture never writes hardware and has no persistence.

#include "crabit/sensors.h"

namespace crabit {
namespace sdk {
namespace host {

class SensorFixture {
   public:
    struct AccelerationState {
        bool has_sample = false;
        bool valid = false;
        float x = 0.0f;
        float y = 0.0f;
        float z = 0.0f;
        uint32_t sampled_at_ms = 0;
        uint32_t sequence = 0;
    };

    struct BarometerState {
        bool has_sample = false;
        bool valid = false;
        float pascals = 0.0f;
        float celsius = 0.0f;
        uint32_t sampled_at_ms = 0;
        uint32_t sequence = 0;
    };

    static SensorFixture& instance();

    // Restore the default deterministic scene: both sources supported, no
    // sample until pump() or an explicit setter runs.
    void reset();

    // Advance the deterministic scene.  Acceleration is generated every
    // 100 ms and barometer data every 1000 ms, both timestamped with `now_ms`.
    void pump(uint32_t now_ms);

    // Direct injection for tests: a failed read is represented by valid=false
    // with the timestamp of the last successful sample.
    void setAcceleration(bool valid, float x, float y, float z, uint32_t sampled_at_ms);
    void setBarometer(bool valid, float pascals, float celsius, uint32_t sampled_at_ms);

    void setAccelerationSupported(bool supported) { acceleration_supported_ = supported; }
    void setBarometerSupported(bool supported) { barometer_supported_ = supported; }

    bool accelerationSupported() const { return acceleration_supported_; }
    bool barometerSupported() const { return barometer_supported_; }
    uint32_t publishedAtMs() const { return published_at_ms_; }
    const AccelerationState& acceleration() const { return acceleration_; }
    const BarometerState& barometer() const { return barometer_; }

   private:
    SensorFixture() = default;

    void generateAcceleration(uint32_t now_ms);
    void generateBarometer(uint32_t now_ms);

    bool acceleration_supported_ = true;
    bool barometer_supported_ = true;
    bool pumped_ = false;
    uint32_t published_at_ms_ = 0;
    uint32_t last_acceleration_ms_ = 0;
    uint32_t last_barometer_ms_ = 0;
    AccelerationState acceleration_;
    BarometerState barometer_;
};

} // namespace host
} // namespace sdk
} // namespace crabit

#endif // CRABIT_SDK_PREVIEW_SENSOR_FIXTURE_H

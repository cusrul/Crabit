#ifndef CRABIT_SENSORS_H
#define CRABIT_SENSORS_H

// Crabit App SDK v0.1 read-only sensor view (first slice).
//
// This header exposes the latest typed sample published by the platform.  It
// never touches I2C, a driver, a task or a power path; the app only reads the
// most recent published snapshot.  A sensor that is not sampled by the active
// product profile is reported as `NotSupported` or `NoSample` instead of being
// synthesized.
//
// Units and board axes are fixed:
//
//   Acceleration: m/s^2.
//     X/Y/Z and signs are those of the existing QMI8658 driver; physical
//     orientation is not yet an SDK hardware-verified contract.
//   Pressure: Pa.
//   Temperature: degrees Celsius.
//
// The product QMI8658 driver samples acceleration only; its gyro fields are
// hard-coded to zero.  This API therefore does not expose a gyro or angular
// rate at all.  Do not add a fake gyro on top of this interface.
//
// Freshness is per source, never derived from the whole snapshot publish time.
// `sampled_at_ms` is the driver's last successful source timestamp and
// `age_ms` is that timestamp's age at the call.  `published_at_ms` is the
// enclosing snapshot's tick (which may be captured at cycle start). Values
// are provided only for Valid and Stale. Show stale values with an explicit
// label; they must not be presented as current.

#include <stdint.h>

#include "crabit/sdk.h"

namespace crabit {
namespace sdk {
namespace sensors {

enum class Kind : uint8_t {
    Acceleration = 0,
    Pressure = 1,
    Temperature = 2,
};

// Status is intentionally per sample rather than per snapshot.
enum class Status : uint8_t {
    // The active platform/product does not provide this source.
    NotSupported = 0,
    // The target provides this source but no successful sample is available yet.
    NoSample,
    // A fresh sample within the caller's freshness window.
    Valid,
    // The last successful sample is older than the freshness window.
    Stale,
    // The source reported a failed read after at least one prior sample.
    Fault,
};

constexpr uint32_t kDefaultFreshnessMs = 1500;

struct SampleInfo {
    Status status = Status::NoSample;
    // Driver timestamp of the last successful sample (milliseconds, wrapping).
    uint32_t sampled_at_ms = 0;
    // Tick associated with the surrounding snapshot (milliseconds, wrapping).
    uint32_t published_at_ms = 0;
    // now - sampled_at_ms (wrapping unsigned); display code may cap it.
    uint32_t age_ms = 0;
    // Changes when the platform observes a new source timestamp; zero means
    // no sample has been observed. Not a count of all hardware samples.
    uint32_t sequence = 0;
};

struct AccelerationSample : SampleInfo {
    float x = 0.0f;
    float y = 0.0f;
    float z = 0.0f;
};

struct PressureSample : SampleInfo {
    float pascals = 0.0f;
};

struct TemperatureSample : SampleInfo {
    float celsius = 0.0f;
};

namespace detail {

inline uint32_t ageMs(uint32_t now_ms, uint32_t sampled_at_ms) {
    // Wrapping unsigned subtraction is the intended interval calculation.
    return now_ms - sampled_at_ms;
}

inline Status classify(bool supported, bool has_sample, bool valid, uint32_t sampled_at_ms,
                       uint32_t now_ms, uint32_t max_age_ms) {
    if (!supported)
        return Status::NotSupported;
    if (!has_sample)
        return Status::NoSample;
    if (!valid)
        return Status::Fault;
    return ageMs(now_ms, sampled_at_ms) > max_age_ms ? Status::Stale : Status::Valid;
}

} // namespace detail

// Port implementations.  Each target (Windows preview, STM32 firmware) links
// exactly one implementation.  Apps should call the inline wrappers below and
// must not depend on the port namespace directly.
namespace port {

bool readAcceleration(AccelerationSample* out, uint32_t max_age_ms);
bool readPressure(PressureSample* out, uint32_t max_age_ms);
bool readTemperature(TemperatureSample* out, uint32_t max_age_ms);

} // namespace port

// Fill `out` with the latest acceleration sample.  Returns `out->status` for
// convenience; a null pointer reports `Fault` without reading the source.
inline Status latest(AccelerationSample* out,
                     uint32_t max_age_ms = kDefaultFreshnessMs) {
    if (!out)
        return Status::Fault;
    port::readAcceleration(out, max_age_ms);
    return out->status;
}

inline Status latest(PressureSample* out,
                     uint32_t max_age_ms = kDefaultFreshnessMs) {
    if (!out)
        return Status::Fault;
    port::readPressure(out, max_age_ms);
    return out->status;
}

inline Status latest(TemperatureSample* out,
                     uint32_t max_age_ms = kDefaultFreshnessMs) {
    if (!out)
        return Status::Fault;
    port::readTemperature(out, max_age_ms);
    return out->status;
}

} // namespace sensors
} // namespace sdk
} // namespace crabit

#endif // CRABIT_SENSORS_H

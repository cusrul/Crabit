#include "host.h"
#include "crabit/sensors.h"
#include "sensor_snapshot.h"

#include <cstdio>

namespace {

StmSensorSnapshot snapshot;
bool contended = false;

bool check(bool condition, const char* message) {
    if (!condition)
        std::fprintf(stderr, "FAIL: %s\n", message);
    return condition;
}

} // namespace

bool STM32_ReadSensorSnapshot(StmSensorSnapshot* out) {
    if (contended)
        return false;
    *out = snapshot;
    return true;
}

int main() {
    using crabit::sdk::host::Clock;
    using namespace crabit::sdk::sensors;
    AccelerationSample accel;
    PressureSample pressure;
    TemperatureSample temperature;

    Clock::init(0);
    contended = true;
    bool ok = check(latest(&accel) == Status::NoSample && accel.sequence == 0,
                    "contended first read does not report a sensor fault");
    contended = false;
    snapshot.pressure.is_valid = true; // BMP280 initialized, not sampled.
    ok &= check(latest(&pressure) == Status::NoSample && pressure.sequence == 0,
                "BMP280 init success does not synthesize a sample");
    snapshot.imu.is_valid = true;
    snapshot.imu.ax = 1.0f;
    snapshot.pressure.pressure = 1013.25f;
    snapshot.pressure.temperature = 24.0f;
    ok &= check(latest(&accel) == Status::Valid && accel.sequence != 0 && accel.x > 9.8f,
                "acceleration timestamp zero is valid and converted to SI");
    ok &= check(latest(&pressure) == Status::Valid && pressure.sequence != 0 &&
                    pressure.pascals == 101325.0f && latest(&temperature) == Status::Valid &&
                    temperature.celsius == 24.0f,
                "barometer timestamp zero is valid after a measurement");

    const auto sequence = accel.sequence;
    Clock::init(2000);
    snapshot.imu.is_valid = false;
    contended = true;
    ok &= check(latest(&accel) == Status::Stale && accel.age_ms == 2000 &&
                    accel.sequence == sequence && accel.x > 9.8f,
                "contention retains cached value and recalculates freshness");
    contended = false;
    ok &= check(latest(&accel) == Status::Fault && accel.sequence == sequence && accel.x == 0.0f,
                "a real source fault retains metadata but not values");
    return ok ? 0 : 1;
}

#include "host.h"
#include "sensor_fixture.h"

#include "crabit/sensors.h"

#include "../examples/dashboard/dashboard_model.h"

#include <cmath>
#include <cstdio>
#include <cstring>

namespace {

using crabit::sdk::host::Clock;
using crabit::sdk::host::SensorFixture;
using crabit::sdk::sensors::AccelerationSample;
using crabit::sdk::sensors::PressureSample;
using crabit::sdk::sensors::Status;
using crabit::sdk::sensors::TemperatureSample;

int g_failures = 0;

void check(bool condition, const char* message) {
    if (!condition) {
        std::fprintf(stderr, "FAIL: %s\n", message);
        ++g_failures;
    }
}

bool near(float actual, float expected) {
    return std::fabs(actual - expected) < 0.001f;
}

void checkText(const char* actual, const char* expected, const char* message) {
    if (std::strcmp(actual, expected) != 0) {
        std::fprintf(stderr, "FAIL: %s: got '%s', want '%s'\n", message, actual,
                     expected);
        ++g_failures;
    }
}

void testNoSampleAndDeterministicPump() {
    Clock::init(1000);
    SensorFixture& fixture = SensorFixture::instance();
    fixture.reset();

    AccelerationSample acceleration;
    PressureSample pressure;
    TemperatureSample temperature;
    check(crabit::sdk::sensors::latest(&acceleration) == Status::NoSample,
          "fresh fixture acceleration should be NoSample");
    check(crabit::sdk::sensors::latest(&pressure) == Status::NoSample,
          "fresh fixture pressure should be NoSample");
    check(crabit::sdk::sensors::latest(&temperature) == Status::NoSample,
          "fresh fixture temperature should be NoSample");

    fixture.pump(1000);
    check(crabit::sdk::sensors::latest(&acceleration) == Status::Valid,
          "pumped acceleration should be Valid");
    check(near(acceleration.x, 0.0f), "fixture ax");
    check(near(acceleration.y, -0.12f), "fixture ay");
    check(near(acceleration.z, 9.83f), "fixture az");
    check(acceleration.sampled_at_ms == 1000, "acceleration source timestamp");
    check(acceleration.age_ms == 0, "acceleration age at sample time");
    check(acceleration.sequence != 0, "acceleration sequence should advance");

    check(crabit::sdk::sensors::latest(&pressure) == Status::Valid,
          "pumped pressure should be Valid");
    check(near(pressure.pascals, 101350.0f), "fixture pressure in Pa");
    check(crabit::sdk::sensors::latest(&temperature) == Status::Valid,
          "pumped temperature should be Valid");
    check(near(temperature.celsius, 24.0f), "fixture temperature in C");
    check(pressure.age_ms == 0, "pressure age at sample time");

    fixture.pump(1100);
    const uint32_t first_sequence = acceleration.sequence;
    crabit::sdk::sensors::latest(&acceleration);
    check(acceleration.sequence > first_sequence,
          "new acceleration timestamp should advance sequence");
    crabit::sdk::sensors::latest(&pressure);
    check(pressure.published_at_ms == 1100 && pressure.sampled_at_ms == 1000,
          "snapshot cycle tick may advance without a new pressure sample");

    Clock::init(0);
    fixture.reset();
    fixture.pump(0);
    check(crabit::sdk::sensors::latest(&acceleration) == Status::Valid,
          "explicit fixture sample at tick zero should be Valid");
    check(crabit::sdk::sensors::latest(&pressure) == Status::Valid && pressure.sequence != 0,
          "explicit fixture pressure at tick zero should be Valid");
}

void testStaleFaultAndUnsupported() {
    Clock::init(3000);
    SensorFixture& fixture = SensorFixture::instance();
    fixture.reset();

    fixture.setAcceleration(true, 1.0f, 2.0f, 3.0f, 1000);
    fixture.setBarometer(true, 100000.0f, 20.0f, 1000);

    AccelerationSample acceleration;
    PressureSample pressure;
    TemperatureSample temperature;

    check(crabit::sdk::sensors::latest(&acceleration) == Status::Stale,
          "old acceleration should be Stale");
    check(acceleration.age_ms == 2000, "stale acceleration age");
    check(near(acceleration.x, 1.0f), "stale acceleration retains last value");

    check(crabit::sdk::sensors::latest(&pressure) == Status::Stale,
          "old pressure should be Stale");
    check(crabit::sdk::sensors::latest(&temperature) == Status::Stale,
          "old temperature should be Stale");

    fixture.setAcceleration(false, 4.0f, 5.0f, 6.0f, 2500);
    check(crabit::sdk::sensors::latest(&acceleration) == Status::Fault,
          "failed read after a sample should be Fault");
    check(acceleration.age_ms == 500, "fault age is the last successful sample age");
    check(acceleration.x == 0.0f && acceleration.y == 0.0f && acceleration.z == 0.0f,
          "faulted result does not carry plausible values");

    fixture.setAccelerationSupported(false);
    fixture.setBarometerSupported(false);
    check(crabit::sdk::sensors::latest(&acceleration) == Status::NotSupported,
          "unsupported acceleration");
    check(crabit::sdk::sensors::latest(&pressure) == Status::NotSupported,
          "unsupported pressure");
    check(crabit::sdk::sensors::latest(&temperature) == Status::NotSupported,
          "unsupported temperature");
    check(pressure.pascals == 0.0f && temperature.celsius == 0.0f,
          "unsupported results do not carry plausible values");
}

void testDashboardFormatting() {
    crabit::sdk::example::DashboardModel model;
    model.reset();

    AccelerationSample acceleration;
    acceleration.status = Status::Valid;
    acceleration.x = 0.12f;
    acceleration.y = -0.5f;
    acceleration.z = 9.80665f;
    acceleration.age_ms = 100;

    PressureSample pressure;
    pressure.status = Status::Valid;
    pressure.pascals = 101325.0f;
    pressure.age_ms = 100;

    TemperatureSample temperature;
    temperature.status = Status::Valid;
    temperature.celsius = 24.0f;
    temperature.age_ms = 100;

    check(model.update(acceleration, pressure, temperature), "first update changes");
    checkText(model.accelXY(), "X +0.12  Y -0.50", "acceleration xy text");
    checkText(model.accelZ(), "Z +9.81 M/S2", "acceleration z text");
    checkText(model.pressure(), "P 1013.3 HPA", "pressure text");
    checkText(model.temperature(), "T 24.0 C", "temperature text");
    checkText(model.accelStatus(), "ACC OK 0.1S", "acceleration status text");
    checkText(model.baroStatus(), "BARO OK 0.1S", "barometer status text");
    check(!model.update(acceleration, pressure, temperature),
          "unchanged samples should not redraw");

    acceleration.status = Status::Stale;
    acceleration.age_ms = 2400;
    pressure.status = Status::Stale;
    pressure.age_ms = 2400;
    temperature.status = Status::Stale;
    temperature.age_ms = 2400;
    check(model.update(acceleration, pressure, temperature), "stale update changes");
    checkText(model.accelStatus(), "ACC STALE 2.4S", "stale status text");
    checkText(model.accelXY(), "X +0.12  Y -0.50", "stale value remains visible");

    acceleration.status = Status::Fault;
    acceleration.age_ms = 500;
    pressure.status = Status::NoSample;
    pressure.age_ms = 0;
    temperature.status = Status::NoSample;
    temperature.age_ms = 0;
    check(model.update(acceleration, pressure, temperature), "fault update changes");
    checkText(model.accelXY(), "X --  Y --", "fault hides obsolete values");
    checkText(model.accelStatus(), "ACC FAULT 0.5S", "fault status text");
    checkText(model.pressure(), "P --", "no-sample pressure text");
    checkText(model.baroStatus(), "BARO NO DATA", "no-sample barometer text");

    pressure.status = Status::NotSupported;
    temperature.status = Status::NotSupported;
    check(model.update(acceleration, pressure, temperature), "unsupported update changes");
    checkText(model.baroStatus(), "BARO N/A", "unsupported barometer text");
}

} // namespace

int main() {
    testNoSampleAndDeterministicPump();
    testStaleFaultAndUnsupported();
    testDashboardFormatting();
    if (g_failures != 0) {
        std::fprintf(stderr, "%d sensor/dashboard check(s) failed\n", g_failures);
        return 1;
    }
    std::printf("crabit_sensor_model ok\n");
    return 0;
}

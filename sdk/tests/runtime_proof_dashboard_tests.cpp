// Host fixtures for the development-only Dashboard branch of the STM32 SDK
// runtime proof.
//
// The firmware state machine and the instrumented Dashboard App source are the
// real ones.  Only the platform port (clock, panel digest, CDC writer) and the
// sensor scene are fixtures.  The fixtures prove:
//
//   - a post-entry same-sample observation selects the Dashboard contract with
//     the fixed arm/enter/frame/accel/pressure/temperature/exit/root/done order;
//   - the frame digest differs from the root and the three reports come from
//     one captured sample set;
//   - non-Valid/non-Stale data is reported as `na` while the stage still emits;
//   - an onCreate-only observation selects the Dashboard path but cannot
//     supply its measurements.

#include "runtime_proof_harness.h"
#include "sensor_fixture.h"

#include "crabit_sdk_app_launch.h"
#include "crabit_sdk_verify_observer.h"

#include "../examples/dashboard/app.h"

#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>

#ifndef CRABIT_SDK_APP_ID
#error "CRABIT_SDK_APP_ID must be defined for the Dashboard runtime proof test"
#endif
#ifndef CRABIT_SDK_VERIFY_BUILD_ID
#error "CRABIT_SDK_VERIFY_BUILD_ID must be defined for the Dashboard runtime proof test"
#endif
#ifndef CRABIT_SDK_VERIFY
#error "CRABIT_SDK_VERIFY must instrument the Dashboard runtime proof test"
#endif

namespace {

using namespace crabit::sdk::proof_test;
using crabit::sdk::host::SensorFixture;

constexpr uint32_t kNonce = 0x0d45a001;

enum class LaunchMode { Dashboard, EarlyReport, Static };

LaunchMode launch_mode = LaunchMode::Dashboard;

// A page with no focusable Widget: the Timer-style update cannot pass.
class StaticApp : public Application {
   public:
    const char* getAppName() override { return "STATIC"; }
    Widget* buildUI() override {
        return new Container(new Text("STATIC", 8), 128, 64, 0, false, 0);
    }
};

// Reports exactly once during onCreate, before the proof owns the page.  The
// observer must reject it; otherwise this non-Dashboard App would fabricate a
// frame and a failed sensor wait.
class EarlyReportApp : public Application {
   public:
    const char* getAppName() override { return "EARLY"; }

    void onCreate() override {
        crabit::sdk::sensors::AccelerationSample acceleration;
        crabit::sdk::sensors::PressureSample pressure;
        crabit::sdk::sensors::TemperatureSample temperature;
        acceleration.status = crabit::sdk::sensors::Status::Valid;
        acceleration.sequence = 1;
        pressure.status = crabit::sdk::sensors::Status::Valid;
        pressure.sequence = 1;
        temperature.status = crabit::sdk::sensors::Status::Valid;
        temperature.sequence = 1;
        crabit::sdk::internal::reportDashboardSamples(this, acceleration, pressure,
                                                       temperature);
    }

    Widget* buildUI() override {
        return new Container(new Text("EARLY", 8), 128, 64, 0, false, 0);
    }
};

bool parseUnsigned(const std::string& text, uint32_t* out) {
    if (text.empty())
        return false;
    char* end = nullptr;
    const unsigned long value = std::strtoul(text.c_str(), &end, 10);
    if (!end || end == text.c_str() || *end != '\0')
        return false;
    *out = static_cast<uint32_t>(value);
    return true;
}

bool parseSigned(const std::string& text, long long* out) {
    if (text.empty())
        return false;
    char* end = nullptr;
    const long long value = std::strtoll(text.c_str(), &end, 10);
    if (!end || end == text.c_str() || *end != '\0')
        return false;
    *out = value;
    return true;
}

bool isLowerHex8(const std::string& text) {
    if (text.size() != 8)
        return false;
    for (const char c : text) {
        if (!((c >= '0' && c <= '9') || (c >= 'a' && c <= 'f')))
            return false;
    }
    return true;
}

void checkFieldU32(const Line& line, const char* key, uint32_t* out) {
    check(parseUnsigned(line.field(key), out), key);
}

void checkFieldSigned(const Line& line, const char* key, long long* out) {
    check(parseSigned(line.field(key), out), key);
}

// The bundled Dashboard reports acceleration and barometer values at its own
// cadence; both sources are processed by one model update and therefore one
// observer call.
void testDashboardSession() {
    launch_mode = LaunchMode::Dashboard;
    SensorFixture::instance().reset();

    Harness harness;
    harness.pump_sensors = true;
    begin(harness);
    // CDC backpressure spans multiple App polls; subsequent sensor lines
    // still have to describe the same model update as the queued accel line.
    harness.hold_accel_until_ms = 1730;
    const uint32_t root_digest = digestOf(harness.canvas);

    check(CrabitSdkVerify_Request(kNonce) == CRABIT_SDK_VERIFY_QUEUED,
          "Dashboard request was not queued");
    pump(harness, 2500);

    const char* const steps[] = {"arm",  "enter",     "frame", "accel", "pressure",
                                 "temperature", "exit", "root", "done"};
    checkSteps(harness, steps, sizeof(steps) / sizeof(steps[0]));
    for (const Line& line : harness.lines)
        check(line.raw.size() < 160, "a report line exceeded the 160-byte proof buffer");

    const Line* arm = findStep(harness, "arm");
    check(arm && arm->result == "ok", "Dashboard arm was not accepted");
    if (arm) {
        check(arm->field("app") == CRABIT_SDK_APP_ID, "arm reported the wrong App ID");
        check(arm->field("build") == CRABIT_SDK_VERIFY_BUILD_ID,
              "arm reported the wrong build identity");
        check(arm->field("pages") == "1", "arm did not start from the root page");
    }

    const Line* enter = findStep(harness, "enter");
    check(enter && enter->result == "ok", "Dashboard was not entered");
    if (enter) {
        check(enter->field("pages") == "2", "enter did not push exactly one page");
        check(enter->field("launch") == "DASHBOARD",
              "enter did not report the launched Dashboard name");
    }

    char root_hex[9];
    std::snprintf(root_hex, sizeof(root_hex), "%08x", root_digest);

    const Line* frame = findStep(harness, "frame");
    check(frame && frame->result == "ok", "Dashboard frame was not reported");
    if (frame) {
        check(isLowerHex8(frame->field("digest")), "frame digest is not 8 lowercase hex");
        check(frame->field("digest") != root_hex,
              "Dashboard frame digest still equals the root page");
    }

    const Line* accel = findStep(harness, "accel");
    const Line* pressure = findStep(harness, "pressure");
    const Line* temperature = findStep(harness, "temperature");
    check(accel && accel->result == "ok", "accel stage was not emitted");
    check(pressure && pressure->result == "ok", "pressure stage was not emitted");
    check(temperature && temperature->result == "ok", "temperature stage was not emitted");

    uint32_t accel_observed_at = 0;
    if (accel) {
        check(accel->field("status") == "2", "accel was not a Valid sample");
        uint32_t age = 0, seq = 0, at = 0;
        checkFieldU32(*accel, "age", &age);
        checkFieldU32(*accel, "seq", &seq);
        checkFieldU32(*accel, "at", &at);
        accel_observed_at = at + age;
        check(seq > 0, "accel sequence was zero");
        check(age <= 1500, "accel sample was not fresh");
        long long x = 0, y = 0, z = 0;
        checkFieldSigned(*accel, "x", &x);
        checkFieldSigned(*accel, "y", &y);
        checkFieldSigned(*accel, "z", &z);
    }

    uint32_t pressure_at = 0, pressure_seq = 0, temperature_at = 0, temperature_seq = 0;
    if (pressure) {
        check(pressure->field("status") == "2", "pressure was not a Valid sample");
        uint32_t age = 0;
        checkFieldU32(*pressure, "age", &age);
        checkFieldU32(*pressure, "seq", &pressure_seq);
        checkFieldU32(*pressure, "at", &pressure_at);
        check(!accel || pressure_at + age == accel_observed_at,
              "pressure was taken from a later App poll during CDC backpressure");
        check(pressure_seq > 0, "pressure sequence was zero");
        check(age <= 1500, "pressure sample was not fresh");
        check(pressure->field("pa") != "na", "pressure value was omitted");
        long long pa = 0;
        checkFieldSigned(*pressure, "pa", &pa);
    }
    if (temperature) {
        check(temperature->field("status") == "2", "temperature was not a Valid sample");
        uint32_t age = 0;
        checkFieldU32(*temperature, "age", &age);
        checkFieldU32(*temperature, "seq", &temperature_seq);
        checkFieldU32(*temperature, "at", &temperature_at);
        check(!accel || temperature_at + age == accel_observed_at,
              "temperature was taken from a later App poll during CDC backpressure");
        check(temperature_seq > 0, "temperature sequence was zero");
        check(age <= 1500, "temperature sample was not fresh");
        check(temperature->field("mc") != "na", "temperature value was omitted");
        long long mc = 0;
        checkFieldSigned(*temperature, "mc", &mc);
    }
    if (pressure && temperature) {
        // Pressure and temperature share the barometer source, so one captured
        // sample set must expose the same source metadata for both.
        check(pressure_seq == temperature_seq,
              "pressure/temperature came from different barometer samples");
        check(pressure_at == temperature_at,
              "pressure/temperature timestamps differ within one capture");
    }

    const Line* exit = findStep(harness, "exit");
    check(exit && exit->result == "ok", "system BACK did not leave the Dashboard");
    const Line* root = findStep(harness, "root");
    check(root && root->result == "ok", "the root page was not restored");
    if (root) {
        check(root->field("pages") == "1", "root was not the only page");
        check(root->field("match") == "1", "the restored root page is not the pre-launch page");
    }
    check(digestOf(harness.canvas) == root_digest, "the root frame changed across the session");

    const Line* done = findStep(harness, "done");
    check(done && done->result == "ok", "the Dashboard session did not finish successfully");
    if (done) {
        check(done->field("app") == CRABIT_SDK_APP_ID, "done reported the wrong App ID");
        check(done->field("build") == CRABIT_SDK_VERIFY_BUILD_ID,
              "done reported the wrong build identity");
        check(done->field("reason").empty(), "a successful Dashboard session reported a reason");
    }

    end(harness);
}

// A supported-but-non-Valid source still emits its stage with `result=ok` and
// `na` values.  The host rejects that sample; the firmware does not invent one.
void testUnsupportedAccelerationStaysNa() {
    launch_mode = LaunchMode::Dashboard;
    SensorFixture::instance().reset();
    SensorFixture::instance().setAccelerationSupported(false);

    Harness harness;
    harness.pump_sensors = true;
    begin(harness);

    check(CrabitSdkVerify_Request(kNonce) == CRABIT_SDK_VERIFY_QUEUED,
          "unsupported-accel request was not queued");
    pump(harness, 2500);

    const char* const steps[] = {"arm",  "enter",     "frame", "accel", "pressure",
                                 "temperature", "exit", "root", "done"};
    checkSteps(harness, steps, sizeof(steps) / sizeof(steps[0]));

    const Line* accel = findStep(harness, "accel");
    check(accel && accel->result == "ok",
          "a non-Valid accel sample suppressed the accel stage");
    if (accel) {
        check(accel->field("status") == "0", "unsupported accel did not report NotSupported");
        check(accel->field("x") == "na" && accel->field("y") == "na" &&
                  accel->field("z") == "na",
              "unsupported accel fabricated axis values");
        uint32_t ignored = 0;
        checkFieldU32(*accel, "age", &ignored);
        checkFieldU32(*accel, "seq", &ignored);
        checkFieldU32(*accel, "at", &ignored);
    }

    const Line* pressure = findStep(harness, "pressure");
    const Line* temperature = findStep(harness, "temperature");
    check(pressure && pressure->field("status") == "2",
          "pressure should still be independently Valid");
    check(temperature && temperature->field("status") == "2",
          "temperature should still be independently Valid");

    const Line* done = findStep(harness, "done");
    check(done && done->result == "ok", "the stage-emitting session did not finish");

    end(harness);
}

// The observer identifies the App during onCreate but does not accept that
// sample as data.  The proof must wait for a post-entry onTick observation and
// fail closed when none arrives, rather than reusing the early sample or
// silently falling back to the Timer stages.
void testEarlyObservationIsIgnored() {
    launch_mode = LaunchMode::EarlyReport;
    SensorFixture::instance().reset();

    Harness harness;
    begin(harness);

    check(CrabitSdkVerify_Request(kNonce) == CRABIT_SDK_VERIFY_QUEUED,
          "early-observation request was not queued");
    pump(harness, 2500);

    const char* const steps[] = {"arm", "enter", "frame", "accel", "exit", "root", "done"};
    checkSteps(harness, steps, sizeof(steps) / sizeof(steps[0]));

    check(findStep(harness, "input") == nullptr,
          "an instrumented App fell back to the Timer input stage");
    check(findStep(harness, "pressure") == nullptr,
          "a missing post-entry observation fabricated the pressure stage");
    check(findStep(harness, "temperature") == nullptr,
          "a missing post-entry observation fabricated the temperature stage");

    const Line* frame = findStep(harness, "frame");
    check(frame && frame->result == "ok", "the settled Dashboard frame was not reported");
    const Line* accel = findStep(harness, "accel");
    check(accel && accel->result == "fail",
          "the missing post-entry observation did not fail the accel stage");
    if (accel)
        check(accel->field("reason") == "noobserve",
              "the failed accel stage did not name the missing observation");
    const Line* done = findStep(harness, "done");
    check(done && done->result == "fail", "the failed session did not report done=fail");

    end(harness);
}

} // namespace

namespace crabit {
namespace sdk {
namespace internal {

// The firmware provides this from the generated App entry.  The fixture selects
// one of the real App classes above so the exact proof path is exercised.
const char* launchSelectedApp() {
    switch (launch_mode) {
    case LaunchMode::Dashboard:
        return launchApp(crabitSdkCreateApp);
    case LaunchMode::EarlyReport:
        return launchApp([]() -> Application* { return new EarlyReportApp(); });
    case LaunchMode::Static:
        return launchApp([]() -> Application* { return new StaticApp(); });
    }
    return nullptr;
}

} // namespace internal
} // namespace sdk
} // namespace crabit

int main() {
    testDashboardSession();
    testUnsupportedAccelerationStaysNa();
    testEarlyObservationIsIgnored();
    if (failures() != 0) {
        std::fprintf(stderr, "%d Dashboard runtime proof check(s) failed\n", failures());
        return 1;
    }
    std::printf("crabit_sdk_runtime_proof_dashboard ok\n");
    return 0;
}

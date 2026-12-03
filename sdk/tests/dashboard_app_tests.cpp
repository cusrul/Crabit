#include "host.h"
#include "phone_fixture.h"
#include "sensor_fixture.h"

#include "../examples/dashboard/app.h"

#include <algorithm>
#include <cstdio>
#include <cstring>
#include <string>

namespace {

using crabit::sdk::host::Clock;
using crabit::sdk::host::FrameCanvas;
using crabit::sdk::host::HostMemory;
using crabit::sdk::host::QueuedInput;
using crabit::sdk::host::SensorFixture;
using crabit::sdk::host::setPhoneFixture;
namespace phone = crabit::sdk::phone;

int g_failures = 0;

void check(bool condition, const char* message) {
    if (!condition) {
        std::fprintf(stderr, "FAIL: %s\n", message);
        ++g_failures;
    }
}

class DummyRootApp : public Application {
   public:
    const char* getAppName() override { return "ROOT"; }
    Widget* buildUI() override {
        return new Container(new Text("ROOT", 8), 128, 64, 0, false, 0);
    }
};

void saveFrame(const FrameCanvas& canvas, const char* directory, const char* filename) {
    if (directory)
        check(canvas.saveBmp((std::string(directory) + "/" + filename).c_str()),
              "could not save Dashboard frame to the requested directory");
}

// Use the same Dashboard factory and lifecycle as firmware. The phone
// fixture injects snapshots; it does not simulate BLE or the STM32 RTC.
void testDashboardLifecycle(const char* evidence_dir) {
    HostMemory memory;
    FrameCanvas canvas;
    QueuedInput input;
    Clock::init(1000);
    const uint32_t synced = 1763596800;
    const phone::Forecast forecast{20251120, 3, -25, 184, 20};
    setPhoneFixture(phone::Connection::Authenticated);
    SensorFixture::instance().reset();
    SensorFixture::instance().pump(1000);
    input.init();

    WindowManager window(&canvas, &input);
    AppManager::init(&canvas, &input);
    AppManager::launch(new DummyRootApp());
    check(window.getStackSize() == 1, "root app was not pushed");

    Application* app = crabitSdkCreateApp();
    check(app != nullptr, "dashboard factory returned null");
    if (!app) {
        AppManager::shutdown();
        return;
    }
    check(app->getMode() == APP_MODE_COOPERATIVE,
          "dashboard must use APP_MODE_COOPERATIVE");
    check(app->getAppName() != nullptr &&
              std::strcmp(app->getAppName(), "DASHBOARD") == 0,
          "dashboard app name");

    AppManager::launch(app);
    check(window.getStackSize() == 2, "dashboard was not pushed above the root");

    Clock::set(1100);
    AppManager::tick();
    window.drawFrame();
    check(canvas.displayCount() > 0, "dashboard never produced a frame");
    check(canvas.anyLit(), "dashboard rendered a blank frame");
    const auto no_weather = canvas.pixels();
    saveFrame(canvas, evidence_dir, "01-auth-no-weather.bmp");

    const auto renderAt = [&](uint32_t tick) {
        Clock::set(tick);
        AppManager::tick();
        window.drawFrame();
    };
    const auto checkTransition = [&](const auto& previous, const char* message) {
        const auto& current = canvas.pixels();
        // The header fits in the top 12 rows. The four sensor value rows
        // below it stay fixed; the bottom two status rows show advancing age.
        const auto first_sensor_row = 12 * canvas.width();
        const auto after_sensor_values = 44 * canvas.width();
        check(!std::equal(current.begin(), current.begin() + first_sensor_row, previous.begin()),
              message);
        check(std::equal(current.begin() + first_sensor_row, current.begin() + after_sensor_values,
                         previous.begin() + first_sensor_row),
              "phone transition altered the sensor values");
    };
    crabit::sdk::example::DashboardModel model;
    model.reset();
    model.updatePhone(phone::latest());
    check(std::strcmp(model.phoneLine(), "BLE AUTH NO WX") == 0, "pre-sync label");

    setPhoneFixture(phone::Connection::Authenticated, synced, synced, forecast);
    renderAt(1200);
    checkTransition(no_weather, "initial sync did not change the Dashboard header");
    const auto online = canvas.pixels();
    saveFrame(canvas, evidence_dir, "02-auth-synced.bmp");
    model.updatePhone(phone::latest());
    check(std::strcmp(model.phoneLine(), "BLE AUTH -3/18C") == 0, "synced forecast label");

    // Keep sensor presentation stable while only the phone data changes.
    setPhoneFixture(phone::Connection::Offline, synced,
                    synced + phone::kWeatherFreshnessSeconds - 1, forecast);
    renderAt(1300);
    checkTransition(online, "disconnect did not change the Dashboard header");
    const auto offline = canvas.pixels();
    saveFrame(canvas, evidence_dir, "03-offline-cached.bmp");
    const auto cached = phone::latest();
    check(cached.weather == phone::WeatherStatus::Fresh && cached.first_day.date == 20251120,
          "offline forecast was not retained through the last fresh second");

    setPhoneFixture(phone::Connection::Offline, synced,
                    synced + phone::kWeatherFreshnessSeconds, forecast);
    renderAt(1400);
    checkTransition(offline, "expiry did not change the Dashboard header");
    saveFrame(canvas, evidence_dir, "04-offline-stale.bmp");
    const auto expired = phone::latest();
    check(expired.weather == phone::WeatherStatus::Stale && !expired.first_day.date &&
              expired.updated_at_unix_s == synced,
          "expiry did not clear the forecast while preserving its timestamp");

    model.updatePhone(cached);
    check(std::strcmp(model.phoneLine(), "BLE OFF -3/18C") == 0, "offline cache label");
    model.updatePhone(expired);
    check(std::strcmp(model.phoneLine(), "BLE OFF WX STALE") == 0, "stale label leaked a value");
    setPhoneFixture(phone::Connection::Connected, synced, synced - 1, forecast);
    check(phone::latest().weather == phone::WeatherStatus::Stale, "clock rollback looked fresh");
    setPhoneFixture(phone::Connection::Connected, synced, 0, forecast);
    check(phone::latest().weather == phone::WeatherStatus::Stale, "unknown clock looked fresh");
    setPhoneFixture(phone::Connection::Offline);
    check(phone::latest().weather == phone::WeatherStatus::NoSample, "absent cache looked stale");
    setPhoneFixture(phone::Connection::NotSupported);
    check(phone::latest().weather == phone::WeatherStatus::NotSupported,
          "unsupported platform looked offline");
    setPhoneFixture(phone::Connection::Offline, synced,
                    synced + phone::kWeatherFreshnessSeconds, forecast);
    const unsigned displays_before_sensor_expiry = canvas.displayCount();

    // No new fixture pump: the next poll must render stale data without
    // blocking or touching a hardware source.
    Clock::set(5000);
    AppManager::tick();
    window.drawFrame();
    check(canvas.displayCount() > displays_before_sensor_expiry,
          "dashboard did not redraw stale sensor data");

    input.push(EVT_BACK);
    window.update();
    window.drawFrame();
    check(window.getStackSize() == 1, "BACK did not remove the dashboard");

    AppManager::shutdown();
    check(window.getStackSize() == 0, "shutdown did not clear the page stack");
}

} // namespace

int main(int argc, char** argv) {
    if (argc != 1 && (argc != 3 || std::strcmp(argv[1], "--evidence-dir") != 0)) {
        std::fprintf(stderr, "Usage: crabit_dashboard_app_tests [--evidence-dir DIR]\n");
        return 2;
    }
    testDashboardLifecycle(argc == 3 ? argv[2] : nullptr);
    if (g_failures != 0) {
        std::fprintf(stderr, "%d dashboard check(s) failed\n", g_failures);
        return 1;
    }
    std::printf("crabit_dashboard_app ok\n");
    return 0;
}

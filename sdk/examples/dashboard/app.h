#ifndef CRABIT_SDK_EXAMPLE_DASHBOARD_APP_H
#define CRABIT_SDK_EXAMPLE_DASHBOARD_APP_H

// Portable Crabit SDK v0.1 sensor dashboard.
//
// Files in this folder:
//   app.json             manifest consumed by tools/crabit_sdk.py and CMake
//   app.h                App implementation plus the required shared factory
//   dashboard_model.h    UI-independent formatting/status model
//
// The app reads the platform's latest published samples through
// crabit/sensors.h.  That API never starts an I2C transfer or changes a power
// path; the STM32 adapter copies the existing sensor snapshot.  The Windows
// preview uses the deterministic host fixture.
//
// Text is ASCII-only because the product font pool is generated from existing
// firmware strings; ASCII uses NanoUI's built-in 5x7 font on both targets.

#include "crabit/sdk.h"
#include "crabit/sensors.h"

#include "dashboard_model.h"

#if defined(CRABIT_SDK_VERIFY)
#include "crabit_sdk_verify_observer.h"
#endif

class CrabitSdkDashboardApp : public Application {
   public:
    const char* getAppName() override { return "DASHBOARD"; }

    AppMode getMode() override { return APP_MODE_COOPERATIVE; }

    void onCreate() override {
        model_.reset();
        polled_ = false;
        last_poll_ms_ = crabit::sdk::nowMs();
        pollSensors();
    }

    Widget* buildUI() override {
        return new Container(
            new Column({
                new Text(model_.phoneLine(), 8),
                new Text(model_.accelXY(), 8),
                new Text(model_.accelZ(), 8),
                new Text(model_.pressure(), 8),
                new Text(model_.temperature(), 8),
                new Text(model_.accelStatus(), 8),
                new Text(model_.baroStatus(), 8),
            }),
            128, 64, 2, false, 0);
    }

    void onTick() override {
        const uint32_t now = crabit::sdk::nowMs();
        if (!polled_ || now - last_poll_ms_ >= kPollIntervalMs) {
            last_poll_ms_ = now;
            pollSensors();
        }
    }

   private:
    static constexpr uint32_t kPollIntervalMs = 100;

    void pollSensors() {
        polled_ = true;

        crabit::sdk::sensors::AccelerationSample acceleration;
        crabit::sdk::sensors::PressureSample pressure;
        crabit::sdk::sensors::TemperatureSample temperature;
        crabit::sdk::sensors::latest(&acceleration);
        crabit::sdk::sensors::latest(&pressure);
        crabit::sdk::sensors::latest(&temperature);

        const bool phone_changed = model_.updatePhone(crabit::sdk::phone::latest());
        if (model_.update(acceleration, pressure, temperature) || phone_changed)
            crabit::sdk::requestRedraw();

#if defined(CRABIT_SDK_VERIFY)
        // Development-only same-sample observation: the proof records exactly
        // the three typed samples the display model just consumed.  An onCreate
        // call only identifies the App as instrumented; sample data is accepted
        // only after the proof owns this page.  Ordinary preview/product builds
        // do not define CRABIT_SDK_VERIFY and never emit this call.
        crabit::sdk::internal::reportDashboardSamples(this, acceleration, pressure,
                                                       temperature);
#endif
    }

    crabit::sdk::example::DashboardModel model_;
    uint32_t last_poll_ms_ = 0;
    bool polled_ = false;
};

// Required SDK v0.1 factory.  Both firmware and preview include app.h and call
// this shared inline function; ownership transfers to AppManager.
inline Application* crabitSdkCreateApp() { return new CrabitSdkDashboardApp(); }

#endif // CRABIT_SDK_EXAMPLE_DASHBOARD_APP_H

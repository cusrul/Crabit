#ifndef CRABIT_SDK_EXAMPLE_TIMER_APP_H
#define CRABIT_SDK_EXAMPLE_TIMER_APP_H

// Portable Crabit SDK v0.1 example.
//
// Files in this folder:
//   app.json       manifest consumed by tools/crabit_sdk.py and CMake
//   app.h          App implementation plus the required shared factory
//   timer_model.h  UI-independent state machine
//
// The UI is ASCII-only on purpose.  The product font pool is generated from
// strings visible in the existing firmware; adding new Chinese text to an SDK
// app would require regenerating that product asset set (outside SDK v0.1).
// ASCII uses NanoUI's built-in 5x7 font and renders identically on the watch
// and in the Windows preview.

#include "crabit/sdk.h"

#include "timer_model.h"

#include <stdio.h>
#include <string.h>

class CrabitSdkTimerApp : public Application {
   public:
    CrabitSdkTimerApp() { refreshText(); }

    const char* getAppName() override { return "TIMER"; }

    AppMode getMode() override { return APP_MODE_COOPERATIVE; }

    void onCreate() override {
        activeApp() = this;
        model_.reset(crabit::sdk::nowMs());
        refreshText();
    }

    void onDestroy() override {
        if (activeApp() == this)
            activeApp() = nullptr;
    }

    Widget* buildUI() override {
        return new Container(
            new Column({
                new Row({
                    new Text("TIMER", 8),
                    new Spacer(),
                    new Container(new Text(state_text_, 8), 44, 10, 0, false, 0),
                }),
                new SizedBox(0, 2),
                new Container(new Text(elapsed_text_, 16), 124, 20, 0, false, 0),
                new SizedBox(0, 2),
                new Row({
                    new Button(
                        new Container(new Text("RUN/PAUSE", 8), 64, 14, 0, true, 2),
                        &CrabitSdkTimerApp::toggleActive),
                    new SizedBox(4, 0),
                    new Button(new Container(new Text("RESET", 8), 44, 14, 0, true, 2),
                               &CrabitSdkTimerApp::resetActive),
                }),
            }),
            128, 64, 2, false, 0);
    }

    void onTick() override {
        model_.update(crabit::sdk::nowMs());
        if (refreshText())
            crabit::sdk::requestRedraw();
    }

   private:
    static CrabitSdkTimerApp*& activeApp() {
        static CrabitSdkTimerApp* app = nullptr;
        return app;
    }

    static void toggleActive() {
        if (!activeApp())
            return;
        activeApp()->model_.toggle(crabit::sdk::nowMs());
        if (activeApp()->refreshText())
            crabit::sdk::requestRedraw();
    }

    static void resetActive() {
        if (!activeApp())
            return;
        activeApp()->model_.reset(crabit::sdk::nowMs());
        if (activeApp()->refreshText())
            crabit::sdk::requestRedraw();
    }

    bool refreshText() {
        bool changed = false;

        char next_elapsed[16];
        crabit::sdk::example::TimerModel::formatElapsed(model_.elapsedMs(), next_elapsed,
                                                        sizeof(next_elapsed));
        if (strcmp(next_elapsed, elapsed_text_) != 0) {
            snprintf(elapsed_text_, sizeof(elapsed_text_), "%s", next_elapsed);
            changed = true;
        }

        const char* next_state = "IDLE";
        if (model_.state() == crabit::sdk::example::TimerModel::RUNNING)
            next_state = "RUN";
        else if (model_.state() == crabit::sdk::example::TimerModel::PAUSED)
            next_state = "PAUSE";
        if (strcmp(next_state, state_text_) != 0) {
            snprintf(state_text_, sizeof(state_text_), "%s", next_state);
            changed = true;
        }

        return changed;
    }

    crabit::sdk::example::TimerModel model_;
    char elapsed_text_[16] = "00:00.0";
    char state_text_[8] = "IDLE";
};

// Required SDK v0.1 factory.  Both firmware and preview include app.h and call
// this shared inline function; ownership transfers to AppManager.
inline Application* crabitSdkCreateApp() { return new CrabitSdkTimerApp(); }

#endif // CRABIT_SDK_EXAMPLE_TIMER_APP_H

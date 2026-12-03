#pragma once

#include "app_real/app_clock.h"

#if defined(NANOUI_SIMULATOR)
namespace {
// The first slice previews the face, not the watch's hardware-backed menu.
class SimulatedMenu final : public Application {
public:
    const char* getAppName() override { return "SIMULATED MENU"; }
    Widget* buildUI() override {
        return new Align(new Text("Menu not simulated", 8));
    }
};
}
inline Application* createLauncherApp() { return new SimulatedMenu(); }
#else
#include "app_real/launcher.h"
#endif

inline Application* crabitSdkCreateApp() { return new ClockApp(); }

#ifndef CRABIT_SDK_APP_LAUNCH_H
#define CRABIT_SDK_APP_LAUNCH_H

#include <NanoUI/NanoUI.h>

namespace crabit::sdk::internal {

// Name is borrowed from the active App; copy it before the App can exit.
inline const char* launchApp(Application* (*create)()) {
    Application* app = create();
    if (!app)
        return nullptr;
    const char* name = app->getAppName();
    if (!name || !*name) {
        delete app;
        return nullptr;
    }
    return AppManager::tryLaunchCooperativePage(app) ? name : nullptr;
}

const char* launchSelectedApp();

} // namespace crabit::sdk::internal

#endif

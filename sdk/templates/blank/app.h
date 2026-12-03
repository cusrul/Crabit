#pragma once

#include "crabit/sdk.h"

class CrabitStarterApp : public Application {
   public:
    const char* getAppName() override { return "MY APP"; }
    AppMode getMode() override { return APP_MODE_COOPERATIVE; }

    Widget* buildUI() override {
        return new Container(new Text("HELLO CRABIT", 8), 128, 64, 0, false, 0);
    }
};

inline Application* crabitSdkCreateApp() { return new CrabitStarterApp(); }

#ifndef CRABIT_SDK_ACCEPTANCE_A7_KV_APP_H
#define CRABIT_SDK_ACCEPTANCE_A7_KV_APP_H

// Offline acceptance App for the public SDK storage interface.
//
// Files in this folder:
//   app.json          manifest consumed by tools/crabit_sdk.py and CMake
//   app.h             NanoUI App plus the required shared factory
//   kv_probe_model.h  UI-independent model; host tests inject fake load/save
//   README.md         controls, expected screens and host-test interface
//
// This App is not a public example and has no default build target.  It must be
// built only by the non-deployable STM32 A7 offline profile that defines
// CRABIT_SDK_KV_ADAPTER_PROBE and reserves KV pages 118-119.  In any other
// build the public calls return NotSupported and the screen says so.
//
// Storage is accessed only through crabit/storage.h.  The App never includes
// flash_store.h, app_kv_snapshot.h or any raw Flash/hardware path.
//
// Startup is one load.  No callback writes; SAVE and TRY 257 only run from the
// two explicit buttons.  BACK uses the existing AppManager page removal.

#include "crabit/sdk.h"
#include "crabit/storage.h"

#include "kv_probe_model.h"

#include <stdio.h>
#include <string.h>

class CrabitSdkA7KvApp : public Application {
   public:
    CrabitSdkA7KvApp() {
        model_.bind(&crabit::sdk::storage::load, &crabit::sdk::storage::save);
        refreshText();
    }

    const char* getAppName() override { return "A7 KV"; }

    AppMode getMode() override { return APP_MODE_COOPERATIVE; }

    void onCreate() override {
        activeApp() = this;
        model_.start(); // exactly one load, never a save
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
                    new Text("A7 KV", 8),
                    new Spacer(),
                    new Container(new Text(state_text_, 8), 46, 10, 0, true, 1),
                }),
                new SizedBox(0, 1),
                new Text(load_text_, 8),
                new SizedBox(0, 1),
                new Text(data_text_, 8),
                new SizedBox(0, 2),
                new Row({
                    new Button(
                        new Container(new Text(save_text_, 8), 64, 14, 0, true, 2),
                        &CrabitSdkA7KvApp::pressSave),
                    new SizedBox(4, 0),
                    new Button(
                        new Container(new Text("TRY 257", 8), 56, 14, 0, true, 2),
                        &CrabitSdkA7KvApp::pressOverQuota),
                }),
                new SizedBox(0, 2),
                new Row({
                    new Text(action_text_, 8),
                    new Spacer(),
                    new Text("BACK", 8),
                }),
            }),
            128, 64, 2, false, 0);
    }

   private:
    static CrabitSdkA7KvApp*& activeApp() {
        static CrabitSdkA7KvApp* app = nullptr;
        return app;
    }

    static void pressSave() {
        if (!activeApp())
            return;
        activeApp()->model_.saveNext();
        activeApp()->refreshText();
        crabit::sdk::requestLayout();
    }

    static void pressOverQuota() {
        if (!activeApp())
            return;
        activeApp()->model_.tryOverQuota();
        activeApp()->refreshText();
        crabit::sdk::requestLayout();
    }

    static bool assign(char* out, size_t out_size, const char* text) {
        if (!out || out_size == 0 || !text)
            return false;
        if (strncmp(out, text, out_size) == 0)
            return false;
        snprintf(out, out_size, "%s", text);
        return true;
    }

    void refreshText() {
        char next[24];

        model_.formatState(next, sizeof(next));
        assign(state_text_, sizeof(state_text_), next);

        model_.formatLoad(next, sizeof(next));
        assign(load_text_, sizeof(load_text_), next);

        model_.formatData(next, sizeof(next));
        assign(data_text_, sizeof(data_text_), next);

        model_.formatSaveLabel(next, sizeof(next));
        assign(save_text_, sizeof(save_text_), next);

        model_.formatAction(next, sizeof(next));
        assign(action_text_, sizeof(action_text_), next);
    }

    crabit::sdk::acceptance::KvProbeModel model_;
    char state_text_[10] = "--";
    char load_text_[20] = "LOAD --";
    char data_text_[24] = "SZ --";
    char save_text_[10] = "SAVE A";
    char action_text_[24] = "IDLE - NO WRITE";
};

// Required SDK v0.1 factory.  Both firmware and preview call this entry;
// ownership transfers to AppManager.
inline Application* crabitSdkCreateApp() { return new CrabitSdkA7KvApp(); }

#endif // CRABIT_SDK_ACCEPTANCE_A7_KV_APP_H

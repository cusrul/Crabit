// Host test for the fail-closed paths of the development-only runtime proof.
//
// These cases must never report a successful session: a launcher that refuses,
// an App whose input produces no visible change, a run-gate abort and a busy
// entry gate. Each case still has to leave the root page restored.

#include "runtime_proof_harness.h"

#include "crabit_sdk_app_launch.h"

#include <cstdio>

#ifndef CRABIT_SDK_APP_ID
#error "CRABIT_SDK_APP_ID must be defined for the runtime proof test"
#endif
#ifndef CRABIT_SDK_VERIFY_BUILD_ID
#error "CRABIT_SDK_VERIFY_BUILD_ID must be defined for the runtime proof test"
#endif

namespace {

using namespace crabit::sdk::proof_test;

constexpr uint32_t kNonce = 0x00c0ffee;

// A page with no focusable Widget: the injected OK can never change it.
class StaticApp : public Application {
   public:
    const char* getAppName() override { return "STATIC"; }
    Widget* buildUI() override {
        return new Container(new Text("STATIC", 16), 128, 64, 0, false, 0);
    }
};

// A page that keeps repainting on its own, so only the run gate can stop it.
class TickingApp : public Application {
   public:
    const char* getAppName() override { return "TICK"; }
    Widget* buildUI() override {
        return new Container(new Column({new Text(label_, 16),
                                         new Button(new Text("GO", 8), []() {})}),
                             128, 64, 0, false, 0);
    }
    void onTick() override {
        const uint32_t now = hal_get_ticks();
        if (now - last_ < 100)
            return;
        last_ = now;
        std::snprintf(label_, sizeof(label_), "%lu", static_cast<unsigned long>(now / 100));
        if (WindowManager::instance)
            WindowManager::instance->markDirty();
    }

   private:
    char label_[12] = "TICK";
    uint32_t last_ = 0;
};

class FrameApp : public Application {
   public:
    const char* getAppName() override { return "FRAME"; }
    AppMode getMode() override { return APP_MODE_FRAME; }
};

enum class LaunchMode { Refuse, Static, Ticking };

LaunchMode launch_mode = LaunchMode::Refuse;
int launch_calls = 0;

} // namespace

namespace crabit {
namespace sdk {
namespace internal {

// The firmware provides this from the generated app entry. The refusal test
// supplies its own so it can drive the state machine without a real App.
const char* launchSelectedApp() {
    ++launch_calls;
    switch (launch_mode) {
    case LaunchMode::Static:
        return launchApp([]() -> Application* { return new StaticApp(); });
    case LaunchMode::Ticking:
        return launchApp([]() -> Application* { return new TickingApp(); });
    case LaunchMode::Refuse:
        break;
    }
    return nullptr;
}

} // namespace internal
} // namespace sdk
} // namespace crabit

namespace {

void resetLauncher(LaunchMode mode) {
    launch_mode = mode;
    launch_calls = 0;
}

void testRefusedLaunch() {
    Harness harness;
    begin(harness);
    resetLauncher(LaunchMode::Refuse);

    check(CrabitSdkVerify_Request(kNonce) == CRABIT_SDK_VERIFY_QUEUED, "request was not queued");
    pump(harness, 1500);

    const Line* enter = findStep(harness, "enter");
    check(enter && enter->result == "fail", "a refused launch was not reported");
    if (enter) {
        check(enter->field("reason") == "launch", "the refused launch lost its reason");
        check(enter->field("pages") == "1", "a refused launch changed the page stack");
    }
    const Line* exit = findStep(harness, "exit");
    check(exit && exit->result == "ok", "the root page was not confirmed after a refused launch");
    const Line* done = findStep(harness, "done");
    check(done && done->result == "fail", "a refused launch produced a successful session");
    if (done)
        check(done->field("reason") == "launch", "done lost the refused-launch reason");
    check(harness.window.getStackSize() == 1, "a refused launch left an extra page");

    end(harness);
}

void testAppWithoutVisibleUpdate() {
    Harness harness;
    begin(harness);
    resetLauncher(LaunchMode::Static);

    check(CrabitSdkVerify_Request(kNonce) == CRABIT_SDK_VERIFY_QUEUED, "request was not queued");
    pump(harness, 4000);

    const Line* input = findStep(harness, "input");
    check(input && input->result == "ok", "input was not reported for the static App");
    const Line* update = findStep(harness, "update");
    check(update && update->result == "fail", "a page that never changes was reported as running");
    if (update)
        check(update->field("reason") == "static", "the static page did not report its reason");
    const Line* exit = findStep(harness, "exit");
    check(exit && exit->result == "ok", "the static App was not left with system BACK");
    const Line* root = findStep(harness, "root");
    check(root && root->result == "ok", "the root page was not restored");
    const Line* done = findStep(harness, "done");
    check(done && done->result == "fail", "a static page produced a successful session");
    if (done)
        check(done->field("reason") == "static", "done lost the static-page reason");
    check(harness.window.getStackSize() == 1, "the static App page is still open");

    end(harness);
}

void testRunGateAbort() {
    Harness harness;
    begin(harness);
    resetLauncher(LaunchMode::Ticking);

    check(CrabitSdkVerify_Request(kNonce) == CRABIT_SDK_VERIFY_QUEUED, "request was not queued");
    // Stop as soon as the injected input exists but before the App is measured.
    for (int i = 0; i < 200 && !findStep(harness, "input"); ++i)
        pump(harness, 16);
    check(findStep(harness, "input") != nullptr, "the running App never received input");
    harness.run_reason = "bw16";
    pump(harness, 2000);

    const Line* update = findStep(harness, "update");
    check(update == nullptr, "the session measured frames after the run gate closed");
    const Line* exit = findStep(harness, "exit");
    check(exit && exit->result == "ok", "the aborted App page was not left");
    const Line* done = findStep(harness, "done");
    check(done && done->result == "fail", "an aborted session reported success");
    if (done)
        check(done->field("reason") == "bw16", "done lost the aborted-session reason");
    check(harness.window.getStackSize() == 1, "the aborted App page is still open");

    harness.run_reason = nullptr;
    end(harness);
}

void testFrameAppTakesForeground() {
    Harness harness;
    begin(harness);
    resetLauncher(LaunchMode::Ticking);

    check(CrabitSdkVerify_Request(kNonce) == CRABIT_SDK_VERIFY_QUEUED, "request was not queued");
    for (int i = 0; i < 200 && !findStep(harness, "input"); ++i)
        pump(harness, 16);
    check(findStep(harness, "input") != nullptr, "the running App never received input");
    const auto* proof_owner = harness.window.getPageOwner();
    AppManager::launch(new FrameApp());
    check(AppManager::frameAppActive(), "the FRAME App did not take the foreground");
    harness.run_reason = "frame_app";
    pump(harness, 2000);

    const Line* exit = findStep(harness, "exit");
    check(exit && exit->result == "fail" && exit->field("reason") == "frame_app",
          "the proof did not refuse cleanup with a different foreground App");
    const Line* done = findStep(harness, "done");
    check(done && done->result == "fail", "the interrupted session reported success");
    check(AppManager::frameAppActive(), "proof cleanup exited the unrelated FRAME App");
    check(harness.window.getStackSize() == 2 && harness.window.getPageOwner() == proof_owner,
          "proof cleanup mutated the page stack under the FRAME App");
    end(harness);
}

void testEnterGateRefusal() {
    Harness harness;
    begin(harness);
    resetLauncher(LaunchMode::Ticking);

    harness.enter_reason = "uart";
    check(CrabitSdkVerify_Request(kNonce) == CRABIT_SDK_VERIFY_QUEUED, "request was not queued");
    pump(harness, 500);

    const Line* arm = findStep(harness, "arm");
    check(arm && arm->result == "reject", "a closed entry gate was not refused");
    if (arm)
        check(arm->field("reason") == "uart", "the entry refusal lost its reason");
    check(launch_calls == 0, "the launcher ran with a closed entry gate");
    check(harness.prepare_calls == 0, "screen preparation ran with a closed entry gate");
    check(harness.lines.size() == 1, "a refused entry produced more than the arm line");
    check(harness.window.getStackSize() == 1, "a refused entry changed the page stack");

    harness.enter_reason = nullptr;
    end(harness);
}

void testScreenPreparationRefusal() {
    Harness harness;
    begin(harness);
    resetLauncher(LaunchMode::Ticking);
    harness.prepare_reason = "screen";

    check(CrabitSdkVerify_Request(kNonce) == CRABIT_SDK_VERIFY_QUEUED, "request was not queued");
    pump(harness, 500);

    const Line* arm = findStep(harness, "arm");
    check(arm && arm->result == "reject" && arm->field("reason") == "screen",
          "screen preparation refusal was not reported");
    check(harness.prepare_calls == 1, "screen preparation was not attempted exactly once");
    check(launch_calls == 0, "the launcher ran after failed screen preparation");
    end(harness);
}

} // namespace

int main() {
    testRefusedLaunch();
    testAppWithoutVisibleUpdate();
    testRunGateAbort();
    testFrameAppTakesForeground();
    testEnterGateRefusal();
    testScreenPreparationRefusal();
    if (failures() != 0) {
        std::fprintf(stderr, "%d SDK runtime proof refusal check(s) failed\n", failures());
        return 1;
    }
    std::printf("crabit_sdk_runtime_proof_refusal ok\n");
    return 0;
}

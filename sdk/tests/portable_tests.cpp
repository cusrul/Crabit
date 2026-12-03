#include "host.h"

#include "crabit_sdk_app_launch.h"

#include <cstdio>
#include <cstring>

namespace {

using crabit::sdk::host::Clock;
using crabit::sdk::host::FrameCanvas;
using crabit::sdk::host::QueuedInput;

int g_failures = 0;

void check(bool condition, const char* message) {
    if (!condition) {
        std::fprintf(stderr, "FAIL: %s\n", message);
        ++g_failures;
    }
}

int root_ticks = 0;

class DummyRootApp : public Application {
   public:
    const char* getAppName() override { return "ROOT"; }
    void onTick() override { ++root_ticks; }
    Widget* buildUI() override {
        return new Container(new Text("ROOT", 8), 128, 64, 0, false, 0);
    }
};

struct StartupCalls {
    int created = 0, built = 0, destroyed = 0, deleted = 0;
};

StartupCalls startup;

class RejectedApp : public Application {
   public:
    RejectedApp(const char* name, AppMode mode) : name_(name), mode_(mode) {}
    ~RejectedApp() override { ++startup.deleted; }
    const char* getAppName() override { return name_; }
    AppMode getMode() override { return mode_; }
    void onCreate() override { ++startup.created; }
    Widget* buildUI() override {
        ++startup.built;
        return nullptr;
    }
    void onDestroy() override { ++startup.destroyed; }

   private:
    const char* name_;
    AppMode mode_;
};

void testFailedLaunches(WindowManager& window) {
    using crabit::sdk::internal::launchApp;
    check(!launchApp([]() -> Application* { return nullptr; }), "null factory was accepted");
    check(!launchApp([]() -> Application* { return new RejectedApp("", APP_MODE_COOPERATIVE); }),
          "unnamed app was accepted");
    check(!launchApp([]() -> Application* { return new RejectedApp("BG", APP_MODE_BACKGROUND); }),
          "background app was accepted");
    check(startup.created == 0 && startup.deleted == 2, "invalid apps reached startup or leaked");
    check(!launchApp([]() -> Application* { return new RejectedApp("EMPTY", APP_MODE_COOPERATIVE); }),
          "app without a page was accepted");
    check(startup.created == 1 && startup.built == 1 && startup.destroyed == 1 &&
              startup.deleted == 3,
          "failed startup did not clean up exactly once");
    check(window.getStackSize() == 1, "failed startup changed page depth");
    AppManager::tick();
    check(root_ticks == 1, "failed startup left another app above the root");

#if !NANOUI_DYNAMIC_STORAGE
    const size_t capacity = NanoUI::EmbeddedVector<Widget*>{}.capacity();
    for (size_t i = window.getStackSize(); i < capacity; ++i)
        window.push(new Text("FILL", 8));
    check(!launchApp([]() -> Application* { return new RejectedApp("FULL", APP_MODE_COOPERATIVE); }),
          "app launched over a full page stack");
    check(window.getStackSize() == capacity && startup.created == 1 && startup.deleted == 4,
          "full page stack changed or invoked startup");
    while (window.getStackSize() > 1)
        window.pop();
#endif
}

// Verifies the shared factory contract and the real AppManager/WindowManager
// lifecycle used by both the firmware launcher and the preview.
void testFactoryAndLifecycle() {
    crabit::sdk::host::HostMemory memory;
    FrameCanvas canvas;
    QueuedInput input;
    Clock::init(1000);
    input.init();

    WindowManager window(&canvas, &input);
    AppManager::init(&canvas, &input);

    Application* root = new DummyRootApp();
    AppManager::launch(root);
    check(window.getStackSize() == 1, "root app was not pushed");

    testFailedLaunches(window);
    using crabit::sdk::internal::launchSelectedApp;
    const char* name = launchSelectedApp();
    check(name && *name, "selected app failed to launch");
    if (!name) {
        AppManager::shutdown();
        return;
    }
    check(window.getStackSize() == 2, "SDK app was not pushed above the root");

    Clock::set(1100);
    AppManager::tick();
    window.drawFrame();
    check(canvas.displayCount() > 0, "SDK app never produced a display frame");
    check(canvas.anyLit(), "SDK app rendered a blank first frame");

    // Back is owned by the existing AppManager hook: the top app is destroyed
    // and the root page is restored.
    input.push(EVT_BACK);
    window.update();
    window.drawFrame();
    check(window.getStackSize() == 1, "BACK did not remove the SDK app");
    check(launchSelectedApp() && window.getStackSize() == 2, "could not reopen the SDK app");

    AppManager::shutdown();
    check(window.getStackSize() == 0, "shutdown did not clear the page stack");
}

} // namespace

int main() {
    testFactoryAndLifecycle();
    if (g_failures != 0) {
        std::fprintf(stderr, "%d SDK contract check(s) failed\n", g_failures);
        return 1;
    }
    std::printf("crabit_sdk_contract ok\n");
    return 0;
}

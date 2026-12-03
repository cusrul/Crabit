#include "host.h"
#include "../acceptance/a7-kv/app.h"

#include <cstdio>
#include <cstdlib>
#include <cstring>

namespace {
using crabit::sdk::acceptance::KvProbeModel;
using crabit::sdk::storage::Result;
using namespace crabit::sdk::host;

uint8_t stored[KvProbeModel::kQuota];
bool present = false;
unsigned loads = 0, saves = 0, requested = 0;

void check(bool condition, const char* message) {
    if (!condition) {
        std::fprintf(stderr, "FAIL: %s\n", message);
        std::exit(1);
    }
}

class RootApp : public Application {
   public:
    const char* getAppName() override { return "ROOT"; }
    Widget* buildUI() override { return new Text("ROOT", 8); }
};
} // namespace

// Test-only ABI shim. The default desktop preview still returns NotSupported.
namespace crabit::sdk::storage::detail {
extern "C" Result crabit_sdk_kv_load(void* data, unsigned capacity, unsigned& length) {
    ++loads;
    if (!present)
        return Result::NotFound;
    if (capacity < sizeof stored)
        return Result::Full;
    std::memcpy(data, stored, sizeof stored);
    length = sizeof stored;
    return Result::Ok;
}

extern "C" Result crabit_sdk_kv_save(const void* data, unsigned length) {
    ++saves;
    requested = length;
    if (length > sizeof stored)
        return Result::Full;
    check(length == sizeof stored, "expected a full-sized payload");
    std::memcpy(stored, data, length);
    present = true;
    return Result::Ok;
}
} // namespace crabit::sdk::storage::detail

int main() {
    HostMemory memory;
    FrameCanvas canvas;
    QueuedInput input;
    Clock::init(1000);
    input.init();
    WindowManager window(&canvas, &input);
    AppManager::init(&canvas, &input);
    AppManager::launch(new RootApp());
    unsigned now = 1000;
    const auto frame = [&] {
        Clock::set(now += 16);
        AppManager::tick();
        window.update();
        window.drawFrame();
    };
    const auto launch = [&] {
        AppManager::launch(crabitSdkCreateApp());
        frame();
        check(window.getStackSize() == 2 && canvas.anyLit(), "fixture did not open and render");
    };

    launch();
    check(loads == 1 && saves == 0, "startup must only load once");
    const auto missing = canvas.pixels();
    input.push(EVT_OK);
    frame();
    check(loads == 2 && saves == 1 && requested == 256, "save did not dispatch and read back");
    check(KvProbeModel::detect(stored, sizeof stored) == KvProbeModel::Pattern::A, "first value");
    check(canvas.pixels() != missing, "save did not redraw");

    input.push(EVT_DOWN);
    for (int i = 0; i < 32; ++i)
        frame();
    const auto beforeRefusal = canvas.pixels();
    input.push(EVT_OK);
    frame();
    check(loads == 3 && saves == 2 && requested == 257, "capacity probe did not dispatch");
    check(KvProbeModel::detect(stored, sizeof stored) == KvProbeModel::Pattern::A, "refusal mutated data");
    check(canvas.pixels() != beforeRefusal, "capacity result did not redraw");

    input.push(EVT_BACK);
    frame();
    check(window.getStackSize() == 1 && loads == 3 && saves == 2, "BACK did not just close the App");
    launch();
    check(loads == 4 && saves == 2 && canvas.pixels() != missing, "reopen did not render the saved state");
    input.push(EVT_OK);
    frame();
    check(loads == 5 && saves == 3 && requested == 256 &&
              KvProbeModel::detect(stored, sizeof stored) == KvProbeModel::Pattern::B,
          "reopen did not choose the next pattern");
    AppManager::shutdown();
    check(window.getStackSize() == 0, "shutdown left a page");
    std::puts("A7 KV headless App lifecycle passed (in-memory test shim only)");
}

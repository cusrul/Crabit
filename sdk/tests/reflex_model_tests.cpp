#include "host.h"

#include "../examples/reflex/app.h"

#include <cstdint>
#include <cstdio>
#include <cstring>

namespace {

using crabit::sdk::example::ReflexModel;
using crabit::sdk::host::Clock;
using crabit::sdk::host::FrameCanvas;
using crabit::sdk::host::HostMemory;
using crabit::sdk::host::QueuedInput;

int g_failures = 0;

void check(bool condition, const char* message) {
    if (!condition) {
        std::fprintf(stderr, "FAIL: %s\n", message);
        ++g_failures;
    }
}

void checkText(const char* actual, const char* expected, const char* message) {
    if (std::strcmp(actual, expected) != 0) {
        std::fprintf(stderr, "FAIL: %s (got '%s', want '%s')\n", message, actual, expected);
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

void testDeterministicStateMachine() {
    ReflexModel game;
    game.reset(1000);
    check(game.state() == ReflexModel::READY, "reset must return to ready");
    check(game.round() == 0, "reset must clear the round count");
    check(!game.hasLastResult() && !game.hasBestResult(), "reset must clear results");

    game.update(1500);
    check(game.state() == ReflexModel::READY, "update must not start a round");

    game.press(1000);
    check(game.state() == ReflexModel::WAITING, "first OK must arm the round");
    check(game.round() == 1, "first OK must count round one");
    check(game.targetAtMs() == 1600, "first deterministic delay must be 600 ms");

    game.update(1599);
    check(game.state() == ReflexModel::WAITING, "target appeared before its delay");
    game.update(1600);
    check(game.state() == ReflexModel::TARGET, "target did not appear on its delay");

    game.press(1834);
    check(game.state() == ReflexModel::RESULT, "target press must produce a result");
    check(game.hasLastResult(), "reaction result was not recorded");
    check(game.lastReactionMs() == 234, "reaction must use the displayed target tick");
    check(game.hasBestResult() && game.bestReactionMs() == 234,
          "first reaction must become the best");

    game.press(2000);
    check(game.state() == ReflexModel::WAITING, "result press must start a new round");
    check(game.round() == 2, "second round count is wrong");
    check(game.targetAtMs() == 2900, "second deterministic delay must be 900 ms");

    game.press(2100);
    check(game.state() == ReflexModel::EARLY, "early press must be reported");
    check(game.lastReactionMs() == 234, "early press must not overwrite the last result");
    check(game.bestReactionMs() == 234, "early press must not overwrite the best result");

    game.press(2200);
    check(game.state() == ReflexModel::WAITING, "early retry must start a new round");
    check(game.round() == 3, "third round count is wrong");
    check(game.targetAtMs() == 2650, "third deterministic delay must be 450 ms");

    game.update(2651);
    check(game.state() == ReflexModel::TARGET, "third target did not appear");
    game.press(2700);
    check(game.lastReactionMs() == 49, "third reaction is wrong");
    check(game.bestReactionMs() == 49, "a faster reaction must replace the best");
}

void testWrappingClock() {
    ReflexModel game;
    const uint32_t start = 0xFFFFFF00u;
    game.reset(start);
    game.press(start);
    check(game.targetAtMs() == 0x00000158u, "wrapping target deadline is wrong");

    game.update(0x00000100u);
    check(game.state() == ReflexModel::WAITING, "wrapped clock armed target too early");
    game.update(0x00000158u);
    check(game.state() == ReflexModel::TARGET, "wrapped target did not appear");

    game.press(0x00000170u);
    check(game.state() == ReflexModel::RESULT, "wrapped reaction was not recorded");
    check(game.lastReactionMs() == 0x18u, "wrapped reaction interval is wrong");
}

void testFormatting() {
    char text[16];
    ReflexModel::formatReaction(0, text, sizeof(text));
    checkText(text, "0MS", "zero reaction formatting");

    ReflexModel::formatReaction(234, text, sizeof(text));
    checkText(text, "234MS", "millisecond reaction formatting");

    ReflexModel::formatReaction(10000, text, sizeof(text));
    checkText(text, "9999MS", "reaction formatting must cap the display");

    char one[1] = {'x'};
    ReflexModel::formatReaction(123, one, sizeof(one));
    check(one[0] == '\0', "one-byte formatting must only write a terminator");
}

// Exercises the same factory, AppManager and WindowManager lifecycle used by
// the firmware launcher: the App is page two, OK changes the visible game
// state, and BACK restores the root page.
void testAppLifecycle() {
    HostMemory memory;
    FrameCanvas canvas;
    QueuedInput input;
    Clock::init(1000);
    input.init();

    WindowManager window(&canvas, &input);
    AppManager::init(&canvas, &input);
    Application* root = new DummyRootApp();
    AppManager::launch(root);
    check(window.getStackSize() == 1, "root app was not pushed");
    check(window.getPageOwner() == root, "root app does not own its page");

    Application* app = crabitSdkCreateApp();
    check(app != nullptr, "reflex factory returned null");
    if (!app) {
        AppManager::shutdown();
        return;
    }
    check(app->getMode() == APP_MODE_COOPERATIVE,
          "reflex must use APP_MODE_COOPERATIVE");
    check(app->getAppName() != nullptr && std::strcmp(app->getAppName(), "REFLEX") == 0,
          "reflex app name");

    AppManager::launch(app);
    check(window.getStackSize() == 2, "reflex was not pushed above the root");
    check(window.getPageOwner() == app, "reflex does not own the top page");

    // Let the focus spring settle so the pixel comparisons below reflect the
    // game text, not a moving focus highlight.
    Clock::set(1100);
    for (int frame = 0; frame < 5; ++frame) {
        AppManager::tick();
        window.drawFrame();
    }
    check(canvas.displayCount() > 0, "reflex never produced a frame");
    check(canvas.anyLit(), "reflex rendered a blank frame");
    const auto ready_frame = canvas.pixels();

    // READY -> WAIT: the first OK visibly changes the game state.
    input.push(EVT_OK);
    window.update();
    AppManager::tick();
    window.drawFrame();
    const auto waiting_frame = canvas.pixels();
    check(waiting_frame != ready_frame, "OK did not change the visible READY state");

    // The first deterministic delay is 600 ms, so the target is due at 1700.
    Clock::set(1700);
    AppManager::tick();
    window.drawFrame();
    const auto target_frame = canvas.pixels();
    check(target_frame != waiting_frame, "target did not become visible");

    // TARGET -> RESULT: scoring changes the visible state again.
    input.push(EVT_OK);
    window.update();
    AppManager::tick();
    window.drawFrame();
    check(canvas.pixels() != target_frame, "scoring did not change the visible state");

    // BACK is owned by AppManager: it destroys the app and restores the root.
    input.push(EVT_BACK);
    window.update();
    window.drawFrame();
    check(window.getStackSize() == 1, "BACK did not restore the root page");
    check(window.getPageOwner() == root, "BACK restored the wrong page owner");
    check(canvas.anyLit(), "restored root page did not render");

    // The factory contract allows menu re-entry, so create a fresh instance.
    Application* reopened = crabitSdkCreateApp();
    check(reopened != nullptr, "reflex factory failed on re-entry");
    if (reopened) {
        AppManager::launch(reopened);
        check(window.getStackSize() == 2, "reopened reflex was not pushed");
    }

    AppManager::shutdown();
    check(window.getStackSize() == 0, "shutdown did not clear the page stack");
}

} // namespace

int main() {
    testDeterministicStateMachine();
    testWrappingClock();
    testFormatting();
    testAppLifecycle();
    if (g_failures != 0) {
        std::fprintf(stderr, "%d reflex check(s) failed\n", g_failures);
        return 1;
    }
    std::printf("crabit_sdk_reflex ok\n");
    return 0;
}

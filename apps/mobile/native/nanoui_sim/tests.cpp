#include "simulator.h"

#include <array>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>

namespace {
void require(bool condition, const char* message) {
    if (!condition) {
        std::fprintf(stderr, "FAIL: %s\n", message);
        std::exit(1);
    }
}

std::array<uint8_t, 1024> snapshot() {
    const uint8_t* frame = crabit_sim_frame();
    require(frame != nullptr, "active simulator exposes a frame");
    std::array<uint8_t, 1024> copy{};
    std::memcpy(copy.data(), frame, copy.size());
    return copy;
}

bool anyPixels(const std::array<uint8_t, 1024>& frame) {
    for (uint8_t pixelByte : frame) if (pixelByte) return true;
    return false;
}

void advance(uint32_t from, uint32_t to) {
    for (uint32_t now = from + 17; now <= to; now += 17) crabit_sim_step(now);
    crabit_sim_step(to);
}
}

int main() {
    require(crabit_sim_frame() == nullptr, "frame is null before start");
    require(crabit_sim_start() == 0, "first start succeeds");
    require(crabit_sim_start() == 0, "start is idempotent for the active host");
    const auto initial = snapshot();
    require(anyPixels(initial), "actual launcher renders a nonblank frame");
    const uint32_t firstGeneration = crabit_sim_generation();
    require(firstGeneration > 0, "initial rendering advances frame generation");

    crabit_sim_button(1, 1, 10);
    crabit_sim_step(10);
    const auto navigated = snapshot();
    require(navigated != initial, "down input changes the actual NanoUI launcher frame");

    advance(10, 3000);
    const uint32_t beforeCancel = crabit_sim_generation();
    crabit_sim_button(2, 1, 3010);
    crabit_sim_button(2, -1, 3011);
    crabit_sim_step(3011);
    require(crabit_sim_generation() == beforeCancel,
            "canceled OK emits no short action and leaves rendering unchanged");

    crabit_sim_button(2, 1, 3100);
    crabit_sim_button(2, 0, 3110);
    crabit_sim_step(3110);
    advance(3110, 5000);
    const auto openedPage = snapshot();
    require(openedPage != navigated, "short OK release activates the focused launcher entry");

    crabit_sim_button(2, 1, 5100);
    advance(5100, 5700);
    const uint32_t afterLongBack = crabit_sim_generation();
    require(afterLongBack > beforeCancel, "long OK produces the back navigation render");
    advance(5700, 7000);
    const uint32_t afterHeldPastThreshold = crabit_sim_generation();
    advance(7000, 8000);
    require(crabit_sim_generation() == afterHeldPastThreshold,
            "a continuous long hold emits BACK only once");
    crabit_sim_button(2, 0, 8001);
    crabit_sim_step(8001);
    const uint32_t afterLongRelease = crabit_sim_generation();
    advance(8001, 9000);
    require(crabit_sim_generation() == afterLongRelease,
            "long release does not emit an extra short OK");

    crabit_sim_stop();
    crabit_sim_stop();
    require(crabit_sim_frame() == nullptr, "stopped simulator releases its borrowed frame");
    require(crabit_sim_generation() == 0, "generation reports inactive after stop");
    require(crabit_sim_start() == 0, "simulator reopens after shutdown");
    require(anyPixels(snapshot()), "reopened simulator renders again");
    advance(0, 2000);
    const auto reopenedRoot = snapshot();
    crabit_sim_button(2, 1, 2010);
    crabit_sim_button(2, 0, 2020);
    advance(2020, 4000);
    require(snapshot() != reopenedRoot, "short OK opens a child before release-boundary check");
    crabit_sim_button(2, 1, 5000);
    // No tick observes the threshold. Release must still classify a long hold.
    crabit_sim_button(2, 0, 5552);
    advance(5552, 8000);
    const auto returnedRoot = snapshot();
    // The focus spring may settle at an adjacent integer pixel after a child.
    // Compare the root title/divider region rather than that animated outline.
    constexpr size_t titleOffset = 36u * 16u;
    require(std::memcmp(returnedRoot.data() + titleOffset,
                        reopenedRoot.data() + titleOffset,
                        returnedRoot.size() - titleOffset) == 0,
            "552 ms release without an intervening tick returns to root title");
    crabit_sim_stop();
    std::puts("PASS: NanoUI simulator host, frame, navigation, cancel, long-back, close/reopen");
    return 0;
}

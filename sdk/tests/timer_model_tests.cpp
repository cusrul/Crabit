#include "../examples/timer/timer_model.h"

#include <cstdint>
#include <cstdio>
#include <cstring>

namespace {

using crabit::sdk::example::TimerModel;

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

void testStateMachine() {
    TimerModel timer;
    timer.reset(1000);
    check(timer.state() == TimerModel::IDLE, "reset must return to idle");
    check(timer.elapsedMs() == 0, "reset must clear elapsed time");

    timer.start(1000);
    timer.update(3500);
    check(timer.running(), "start must set running");
    check(timer.elapsedMs() == 2500, "running elapsed time is wrong");

    timer.pause(4000);
    check(timer.state() == TimerModel::PAUSED, "pause must set paused");
    check(timer.elapsedMs() == 3000, "paused elapsed time is wrong");

    timer.update(10000);
    check(timer.elapsedMs() == 3000, "paused time must not advance");

    timer.toggle(11000);
    timer.update(11500);
    check(timer.running(), "toggle from paused must start");
    check(timer.elapsedMs() == 3500, "resumed elapsed time is wrong");

    timer.toggle(12000);
    check(timer.state() == TimerModel::PAUSED, "toggle from running must pause");
    check(timer.elapsedMs() == 4000, "toggle pause must accumulate time");

    timer.reset(13000);
    check(timer.state() == TimerModel::IDLE, "second reset must return to idle");
    check(timer.elapsedMs() == 0, "second reset must clear elapsed time");
}

void testWrappingClock() {
    TimerModel timer;
    const uint32_t start = 0xFFFFFF00u;
    timer.reset(start);
    timer.start(start);
    timer.update(0x00000100u);
    check(timer.elapsedMs() == 0x00000200u, "wrapping interval must use unsigned subtraction");

    timer.pause(0x00000200u);
    check(timer.elapsedMs() == 0x00000300u, "paused wrapping total is wrong");
}

void testFormatting() {
    char text[16];
    TimerModel::formatElapsed(0, text, sizeof(text));
    checkText(text, "00:00.0", "zero formatting");

    TimerModel::formatElapsed(61500, text, sizeof(text));
    checkText(text, "01:01.5", "minute formatting");

    TimerModel::formatElapsed(599900, text, sizeof(text));
    checkText(text, "09:59.9", "tenths formatting");

    TimerModel::formatElapsed(6000000, text, sizeof(text));
    checkText(text, "00:00.0", "100 minute wrap");

    char one[1] = {'x'};
    TimerModel::formatElapsed(123456, one, sizeof(one));
    check(one[0] == '\0', "one-byte formatting must only write a terminator");
}

} // namespace

int main() {
    testStateMachine();
    testWrappingClock();
    testFormatting();
    if (g_failures != 0) {
        std::fprintf(stderr, "%d timer model check(s) failed\n", g_failures);
        return 1;
    }
    std::printf("crabit_sdk_timer_model ok\n");
    return 0;
}

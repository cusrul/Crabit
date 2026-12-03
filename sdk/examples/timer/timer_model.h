#ifndef CRABIT_SDK_EXAMPLE_TIMER_MODEL_H
#define CRABIT_SDK_EXAMPLE_TIMER_MODEL_H

#include <stddef.h>
#include <stdint.h>
#include <stdio.h>

namespace crabit {
namespace sdk {
namespace example {

// Small, target-independent timer state machine.
//
// The model owns no UI and no platform state, so the same code runs on the
// watch and in the host tests.  Time comes from the caller (crabit::sdk::nowMs)
// and is treated as a wrapping monotonic millisecond counter.
class TimerModel {
   public:
    enum State {
        IDLE = 0,
        RUNNING = 1,
        PAUSED = 2
    };

    TimerModel() { reset(0); }

    void reset(uint32_t now) {
        accumulated_ms_ = 0;
        started_at_ms_ = now;
        now_ms_ = now;
        state_ = IDLE;
    }

    void start(uint32_t now) {
        if (state_ == RUNNING)
            return;
        started_at_ms_ = now;
        now_ms_ = now;
        state_ = RUNNING;
    }

    void pause(uint32_t now) {
        if (state_ != RUNNING)
            return;
        accumulated_ms_ += now - started_at_ms_;
        started_at_ms_ = now;
        now_ms_ = now;
        state_ = PAUSED;
    }

    void toggle(uint32_t now) {
        if (state_ == RUNNING)
            pause(now);
        else
            start(now);
    }

    void update(uint32_t now) { now_ms_ = now; }

    uint32_t elapsedMs() const {
        if (state_ == RUNNING)
            return accumulated_ms_ + (now_ms_ - started_at_ms_);
        return accumulated_ms_;
    }

    State state() const { return state_; }
    bool running() const { return state_ == RUNNING; }

    // Fixed-width display, e.g. 01:02.3.  Minutes wrap at 100 because the
    // 128x64 preview and the watch both use a compact status line.
    static void formatElapsed(uint32_t elapsed_ms, char* out, size_t out_size) {
        if (!out || out_size == 0)
            return;
        const uint32_t tenths = elapsed_ms / 100u;
        const uint32_t minutes = (tenths / 600u) % 100u;
        const uint32_t seconds = (tenths / 10u) % 60u;
        const uint32_t tenth = tenths % 10u;
        snprintf(out, out_size, "%02u:%02u.%u", static_cast<unsigned>(minutes),
                 static_cast<unsigned>(seconds), static_cast<unsigned>(tenth));
    }

   private:
    uint32_t accumulated_ms_ = 0;
    uint32_t started_at_ms_ = 0;
    uint32_t now_ms_ = 0;
    State state_ = IDLE;
};

} // namespace example
} // namespace sdk
} // namespace crabit

#endif // CRABIT_SDK_EXAMPLE_TIMER_MODEL_H

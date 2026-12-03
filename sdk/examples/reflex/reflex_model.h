#ifndef CRABIT_SDK_EXAMPLE_REFLEX_MODEL_H
#define CRABIT_SDK_EXAMPLE_REFLEX_MODEL_H

#include <stddef.h>
#include <stdint.h>
#include <stdio.h>

namespace crabit {
namespace sdk {
namespace example {

// Target-independent reaction-game state machine.
//
// The model owns no UI and no platform state, so the same code runs on the
// watch and in the host preview/tests.  It uses a fixed delay sequence instead
// of a random source: the headless clock and input replay stay reproducible.
//
// Time comes from the caller (crabit::sdk::nowMs) and is a wrapping monotonic
// millisecond counter.  A round target becomes visible on the first update()
// whose clock has reached the scheduled instant; the reaction time is measured
// from that displayed tick, not from the earlier schedule.
class ReflexModel {
   public:
    enum State {
        READY = 0,   // waiting for the player to start
        WAITING = 1, // armed; the target is not visible yet
        TARGET = 2,  // target is visible; the next press scores
        RESULT = 3,  // a reaction has been recorded
        EARLY = 4    // the player pressed before the target appeared
    };

    static constexpr uint8_t kMaxRounds = 99;

    ReflexModel() { reset(0); }

    void reset(uint32_t now) {
        state_ = READY;
        round_ = 0;
        target_at_ms_ = now;
        target_shown_at_ms_ = now;
        last_reaction_ms_ = 0;
        best_reaction_ms_ = 0;
        has_last_result_ = false;
        has_best_result_ = false;
    }

    // Advance the clock.  WAITING -> TARGET when the scheduled delay expires.
    void update(uint32_t now) {
        if (state_ == WAITING && (now - target_at_ms_) < 0x80000000u) {
            state_ = TARGET;
            target_shown_at_ms_ = now;
        }
    }

    // One user action (the NanoUI OK button).  Every state has a deterministic
    // successor: READY/RESULT/EARLY start a round, WAITING is too early, and
    // TARGET records the reaction.
    void press(uint32_t now) {
        switch (state_) {
        case READY:
        case RESULT:
        case EARLY:
            startRound(now);
            break;
        case WAITING:
            state_ = EARLY;
            break;
        case TARGET:
            last_reaction_ms_ = now - target_shown_at_ms_;
            if (!has_best_result_ || last_reaction_ms_ < best_reaction_ms_)
                best_reaction_ms_ = last_reaction_ms_;
            has_last_result_ = true;
            has_best_result_ = true;
            state_ = RESULT;
            break;
        }
    }

    State state() const { return state_; }
    uint8_t round() const { return round_; }
    uint32_t lastReactionMs() const { return last_reaction_ms_; }
    uint32_t bestReactionMs() const { return best_reaction_ms_; }
    bool hasLastResult() const { return has_last_result_; }
    bool hasBestResult() const { return has_best_result_; }
    uint32_t targetAtMs() const { return target_at_ms_; }

    // Fixed-width display, e.g. 234MS.  Values are capped so the compact
    // status line cannot overflow a 128x64 layout.
    static void formatReaction(uint32_t reaction_ms, char* out, size_t out_size) {
        if (!out || out_size == 0)
            return;
        if (reaction_ms > 9999u)
            reaction_ms = 9999u;
        snprintf(out, out_size, "%uMS", static_cast<unsigned>(reaction_ms));
    }

   private:
    void startRound(uint32_t now) {
        // A function-local array avoids an out-of-class definition in C++11.
        static constexpr uint32_t delays_ms[] = {600, 900, 450, 1200, 750, 1050};
        constexpr size_t delay_count = sizeof(delays_ms) / sizeof(delays_ms[0]);
        if (round_ >= kMaxRounds)
            round_ = 0;
        ++round_;
        const size_t index = static_cast<size_t>(round_ - 1u) % delay_count;
        target_at_ms_ = now + delays_ms[index];
        target_shown_at_ms_ = now;
        state_ = WAITING;
    }

    uint32_t target_at_ms_ = 0;
    uint32_t target_shown_at_ms_ = 0;
    uint32_t last_reaction_ms_ = 0;
    uint32_t best_reaction_ms_ = 0;
    uint8_t round_ = 0;
    bool has_last_result_ = false;
    bool has_best_result_ = false;
    State state_ = READY;
};

} // namespace example
} // namespace sdk
} // namespace crabit

#endif // CRABIT_SDK_EXAMPLE_REFLEX_MODEL_H

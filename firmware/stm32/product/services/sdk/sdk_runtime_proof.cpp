// Development-only SDK App runtime proof. See sdk_runtime_proof.h.
//
// Only the UI task touches this state: CrabitUsb_DiagTick() parses the request
// on that task and the normal UI iteration drives tick().  Nothing here starts
// from an interrupt, allocates unbounded memory, or blocks on the USB host.

#include "sdk_runtime_proof.h"

#include "crabit_sdk_app_launch.h"
#include "crabit_sdk_verify_observer.h"

#include <stdarg.h>
#include <stdio.h>

#ifndef CRABIT_SDK_APP_ID
#error "CRABIT_SDK_APP_ID must be defined for the SDK runtime proof"
#endif

#ifndef CRABIT_SDK_VERIFY_BUILD_ID
#define CRABIT_SDK_VERIFY_BUILD_ID ""
#endif

namespace Crabit {
namespace SdkRuntimeProof {
namespace {

// A page must hold still for this long before its digest is used as a baseline.
constexpr uint32_t kRootSettleMs = 40;
// Give the newly pushed page time to lay out and paint before injecting OK.
constexpr uint32_t kAppSettleMs = 150;
// Wait for the focus animation to finish before measuring the App's own updates.
constexpr uint32_t kObserveStartMs = 700;
constexpr uint32_t kSampleGapMs = 200;
constexpr uint8_t kSamples = 4;
constexpr uint8_t kRequiredChanges = 3;
// One BACK, then the checked AppManager exit, then give up and report it.
constexpr uint32_t kExitWaitMs = 600;
// An armed request never executes late after a stall in the UI iteration.
constexpr uint32_t kRequestTtlMs = 1000;
constexpr uint32_t kSessionLimitMs = 6000;
// An instrumented Dashboard App reports once per poll; a missing observation is
// a failed proof, never a fabricated sample.
constexpr uint32_t kDashboardObservationMs = 800;
constexpr uint8_t kDashboardStages = 3;
// Keep every converted value inside int32 without relying on float->int
// behaviour for out-of-range inputs.
constexpr float kMaxReportedMagnitude = 2000000000.0f;
// Never hold a report line that CDC will not accept.
constexpr uint32_t kLineLimitMs = 500;
constexpr size_t kLineSize = 256;
constexpr size_t kLaunchNameSize = 17;

enum class Phase : uint8_t {
    Idle = 0,
    SettleRoot,
    Launch,
    SettleApp,
    Observe,
    DashboardObserve,
    Exit,
    Root,
    Done
};

// One sample set, copied from the exact objects the App's display model used.
struct Observation {
    crabit::sdk::sensors::AccelerationSample acceleration;
    crabit::sdk::sensors::PressureSample pressure;
    crabit::sdk::sensors::TemperatureSample temperature;
};

struct Session {
    Phase phase = Phase::Idle;
    uint32_t nonce = 0;
    uint32_t started = 0;
    uint32_t phase_at = 0;
    uint32_t back_at = 0;
    uint32_t forced_at = 0;
    uint32_t root_digest = 0;
    uint32_t last_digest = 0;
    uint32_t since_digest = 0;
    uint32_t sample_at = 0;
    uint32_t first_digest = 0;
    const Application* root_owner = nullptr;
    const Application* app_owner = nullptr;
    Observation observation{};
    uint8_t samples = 0;
    uint8_t changes = 0;
    uint8_t dashboard_stage = 0;
    bool digest_valid = false;
    bool app_open = false;
    bool back_sent = false;
    bool forced = false;
    bool exit_reported = false;
    bool dashboard = false;
    bool instrumented = false;
    bool frame_reported = false;
    bool have_observation = false;
    bool failed = false;
    const char* reason = nullptr;
};

Port port{};
Session session{};
uint32_t pending_nonce = 0;
uint32_t pending_at = 0;

char line[kLineSize];
uint16_t line_length = 0;
uint32_t line_at = 0;
bool line_overflow = false;

bool havePort() {
    return port.enterGate && port.runGate && port.frameDigest && port.send;
}

void appendField(const char* format, ...) {
    if (!line_length || line_overflow)
        return;
    va_list args;
    va_start(args, format);
    const int written = vsnprintf(line + line_length, kLineSize - line_length, format, args);
    va_end(args);
    if (written < 0 || static_cast<size_t>(written) >= kLineSize - line_length) {
        // A truncated report line is not evidence: drop the whole line.
        line_overflow = true;
        return;
    }
    line_length = static_cast<uint16_t>(line_length + written);
}

void appendMemorySample(bool beginSession) {
    if (!port.sampleMemory)
        return;
    const MemorySample s = port.sampleMemory(beginSession);
    appendField(" ui_free=%lu ui_largest=%lu rtos_free=%lu rtos_min=%lu stack_min=%lu",
                static_cast<unsigned long>(s.ui_free), static_cast<unsigned long>(s.ui_largest),
                static_cast<unsigned long>(s.rtos_free), static_cast<unsigned long>(s.rtos_min),
                static_cast<unsigned long>(s.stack_min));
    if (!beginSession)
        appendField(" ui_min=%lu", static_cast<unsigned long>(s.ui_min));
}

bool beginLine(const char* step, const char* result) {
    if (line_length)
        return false; // The previous report has not reached CDC yet.
    const int written = snprintf(line, kLineSize, "CRABIT:SDK:PROOF %08lx step=%s result=%s",
                                 static_cast<unsigned long>(session.nonce), step, result);
    if (written <= 0 || static_cast<size_t>(written) >= kLineSize)
        return false;
    line_length = static_cast<uint16_t>(written);
    line_overflow = false;
    return true;
}

void endLine() {
    if (!line_length)
        return;
    if (line_overflow) {
        line_length = 0;
        line_overflow = false;
        return;
    }
    appendField("\n");
    line_at = hal_get_ticks();
}

void flushLine() {
    if (!line_length)
        return;
    if (!line_overflow && port.send(line, line_length)) {
        line_length = 0;
        return;
    }
    if (uint32_t(hal_get_ticks() - line_at) >= kLineLimitMs) {
        line_length = 0;
        line_overflow = false;
    }
}

// The App's own name is trusted source, but the report stays printable ASCII
// and space-free so the host can parse one line without quoting.
void copyLaunchName(const char* name, char* out) {
    size_t i = 0;
    for (; name && name[i] && i + 1 < kLaunchNameSize; ++i) {
        const unsigned char c = static_cast<unsigned char>(name[i]);
        out[i] = (c > 32 && c < 127) ? static_cast<char>(c) : '_';
    }
    // '~' marks a truncated name instead of silently changing it.
    if (name && name[i] && i > 0)
        out[i - 1] = '~';
    out[i] = '\0';
}

void resetSession() { session = Session{}; }

bool settledFrame(uint32_t digest, uint32_t now) {
    if (!session.digest_valid || digest != session.last_digest) {
        session.digest_valid = true;
        session.last_digest = digest;
        session.since_digest = now;
        return false;
    }
    return uint32_t(now - session.since_digest) >= kRootSettleMs;
}

bool hasValueStatus(crabit::sdk::sensors::Status status) {
    return status == crabit::sdk::sensors::Status::Valid ||
           status == crabit::sdk::sensors::Status::Stale;
}

// Convert one float to a signed integer with an explicit finite range check.
// A non-finite or out-of-range value returns false and is reported as `na`;
// the proof never substitutes a fabricated number.
bool scaledInt(float value, float scale, int32_t* out) {
    const float scaled = value * scale;
    // NaN and infinities fail both comparisons.  The bound keeps the cast to
    // int32 well defined on the target and on the host test build.
    if (!(scaled >= -kMaxReportedMagnitude && scaled <= kMaxReportedMagnitude))
        return false;
    const float rounded = scaled >= 0.0f ? scaled + 0.5f : scaled - 0.5f;
    if (!(rounded >= -kMaxReportedMagnitude && rounded <= kMaxReportedMagnitude))
        return false;
    *out = static_cast<int32_t>(rounded);
    return true;
}

void appendScaled(const char* key, bool present, float value, float scale) {
    int32_t scaled = 0;
    if (present && scaledInt(value, scale, &scaled))
        appendField(" %s=%ld", key, static_cast<long>(scaled));
    else
        appendField(" %s=na", key);
}

void appendSampleInfo(const crabit::sdk::sensors::SampleInfo& info) {
    appendField(" status=%u age=%lu seq=%lu at=%lu", static_cast<unsigned>(info.status),
                static_cast<unsigned long>(info.age_ms),
                static_cast<unsigned long>(info.sequence),
                static_cast<unsigned long>(info.sampled_at_ms));
}

// Emit one of the three Dashboard stages from the single captured sample set.
// Returns false when the line buffer is still busy (retry next iteration) or
// when the nominal line overflowed (caller fails the session).
bool emitDashboardStage(uint8_t stage, bool* overflow) {
    *overflow = false;
    const Observation& sample = session.observation;
    const char* name = stage == 0 ? "accel" : stage == 1 ? "pressure" : "temperature";
    if (!beginLine(name, "ok"))
        return false;

    if (stage == 0) {
        appendSampleInfo(sample.acceleration);
        const bool present = hasValueStatus(sample.acceleration.status);
        appendScaled("x", present, sample.acceleration.x, 1000.0f);
        appendScaled("y", present, sample.acceleration.y, 1000.0f);
        appendScaled("z", present, sample.acceleration.z, 1000.0f);
    } else if (stage == 1) {
        appendSampleInfo(sample.pressure);
        appendScaled("pa", hasValueStatus(sample.pressure.status), sample.pressure.pascals,
                     1.0f);
    } else {
        appendSampleInfo(sample.temperature);
        appendScaled("mc", hasValueStatus(sample.temperature.status), sample.temperature.celsius,
                     1000.0f);
    }

    if (line_overflow) {
        line_length = 0;
        line_overflow = false;
        *overflow = true;
        return false;
    }
    endLine();
    return true;
}

// Record the first failure only; later steps keep reporting their own result.
void noteFailure(const char* reason) {
    if (!session.failed) {
        session.failed = true;
        session.reason = reason;
    }
}

void fail(const char* reason, uint32_t now) {
    noteFailure(reason);
    if (session.phase == Phase::Exit || session.phase == Phase::Root || session.phase == Phase::Done)
        return;
    // Attempt to leave the proof page if it still owns the foreground.
    session.phase = Phase::Exit;
    session.phase_at = now;
    session.back_sent = false;
    session.forced = false;
    session.digest_valid = false;
}

void arm(WindowManager& window, uint32_t now) {
    if (!pending_nonce || line_length)
        return;
    const size_t pages = window.getStackSize();
    const char* reason = nullptr;
    if (uint32_t(now - pending_at) > kRequestTtlMs)
        reason = "expired";
    else if (pages != 1)
        reason = "pages";
    else
        reason = port.enterGate();
    if (!reason && port.prepareScreen)
        reason = port.prepareScreen();

    if (reason) {
        session.nonce = pending_nonce;
        if (!beginLine("arm", "reject"))
            return; // Keep the request: CDC is still finishing a reply.
        appendField(" app=%s build=%s pages=%u reason=%s", appId(), buildId(),
                    static_cast<unsigned>(pages), reason);
        endLine();
        pending_nonce = 0;
        resetSession();
        return;
    }

    // Queue the arm line before the session starts, so the host can never miss
    // the boundary between a previous report and this session.
    resetSession();
    session.nonce = pending_nonce;
    if (!beginLine("arm", "ok"))
        return;
    appendField(" app=%s build=%s pages=%u", appId(), buildId(), static_cast<unsigned>(pages));
    appendMemorySample(true);
    endLine();

    session.started = now;
    session.root_owner = window.getPageOwner();
    session.phase_at = now;
    session.phase = Phase::SettleRoot;
    pending_nonce = 0;
}

} // namespace

void install(const Port& value) { port = value; }

bool available() { return havePort() && buildId()[0] != '\0' && appId()[0] != '\0'; }

const char* appId() { return CRABIT_SDK_APP_ID; }

const char* buildId() { return CRABIT_SDK_VERIFY_BUILD_ID; }

// Called by the instrumented App's UI-thread observer.  Acceptance is bound to
// the exact page owner this proof launched and to the post-entry window; an
// onCreate sample is not accepted as data, but it does identify the App as
// instrumented so the session waits for a real onTick observation and fails
// closed instead of silently falling back to the Timer stages.
void reportObservation(const Application* owner,
                       const crabit::sdk::sensors::AccelerationSample& acceleration,
                       const crabit::sdk::sensors::PressureSample& pressure,
                       const crabit::sdk::sensors::TemperatureSample& temperature) {
    if (!available() || !owner)
        return;
    if (session.phase == Phase::Launch) {
        session.instrumented = true;
        return;
    }
    if (!session.app_open || !session.app_owner || owner != session.app_owner)
        return;
    if (session.phase != Phase::SettleApp && session.phase != Phase::DashboardObserve)
        return;
    // Freeze the first post-frame model update; CDC may take multiple UI
    // iterations to emit the three lines and the App keeps polling meanwhile.
    if (session.phase == Phase::DashboardObserve &&
        (!session.frame_reported || session.have_observation))
        return;
    session.dashboard = true;
    session.observation.acceleration = acceleration;
    session.observation.pressure = pressure;
    session.observation.temperature = temperature;
    session.have_observation = true;
}

uint8_t request(uint32_t nonce) {
    if (!available() || nonce == 0)
        return CRABIT_SDK_VERIFY_UNAVAILABLE;
    if (session.phase != Phase::Idle || pending_nonce != 0)
        return CRABIT_SDK_VERIFY_BUSY;
    pending_nonce = nonce;
    pending_at = hal_get_ticks();
    return CRABIT_SDK_VERIFY_QUEUED;
}

void tick(WindowManager& window) {
    if (!available())
        return;
    flushLine();
    const uint32_t now = hal_get_ticks();

    if (session.phase == Phase::Idle) {
        arm(window, now);
        return;
    }

    if (session.phase != Phase::Root && session.phase != Phase::Done && !session.failed &&
        uint32_t(now - session.started) > kSessionLimitMs) {
        fail("timeout", now);
    }
    if (session.app_open && !session.failed) {
        if (const char* reason = port.runGate())
            fail(reason, now);
    }

    switch (session.phase) {
    case Phase::Idle:
        break;

    case Phase::SettleRoot: {
        const uint32_t digest = port.frameDigest();
        if (!settledFrame(digest, now))
            break;
        session.root_digest = digest;
        session.phase = Phase::Launch;
        break;
    }

    case Phase::Launch: {
        if (line_length)
            break;
        if (window.getStackSize() != 1 || window.getPageOwner() != session.root_owner) {
            fail("pages", now);
            break;
        }
        if (const char* reason = port.enterGate()) {
            fail(reason, now);
            break;
        }
        if (const char* reason = port.runGate()) {
            fail(reason, now);
            break;
        }
        const char* name = crabit::sdk::internal::launchSelectedApp();
        const size_t pages = window.getStackSize();
        if (!name) {
            if (!beginLine("enter", "fail"))
                break;
            appendField(" pages=%u reason=launch", static_cast<unsigned>(pages));
            endLine();
            fail("launch", now);
            break;
        }
        if (pages != 2) {
            if (!beginLine("enter", "fail"))
                break;
            appendField(" pages=%u reason=depth", static_cast<unsigned>(pages));
            endLine();
            fail("depth", now);
            break;
        }
        if (!beginLine("enter", "ok"))
            break;
        char launch[kLaunchNameSize];
        copyLaunchName(name, launch);
        appendField(" pages=2 launch=%s", launch);
        endLine();
        session.app_open = true;
        session.app_owner = window.getPageOwner();
        session.phase = Phase::SettleApp;
        session.phase_at = now;
        session.digest_valid = false;
        break;
    }

    case Phase::SettleApp: {
        if (uint32_t(now - session.phase_at) < kAppSettleMs)
            break;
        if (window.getStackSize() != 2 || window.getPageOwner() != session.app_owner) {
            const char* const step =
                session.dashboard || session.instrumented ? "frame" : "input";
            if (!beginLine(step, "fail"))
                break;
            appendField(" pages=%u reason=gone", static_cast<unsigned>(window.getStackSize()));
            endLine();
            fail("gone", now);
            break;
        }
        if (session.dashboard || session.instrumented) {
            // The App is instrumented (or already reported after entry), so the
            // host gets the Dashboard contract.  Use the settled page digest as
            // the visible-frame evidence and require it to differ from the root.
            const uint32_t digest = port.frameDigest();
            if (!settledFrame(digest, now))
                break;
            if (digest == session.root_digest) {
                if (!beginLine("frame", "fail"))
                    break;
                appendField(" digest=%08lx reason=root", static_cast<unsigned long>(digest));
                endLine();
                fail("root", now);
                break;
            }
            if (!beginLine("frame", "ok"))
                break;
            appendField(" digest=%08lx", static_cast<unsigned long>(digest));
            endLine();
            session.dashboard = true;
            session.frame_reported = true;
            // Require a fresh post-frame observation rather than reusing the
            // sample that selected this branch.
            session.have_observation = false;
            session.dashboard_stage = 0;
            session.phase = Phase::DashboardObserve;
            session.phase_at = now;
            session.digest_valid = false;
            break;
        }
        if (!beginLine("input", "ok"))
            break;
        appendField(" action=ok pages=2");
        endLine();
        // The same event the InputDriver returns for a short OK press; the
        // focused Widget's own handler runs inside WindowManager.
        window.dispatchEvent(UIEvent{EVT_OK, 0});
        session.phase = Phase::Observe;
        session.phase_at = now;
        session.digest_valid = false;
        session.samples = 0;
        session.changes = 0;
        break;
    }

    case Phase::DashboardObserve: {
        if (window.getStackSize() != 2 || window.getPageOwner() != session.app_owner) {
            if (!beginLine("accel", "fail"))
                break;
            appendField(" pages=%u reason=gone", static_cast<unsigned>(window.getStackSize()));
            endLine();
            fail("gone", now);
            break;
        }
        if (!session.have_observation) {
            if (uint32_t(now - session.phase_at) >= kDashboardObservationMs) {
                if (!beginLine("accel", "fail"))
                    break;
                appendField(" reason=noobserve");
                endLine();
                fail("noobserve", now);
            }
            break;
        }
        if (line_length)
            break;
        bool overflow = false;
        if (!emitDashboardStage(session.dashboard_stage, &overflow)) {
            if (overflow)
                fail("line", now);
            break;
        }
        ++session.dashboard_stage;
        if (session.dashboard_stage < kDashboardStages)
            break;
        session.phase = Phase::Exit;
        session.phase_at = now;
        session.back_sent = false;
        session.forced = false;
        break;
    }

    case Phase::Observe: {
        if (window.getStackSize() != 2 || window.getPageOwner() != session.app_owner) {
            if (!beginLine("update", "fail"))
                break;
            appendField(" pages=%u reason=gone", static_cast<unsigned>(window.getStackSize()));
            endLine();
            fail("gone", now);
            break;
        }
        if (uint32_t(now - session.phase_at) < kObserveStartMs)
            break;
        const uint32_t digest = port.frameDigest();
        if (session.samples == 0) {
            session.first_digest = digest;
            session.last_digest = digest;
            session.samples = 1;
            session.sample_at = now;
            break;
        }
        if (uint32_t(now - session.sample_at) < kSampleGapMs)
            break;
        if (session.samples + 1 == kSamples && line_length)
            break;
        if (digest != session.last_digest) {
            session.last_digest = digest;
            ++session.changes;
        }
        ++session.samples;
        session.sample_at = now;
        if (session.samples < kSamples)
            break;
        const bool changed = session.changes >= kRequiredChanges;
        if (!beginLine("update", changed ? "ok" : "fail"))
            break;
        appendField(" samples=%u changes=%u first=%08lx last=%08lx",
                    static_cast<unsigned>(session.samples), static_cast<unsigned>(session.changes),
                    static_cast<unsigned long>(session.first_digest),
                    static_cast<unsigned long>(session.last_digest));
        if (!changed)
            appendField(" reason=static");
        endLine();
        if (changed) {
            session.phase = Phase::Exit;
            session.phase_at = now;
            session.back_sent = false;
            session.forced = false;
        } else {
            // Measured, not assumed: the page did not change, so the session
            // fails even though input and exit were handled normally.
            fail("static", now);
        }
        break;
    }

    case Phase::Exit: {
        // A FRAME app can be on top of AppManager without owning a page.
        // Never send BACK or fall back to exitCurrentApp() in that state,
        // including after the run gate has already aborted the proof.
        if (AppManager::frameAppActive()) {
            noteFailure("frame_app");
            if (!beginLine("exit", "fail"))
                break;
            appendField(" pages=%u reason=frame_app", static_cast<unsigned>(window.getStackSize()));
            endLine();
            session.phase = Phase::Done;
            break;
        }
        if (window.getStackSize() > 1 &&
            (!session.app_owner || window.getPageOwner() != session.app_owner)) {
            noteFailure("owner");
            session.phase = Phase::Root;
            session.phase_at = now;
            session.digest_valid = false;
            break;
        }
        if (!session.back_sent) {
            if (window.getStackSize() > 1) {
                // Existing system BACK path: onSystemBackPressed ->
                // AppManager::exitCurrentApp().
                window.dispatchEvent(UIEvent{EVT_BACK, 0});
                session.back_at = now;
            }
            session.back_sent = true;
        }
        const size_t pages = window.getStackSize();
        if (pages == 1) {
            if (!session.exit_reported) {
                if (!beginLine("exit", "ok"))
                    break;
                session.exit_reported = true;
                appendField(" pages=1");
                endLine();
            }
            session.app_open = false;
            session.phase = Phase::Root;
            session.phase_at = now;
            session.digest_valid = false;
            break;
        }
        if (!session.forced && uint32_t(now - session.back_at) >= kExitWaitMs) {
            // BACK did not remove the page. Use the same checked AppManager
            // exit once so the watch is never left inside the proof App.
            noteFailure("back");
            AppManager::exitCurrentApp();
            session.forced = true;
            session.forced_at = now;
            break;
        }
        if (session.forced && uint32_t(now - session.forced_at) >= kExitWaitMs) {
            if (!session.exit_reported) {
                if (!beginLine("exit", "fail"))
                    break;
                session.exit_reported = true;
                appendField(" pages=%u reason=back", static_cast<unsigned>(pages));
                endLine();
            }
            noteFailure("back");
            session.phase = Phase::Root;
            session.phase_at = now;
            session.digest_valid = false;
        }
        break;
    }

    case Phase::Root: {
        const size_t pages = window.getStackSize();
        if (pages != 1 || window.getPageOwner() != session.root_owner) {
            noteFailure("pages");
            if (!beginLine("root", "fail"))
                break;
            appendField(" pages=%u reason=pages", static_cast<unsigned>(pages));
            endLine();
            session.phase = Phase::Done;
            break;
        }
        const uint32_t digest = port.frameDigest();
        if (settledFrame(digest, now)) {
            if (!beginLine("root", "ok"))
                break;
            appendField(" pages=1 digest=%08lx match=%u", static_cast<unsigned long>(digest),
                        digest == session.root_digest ? 1u : 0u);
            appendMemorySample(false);
            endLine();
            session.phase = Phase::Done;
        } else if (uint32_t(now - session.phase_at) >= kExitWaitMs) {
            noteFailure("settle");
            if (!beginLine("root", "fail"))
                break;
            appendField(" pages=1 reason=settle");
            endLine();
            session.phase = Phase::Done;
        }
        break;
    }

    case Phase::Done: {
        if (!beginLine("done", session.failed ? "fail" : "ok"))
            break;
        appendField(" app=%s build=%s elapsed=%lu", appId(), buildId(),
                    static_cast<unsigned long>(now - session.started));
        if (session.failed)
            appendField(" reason=%s", session.reason ? session.reason : "unknown");
        endLine();
        resetSession();
        break;
    }
    }
}

} // namespace SdkRuntimeProof
} // namespace Crabit

extern "C" uint8_t CrabitSdkVerify_Request(uint32_t nonce) {
    return Crabit::SdkRuntimeProof::request(nonce);
}

// Development-only observer entry used by the instrumented App.  The proof
// function performs the owner/phase checks; this definition only bridges the
// App-visible internal namespace to the firmware service.
namespace crabit {
namespace sdk {
namespace internal {

void reportDashboardSamples(const Application* owner,
                            const sensors::AccelerationSample& acceleration,
                            const sensors::PressureSample& pressure,
                            const sensors::TemperatureSample& temperature) {
    Crabit::SdkRuntimeProof::reportObservation(owner, acceleration, pressure, temperature);
}

} // namespace internal
} // namespace sdk
} // namespace crabit

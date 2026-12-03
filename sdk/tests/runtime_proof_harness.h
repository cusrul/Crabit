#ifndef CRABIT_SDK_RUNTIME_PROOF_TEST_HARNESS_H
#define CRABIT_SDK_RUNTIME_PROOF_TEST_HARNESS_H

// Host harness for the development-only STM32 SDK App runtime proof.
//
// It uses the real NanoUI WindowManager/AppManager, the real selected App
// (except where a test supplies its own launcher) and the real proof state
// machine. Only the platform port is a fixture: the panel digest and the CDC
// writer are observable, and the clock is deterministic.

#include "host.h"
#include "sensor_fixture.h"

#include "sdk_runtime_proof.h"

#include <cstdint>
#include <cstdio>
#include <cstring>
#include <string>
#include <vector>

namespace crabit {
namespace sdk {
namespace proof_test {

using host::Clock;
using host::FrameCanvas;
using host::QueuedInput;

inline int& failures() {
    static int count = 0;
    return count;
}

inline void check(bool condition, const char* message) {
    if (!condition) {
        std::fprintf(stderr, "FAIL: %s\n", message);
        ++failures();
    }
}

// One report line, already stripped of its trailing newline.
struct Line {
    std::string raw;
    std::string step;
    std::string result;

    std::string field(const char* key) const {
        const std::string needle = std::string(" ") + key + "=";
        const size_t at = raw.find(needle);
        if (at == std::string::npos)
            return {};
        const size_t begin = at + needle.size();
        const size_t end = raw.find(' ', begin);
        return raw.substr(begin, end == std::string::npos ? std::string::npos : end - begin);
    }
};

struct Harness {
    host::HostMemory memory;
    FrameCanvas canvas;
    QueuedInput input;
    WindowManager window{&canvas, &input};
    std::vector<Line> lines;
    const char* root_text = "ROOT";
    unsigned memory_reads = 0;

    // Dashboard fixtures advance the deterministic sensor scene with the same
    // clock and cadence as the App poll.  Timer fixtures leave this false.
    bool pump_sensors = false;
    uint32_t hold_accel_until_ms = 0;

    // Gates used by the refusal tests.
    const char* enter_reason = nullptr;
    const char* run_reason = nullptr;
    const char* prepare_reason = nullptr;
    unsigned prepare_calls = 0;
};

inline Harness*& current() {
    static Harness* harness = nullptr;
    return harness;
}

inline uint32_t digestOf(const FrameCanvas& canvas) {
    uint32_t hash = 2166136261u;
    for (const uint8_t byte : canvas.pixels()) {
        hash ^= byte;
        hash *= 16777619u;
    }
    return hash;
}

inline const char* enterGate() { return current()->enter_reason; }
inline const char* runGate() { return current()->run_reason; }
inline const char* prepareScreen() {
    ++current()->prepare_calls;
    return current()->prepare_reason;
}
inline uint32_t frameDigest() { return digestOf(current()->canvas); }
inline Crabit::SdkRuntimeProof::MemorySample sampleMemory(bool beginSession) {
    ++current()->memory_reads;
    return {7000, 6800, 5000, beginSession ? 4800u : 4700u, beginSession ? 900u : 850u,
            beginSession ? 7000u : 6000u};
}
inline bool sendLine(const char* text, uint16_t length) {
    std::string line(text, length);
    while (!line.empty() && (line.back() == '\n' || line.back() == '\r'))
        line.pop_back();
    Line parsed;
    parsed.raw = line;
    const size_t step_at = line.find(" step=");
    if (step_at != std::string::npos) {
        const size_t begin = step_at + 6;
        const size_t end = line.find(' ', begin);
        parsed.step = line.substr(begin, end == std::string::npos ? std::string::npos : end - begin);
    }
    const size_t result_at = line.find(" result=");
    if (result_at != std::string::npos) {
        const size_t begin = result_at + 8;
        const size_t end = line.find(' ', begin);
        parsed.result =
            line.substr(begin, end == std::string::npos ? std::string::npos : end - begin);
    }
    if (parsed.step == "accel" && Clock::ticks() < current()->hold_accel_until_ms)
        return false;
    current()->lines.push_back(parsed);
    return true;
}

inline void installPort(bool measure_memory) {
    Crabit::SdkRuntimeProof::install(
        {enterGate, runGate, frameDigest, sendLine, prepareScreen,
         measure_memory ? sampleMemory : nullptr});
}

// One normal UI iteration at a 16 ms cadence, ordered like the firmware loop.
inline void pump(Harness& harness, uint32_t milliseconds) {
    uint32_t remaining = milliseconds;
    while (remaining > 0) {
        const uint32_t step = remaining > 16 ? 16 : remaining;
        remaining -= step;
        Clock::advance(step);
        if (harness.pump_sensors)
            host::SensorFixture::instance().pump(Clock::ticks());
        AppManager::tick();
        harness.window.update();
        Crabit::SdkRuntimeProof::tick(harness.window);
        harness.window.drawFrame();
    }
}

// Stable by default, but a test can change what is rendered when the retained
// root App rebuilds its page after the proof App exits.
class RootApp : public Application {
   public:
    const char* getAppName() override { return "ROOT"; }
    Widget* buildUI() override {
        return new Container(new Text(current()->root_text, 8), 128, 64, 0, false, 0);
    }
};

inline void begin(Harness& harness, uint32_t start_ms = 1000, bool measure_memory = false) {
    current() = &harness;
    Clock::init(start_ms);
    harness.input.init();
    AppManager::init(&harness.canvas, &harness.input);
    installPort(measure_memory);
    AppManager::launch(new RootApp());
    pump(harness, 100);
}

inline void end(Harness& harness) {
    AppManager::shutdown();
    current() = nullptr;
}

inline const Line* findStep(const Harness& harness, const char* step) {
    for (const Line& line : harness.lines) {
        if (line.step == step)
            return &line;
    }
    return nullptr;
}

inline int countStep(const Harness& harness, const char* step) {
    int count = 0;
    for (const Line& line : harness.lines) {
        if (line.step == step)
            ++count;
    }
    return count;
}

// Exactly the ordered steps of one complete session.
inline void checkSteps(const Harness& harness, const char* const* steps, size_t count) {
    check(harness.lines.size() == count, "unexpected number of report lines");
    for (size_t i = 0; i < count && i < harness.lines.size(); ++i) {
        if (harness.lines[i].step != steps[i]) {
            std::fprintf(stderr, "FAIL: step %zu is '%s', expected '%s'\n", i,
                         harness.lines[i].step.c_str(), steps[i]);
            ++failures();
        }
    }
}

} // namespace proof_test
} // namespace sdk
} // namespace crabit

#endif // CRABIT_SDK_RUNTIME_PROOF_TEST_HARNESS_H

// Host test for the development-only SDK App runtime proof, using the real
// selected App (the bundled Timer) and the real NanoUI lifecycle.
//
// The test proves the firmware protocol the host relies on: one fresh session,
// the launcher entry, the injected OK reaching the real Button handler, a
// measured change of the panel buffer, the system BACK exit, and the restored
// root page. It also proves the refusal paths never launch the App.

#include "runtime_proof_harness.h"

#include <cstdio>
#include <cstdlib>
#include <string>

#ifndef CRABIT_SDK_APP_ID
#error "CRABIT_SDK_APP_ID must be defined for the runtime proof test"
#endif
#ifndef CRABIT_SDK_VERIFY_BUILD_ID
#error "CRABIT_SDK_VERIFY_BUILD_ID must be defined for the runtime proof test"
#endif

namespace {

using namespace crabit::sdk::proof_test;

constexpr uint32_t kNonce = 0x1a2b3c4d;

void testCompleteSession() {
    Harness harness;
    begin(harness);

    const uint32_t root_digest = digestOf(harness.canvas);
    check(CrabitSdkVerify_Request(kNonce) == CRABIT_SDK_VERIFY_QUEUED,
          "first request was not queued");
    // The request is refused as busy while the queued session is not finished.
    check(CrabitSdkVerify_Request(0x0badc0de) == CRABIT_SDK_VERIFY_BUSY,
          "a second concurrent request was accepted");

    pump(harness, 4000);

    const char* const steps[] = {"arm", "enter", "input", "update", "exit", "root", "done"};
    checkSteps(harness, steps, sizeof(steps) / sizeof(steps[0]));
    // The Dashboard branch must not leak into a normal (non-instrumented) App.
    check(findStep(harness, "frame") == nullptr, "Timer session emitted a Dashboard frame stage");
    check(findStep(harness, "accel") == nullptr, "Timer session emitted a Dashboard accel stage");
    check(findStep(harness, "pressure") == nullptr,
          "Timer session emitted a Dashboard pressure stage");
    check(findStep(harness, "temperature") == nullptr,
          "Timer session emitted a Dashboard temperature stage");

    const Line* arm = findStep(harness, "arm");
    check(arm && arm->result == "ok", "arm was not accepted");
    if (arm) {
        check(arm->raw.find(" 1a2b3c4d ") != std::string::npos, "arm lost the session nonce");
        check(arm->field("app") == CRABIT_SDK_APP_ID, "arm reported the wrong App ID");
        check(arm->field("app") == "timer", "the bundled Timer App was not the selected App");
        check(arm->field("build") == CRABIT_SDK_VERIFY_BUILD_ID,
              "arm did not report the per-build identity");
        check(arm->field("pages") == "1", "arm did not start from the root page");
    }

    const Line* enter = findStep(harness, "enter");
    check(enter && enter->result == "ok", "the App was not entered");
    if (enter) {
        check(enter->field("pages") == "2", "enter did not push exactly one page");
        check(enter->field("launch") == "TIMER", "enter did not report the launched App name");
    }

    const Line* input = findStep(harness, "input");
    check(input && input->result == "ok", "input was not delivered");
    if (input) {
        check(input->field("action") == "ok", "input did not report the OK action");
        check(input->field("pages") == "2", "input was not delivered to the App page");
    }

    const Line* update = findStep(harness, "update");
    check(update && update->result == "ok", "the running App did not keep repainting");
    if (update) {
        check(update->field("samples") == "4", "update sampled an unexpected frame count");
        check(update->field("changes") == "3", "update did not see a change in every sample gap");
        check(update->field("first") != update->field("last"),
              "update reported identical first and last frames");
    }

    const Line* exit = findStep(harness, "exit");
    check(exit && exit->result == "ok", "system BACK did not leave the App");
    if (exit)
        check(exit->field("pages") == "1", "exit did not return to the root page");
    check(harness.window.getStackSize() == 1, "the App page is still open after the session");

    const Line* root = findStep(harness, "root");
    check(root && root->result == "ok", "the root page was not observed again");
    if (root) {
        check(root->field("pages") == "1", "root was not the only page");
        check(root->field("match") == "1", "the static root frame did not match");
    }
    check(digestOf(harness.canvas) == root_digest, "the root frame changed across the session");

    const Line* done = findStep(harness, "done");
    check(done && done->result == "ok", "the session did not finish successfully");
    if (done) {
        check(done->field("app") == CRABIT_SDK_APP_ID, "done reported the wrong App ID");
        check(done->field("build") == CRABIT_SDK_VERIFY_BUILD_ID,
              "done did not repeat the per-build identity");
        check(done->field("reason").empty(), "a successful session reported a failure reason");
        check(std::strtoul(done->field("elapsed").c_str(), nullptr, 10) > 0,
              "the session reported no elapsed time");
    }

    end(harness);
}

void testRestoredRootCanRenderNewContent() {
    Harness harness;
    begin(harness, 1000, true);
    const Application* const owner = harness.window.getPageOwner();
    const uint32_t before = digestOf(harness.canvas);
    check(owner != nullptr, "root fixture has no App owner");
    check(CrabitSdkVerify_Request(kNonce) == CRABIT_SDK_VERIFY_QUEUED,
          "request was not queued");
    for (int i = 0; i < 100 && harness.window.getStackSize() == 1; ++i)
        pump(harness, 16);
    check(harness.window.getStackSize() == 2, "proof App did not enter");
    harness.root_text = "ROOT UPDATED";
    pump(harness, 4000);

    const Line* root = findStep(harness, "root");
    const Line* arm = findStep(harness, "arm");
    const Line* done = findStep(harness, "done");
    check(root && root->result == "ok" && root->field("match") == "0",
          "new content on the original root was not distinguished from a matching frame");
    check(done && done->result == "ok", "new content caused a false lifecycle failure");
    check(harness.window.getStackSize() == 1 && harness.window.getPageOwner() == owner,
          "original root owner was not restored");
    check(digestOf(harness.canvas) != before, "root framebuffer did not change");
    check(harness.memory_reads == 2 && arm && root &&
              arm->field("ui_free") == "7000" && root->field("ui_free") == "7000" &&
              root->field("ui_largest") == "6800" && root->field("rtos_free") == "5000" &&
              arm->field("rtos_min") == "4800" && root->field("rtos_min") == "4700" &&
              arm->field("stack_min") == "900" && root->field("stack_min") == "850" &&
              arm->field("ui_min").empty() && root->field("ui_min") == "6000",
          "paired memory snapshots were not recorded on arm and root restoration");
    end(harness);
}

void testRefusesAnOpenPage() {
    Harness harness;
    begin(harness);
    // Any extra page must stop the proof before it touches the App. It is not
    // dismissed here: the proof may only replace the root page.
    harness.window.push(new Text("EXTRA", 8));
    check(harness.window.getStackSize() == 2, "the extra page was not pushed");

    check(CrabitSdkVerify_Request(kNonce) == CRABIT_SDK_VERIFY_QUEUED,
          "request over an open page was not queued");
    pump(harness, 500);

    check(harness.lines.size() == 1, "a refused request produced more than the arm line");
    const Line* arm = findStep(harness, "arm");
    check(arm && arm->result == "reject", "an open page was not refused");
    if (arm) {
        check(arm->field("reason") == "pages", "the refusal did not name the open page");
        check(arm->field("pages") == "2", "the refusal did not report the page depth");
        check(arm->field("app") == CRABIT_SDK_APP_ID, "the refusal lost the App ID");
        check(arm->field("build") == CRABIT_SDK_VERIFY_BUILD_ID,
              "the refusal lost the build identity");
    }
    check(findStep(harness, "enter") == nullptr, "the App was entered over an open page");
    check(harness.window.getStackSize() == 2, "a refused request changed the page stack");

    end(harness);
}

void testRequestExpiresWithoutTheUiLoop() {
    Harness harness;
    begin(harness);
    check(CrabitSdkVerify_Request(kNonce) == CRABIT_SDK_VERIFY_QUEUED, "request was not queued");
    // No UI iteration for longer than the request lifetime: the proof must not
    // execute a stale request later when the loop resumes.
    Clock::advance(1500);
    pump(harness, 200);

    const Line* arm = findStep(harness, "arm");
    check(arm && arm->result == "reject", "a stale request was not refused");
    if (arm)
        check(arm->field("reason") == "expired", "a stale request was not reported as expired");
    check(findStep(harness, "enter") == nullptr, "a stale request entered the App");
    check(harness.window.getStackSize() == 1, "a stale request changed the page stack");

    end(harness);
}

void testSecondSessionStartsAfterThePendingDone() {
    Harness harness;
    begin(harness);
    check(CrabitSdkVerify_Request(kNonce) == CRABIT_SDK_VERIFY_QUEUED, "first request was not queued");
    pump(harness, 4000);
    // The `done` line is still waiting for CDC when the next request arrives.
    // A new session must not start before that line and its own arm line.
    check(findStep(harness, "done") != nullptr, "the first session did not finish");
    check(CrabitSdkVerify_Request(0x55aa55aa) == CRABIT_SDK_VERIFY_QUEUED,
          "a request after a finished session was not queued");
    pump(harness, 4000);

    check(harness.lines.size() == 14, "the second session did not report exactly once");
    if (harness.lines.size() == 14) {
        check(harness.lines[6].step == "done" && harness.lines[6].result == "ok",
              "the first session did not end before the second arm line");
        check(harness.lines[7].step == "arm" && harness.lines[7].result == "ok",
              "the second session did not start with an accepted arm line");
        check(harness.lines[7].raw.find(" 55aa55aa ") != std::string::npos,
              "the second session lost its own nonce");
        check(harness.lines[13].step == "done" && harness.lines[13].result == "ok",
              "the second session did not finish successfully");
    }
    check(harness.window.getStackSize() == 1, "the second session left a page open");

    end(harness);
}

void testRequestValidation() {
    Harness harness;
    begin(harness);
    check(Crabit::SdkRuntimeProof::available(), "the proof is not available in this build");
    check(std::string(Crabit::SdkRuntimeProof::appId()) == CRABIT_SDK_APP_ID,
          "appId() does not match the build definition");
    check(std::string(Crabit::SdkRuntimeProof::buildId()) == CRABIT_SDK_VERIFY_BUILD_ID,
          "buildId() does not match the build definition");
    check(CrabitSdkVerify_Request(0) == CRABIT_SDK_VERIFY_UNAVAILABLE,
          "a zero nonce was accepted");
    end(harness);
}

} // namespace

int main() {
    testCompleteSession();
    testRestoredRootCanRenderNewContent();
    testRefusesAnOpenPage();
    testRequestExpiresWithoutTheUiLoop();
    testSecondSessionStartsAfterThePendingDone();
    testRequestValidation();
    if (failures() != 0) {
        std::fprintf(stderr, "%d SDK runtime proof check(s) failed\n", failures());
        return 1;
    }
    std::printf("crabit_sdk_runtime_proof ok\n");
    return 0;
}

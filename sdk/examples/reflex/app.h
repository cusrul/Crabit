#ifndef CRABIT_SDK_EXAMPLE_REFLEX_APP_H
#define CRABIT_SDK_EXAMPLE_REFLEX_APP_H

// Portable Crabit SDK v0.1 reaction mini-game.
//
// Files in this folder:
//   app.json       manifest consumed by tools/crabit_sdk.py and CMake
//   app.h          App implementation plus the required shared factory
//   reflex_model.h UI-independent deterministic game state machine
//
// The app is an ordinary cooperative NanoUI page above the launcher/root page.
// OK changes both the game model and the visible status; BACK is handled by the
// existing AppManager hook, which destroys the App and restores the root page.
//
// Text is ASCII-only because the product font pool is generated from existing
// firmware strings; ASCII uses NanoUI's built-in 5x7 font on both targets.

#include "crabit/sdk.h"

#include "reflex_model.h"

#include <stdio.h>
#include <string.h>

class CrabitSdkReflexApp : public Application {
   public:
    CrabitSdkReflexApp() { refreshText(); }

    const char* getAppName() override { return "REFLEX"; }

    AppMode getMode() override { return APP_MODE_COOPERATIVE; }

    void onCreate() override {
        activeApp() = this;
        model_.reset(crabit::sdk::nowMs());
        refreshText();
    }

    void onDestroy() override {
        if (activeApp() == this)
            activeApp() = nullptr;
    }

    Widget* buildUI() override {
        return new Container(
            new Column({
                new Row({
                    new Text("REFLEX", 8),
                    new Spacer(),
                    new Text(round_text_, 8),
                }),
                new SizedBox(0, 2),
                new Container(new Text(state_text_, 16), 124, 22, 0, true, 2),
                new SizedBox(0, 2),
                new Row({
                    new Text(last_text_, 8),
                    new Spacer(),
                    new Text(best_text_, 8),
                }),
                new SizedBox(0, 2),
                new Button(
                    new Container(new Text(action_text_, 8), 124, 14, 0, true, 2),
                    &CrabitSdkReflexApp::pressActive),
            }),
            128, 64, 2, false, 0);
    }

    void onTick() override {
        model_.update(crabit::sdk::nowMs());
        if (refreshText())
            crabit::sdk::requestRedraw();
    }

   private:
    static CrabitSdkReflexApp*& activeApp() {
        static CrabitSdkReflexApp* app = nullptr;
        return app;
    }

    static void pressActive() {
        if (!activeApp())
            return;
        activeApp()->model_.press(crabit::sdk::nowMs());
        if (activeApp()->refreshText())
            crabit::sdk::requestRedraw();
    }

    static bool assign(char* out, size_t out_size, const char* text) {
        if (!out || out_size == 0 || !text)
            return false;
        if (strncmp(out, text, out_size) == 0)
            return false;
        snprintf(out, out_size, "%s", text);
        return true;
    }

    bool refreshText() {
        bool changed = false;

        char next_round[8];
        snprintf(next_round, sizeof(next_round), "R%u",
                 static_cast<unsigned>(model_.round()));
        changed |= assign(round_text_, sizeof(round_text_), next_round);

        const char* next_state = "READY";
        const char* next_action = "START";
        char reaction[12];
        switch (model_.state()) {
        case crabit::sdk::example::ReflexModel::WAITING:
            next_state = "WAIT";
            next_action = "WAIT";
            break;
        case crabit::sdk::example::ReflexModel::TARGET:
            next_state = "NOW!";
            next_action = "HIT!";
            break;
        case crabit::sdk::example::ReflexModel::RESULT:
            crabit::sdk::example::ReflexModel::formatReaction(
                model_.lastReactionMs(), reaction, sizeof(reaction));
            next_state = reaction;
            next_action = "AGAIN";
            break;
        case crabit::sdk::example::ReflexModel::EARLY:
            next_state = "EARLY";
            next_action = "RETRY";
            break;
        case crabit::sdk::example::ReflexModel::READY:
        default:
            break;
        }
        changed |= assign(state_text_, sizeof(state_text_), next_state);
        changed |= assign(action_text_, sizeof(action_text_), next_action);

        if (model_.hasLastResult()) {
            char next_last[16];
            snprintf(next_last, sizeof(next_last), "LAST %u",
                     static_cast<unsigned>(model_.lastReactionMs()));
            changed |= assign(last_text_, sizeof(last_text_), next_last);
        } else {
            changed |= assign(last_text_, sizeof(last_text_), "LAST --");
        }

        if (model_.hasBestResult()) {
            char next_best[16];
            snprintf(next_best, sizeof(next_best), "BEST %u",
                     static_cast<unsigned>(model_.bestReactionMs()));
            changed |= assign(best_text_, sizeof(best_text_), next_best);
        } else {
            changed |= assign(best_text_, sizeof(best_text_), "BEST --");
        }

        return changed;
    }

    crabit::sdk::example::ReflexModel model_;
    char round_text_[8] = "R0";
    char state_text_[16] = "READY";
    char action_text_[16] = "START";
    char last_text_[16] = "LAST --";
    char best_text_[16] = "BEST --";
};

// Required SDK v0.1 factory.  Both firmware and preview include app.h and call
// this shared inline function; ownership transfers to AppManager.
inline Application* crabitSdkCreateApp() { return new CrabitSdkReflexApp(); }

#endif // CRABIT_SDK_EXAMPLE_REFLEX_APP_H

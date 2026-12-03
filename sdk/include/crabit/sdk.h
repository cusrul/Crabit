#ifndef CRABIT_SDK_H
#define CRABIT_SDK_H

// Crabit App SDK v0.1.
//
// An SDK app is a trusted, statically linked NanoUI Application.  The only
// public dependency is NanoUI; the app folder is compiled into the firmware
// (there is no plugin loader, sandbox or dynamic code loading).
//
// The factory contract is declared by the app header:
//
//     inline Application* crabitSdkCreateApp();
//
// Keep the app in APP_MODE_COOPERATIVE (the NanoUI default).  The firmware
// launcher and the Windows preview use the same checked entry and AppManager
// lifecycle. Device input and resource limits still need on-watch validation.

#include <NanoUI/NanoUI.h>

#define CRABIT_SDK_VERSION_MAJOR 0
#define CRABIT_SDK_VERSION_MINOR 1
#define CRABIT_SDK_VERSION_PATCH 0
#define CRABIT_SDK_VERSION_STRING "0.1.0"

namespace crabit {
namespace sdk {

constexpr int kDisplayWidth = 128;
constexpr int kDisplayHeight = 64;

// Monotonic milliseconds from the active NanoUI port.  On the watch this is
// the existing HAL tick; in the preview it is the deterministic test clock.
// Values may wrap; use unsigned subtraction for intervals.
inline uint32_t nowMs() { return hal_get_ticks(); }

// Request a repaint without rebuilding the widget tree.  This is the normal
// way for a cooperative app to show a value that changed in onTick().
inline void requestRedraw() {
    if (WindowManager::instance)
        WindowManager::instance->markDirty();
}

// Request a repaint and a fresh layout.  Use this after changing widget-owned
// state that affects measured sizes (the app stays responsible for rebuilding
// the widget tree itself if the structure changes).
inline void requestLayout() {
    if (WindowManager::instance)
        WindowManager::instance->markNeedsLayout();
}

} // namespace sdk
} // namespace crabit

#endif // CRABIT_SDK_H

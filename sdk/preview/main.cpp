#include "host.h"
#include "sensor_fixture.h"

#include "crabit_sdk_app_launch.h"

#include <algorithm>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <string>
#include <vector>

#if defined(_WIN32)
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#include <fcntl.h>
#include <io.h>
#endif

#ifndef CRABIT_SDK_APP_ID
#define CRABIT_SDK_APP_ID "unknown"
#endif

namespace {

using crabit::sdk::host::Clock;
using crabit::sdk::host::FrameCanvas;
using crabit::sdk::host::HostMemory;
using crabit::sdk::host::QueuedInput;
using crabit::sdk::host::kHeight;
using crabit::sdk::host::kWidth;

struct Action {
    uint32_t at_ms = 0;
    EventType type = EVT_NONE;
};

struct Options {
    bool headless = false;
    const char* bmp_path = nullptr;
    const char* expected_app_id = nullptr;
    uint32_t frames = 12;
    uint32_t step_ms = 100;
    uint32_t clock_ms = 0;
    std::vector<Action> actions;
};

void usage() {
    std::printf(
        "usage: crabit_sdk_preview [--headless <bmp-path>] [options]\n"
        "       crabit_sdk_preview --stream\n"
        "\n"
        "With no mode selected, opens the Win32 NanoUI preview window.\n"
        "Stream mode reads TICK or a NanoUI event per line and writes packed frames.\n"
        "  --expect-app-id <id> refuse to run a differently configured app\n"
        "Headless options:\n"
        "  --frames <n>          frames to render (default 12)\n"
        "  --step-ms <n>         clock advance per frame (default 100)\n"
        "  --clock-ms <n>        initial deterministic clock (default 0)\n"
        "  --action <EVENT[@MS]> queue an input event; repeatable, comma lists allowed\n"
        "                        events: UP DOWN LEFT RIGHT OK BACK OK_LONG\n");
}

bool parseU32(const char* text, uint32_t* value) {
    if (!text || !*text || !value)
        return false;
    uint32_t parsed = 0;
    for (const char* p = text; *p; ++p) {
        if (*p < '0' || *p > '9')
            return false;
        const uint32_t digit = static_cast<uint32_t>(*p - '0');
        if (parsed > (UINT32_MAX - digit) / 10)
            return false;
        parsed = parsed * 10 + digit;
    }
    *value = parsed;
    return true;
}

bool parseEvent(const char* name, EventType* type) {
    struct NamedEvent {
        const char* name;
        EventType type;
    };
    static const NamedEvent kEvents[] = {
        {"UP", EVT_UP},       {"DOWN", EVT_DOWN},
        {"LEFT", EVT_LEFT},   {"RIGHT", EVT_RIGHT},     {"OK", EVT_OK},
        {"BACK", EVT_BACK},   {"OK_LONG", EVT_OK_LONG},
    };
    for (const NamedEvent& event : kEvents) {
        if (std::strcmp(name, event.name) == 0) {
            *type = event.type;
            return true;
        }
    }
    return false;
}

bool appendAction(const char* spec, std::vector<Action>* actions) {
    if (!spec || !*spec || !actions)
        return false;
    const char* at_text = std::strrchr(spec, '@');
    const size_t name_length = at_text ? static_cast<size_t>(at_text - spec) : std::strlen(spec);
    if (name_length == 0 || name_length >= 16)
        return false;

    char name[16];
    std::memcpy(name, spec, name_length);
    name[name_length] = '\0';

    Action action;
    if (!parseEvent(name, &action.type))
        return false;
    if (at_text && !parseU32(at_text + 1, &action.at_ms))
        return false;
    actions->push_back(action);
    return true;
}

bool appendActionList(const char* list, std::vector<Action>* actions) {
    if (!list || !*list || !actions)
        return false;
    const char* start = list;
    while (true) {
        const char* comma = std::strchr(start, ',');
        const size_t length = comma ? static_cast<size_t>(comma - start) : std::strlen(start);
        if (length == 0)
            return false;
        std::string part(start, length);
        if (!appendAction(part.c_str(), actions))
            return false;
        if (!comma)
            break;
        start = comma + 1;
    }
    return true;
}

bool parseOptions(int argc, char** argv, Options* options) {
    for (int i = 1; i < argc; ++i) {
        const char* arg = argv[i];
        if (std::strcmp(arg, "--expect-app-id") == 0) {
            if (++i >= argc || !*argv[i]) {
                std::fprintf(stderr, "crabit_sdk_preview: --expect-app-id needs an ID\n");
                return false;
            }
            options->expected_app_id = argv[i];
            continue;
        }
        if (std::strcmp(arg, "--headless") == 0) {
            if (++i >= argc) {
                std::fprintf(stderr, "crabit_sdk_preview: --headless needs a bitmap path\n");
                return false;
            }
            options->headless = true;
            options->bmp_path = argv[i];
            continue;
        }
        if (std::strcmp(arg, "--frames") == 0) {
            if (++i >= argc || !parseU32(argv[i], &options->frames) || options->frames == 0) {
                std::fprintf(stderr, "crabit_sdk_preview: invalid --frames\n");
                return false;
            }
            continue;
        }
        if (std::strcmp(arg, "--step-ms") == 0) {
            if (++i >= argc || !parseU32(argv[i], &options->step_ms) || options->step_ms == 0) {
                std::fprintf(stderr, "crabit_sdk_preview: invalid --step-ms\n");
                return false;
            }
            continue;
        }
        if (std::strcmp(arg, "--clock-ms") == 0) {
            if (++i >= argc || !parseU32(argv[i], &options->clock_ms)) {
                std::fprintf(stderr, "crabit_sdk_preview: invalid --clock-ms\n");
                return false;
            }
            continue;
        }
        if (std::strcmp(arg, "--action") == 0) {
            if (++i >= argc || !appendActionList(argv[i], &options->actions)) {
                std::fprintf(stderr, "crabit_sdk_preview: invalid --action value\n");
                return false;
            }
            continue;
        }
        std::fprintf(stderr, "crabit_sdk_preview: unknown argument '%s'\n", arg);
        return false;
    }

    if (!options->headless && !options->actions.empty()) {
        std::fprintf(stderr, "crabit_sdk_preview: --action requires --headless\n");
        return false;
    }
    if (options->headless && (!options->bmp_path || !*options->bmp_path)) {
        std::fprintf(stderr, "crabit_sdk_preview: --headless needs a bitmap path\n");
        return false;
    }

    std::stable_sort(options->actions.begin(), options->actions.end(),
                     [](const Action& left, const Action& right) {
                         return left.at_ms < right.at_ms;
                     });
    return true;
}

// The SDK app must be above a launcher page so AppManager can pop it on BACK.
// Defer opening a new page until the launcher's button dispatch has returned.
bool reopenRequested = false;
class PreviewLauncher : public Application {
public:
    const char* getAppName() override { return "PREVIEW"; }
    Widget* buildUI() override {
        return new Button(new Text("OPEN SDK APP", 8), []() { reopenRequested = true; });
    }
};

bool launchSdkApp(std::string& app_name) {
    const char* name = crabit::sdk::internal::launchSelectedApp();
    if (!name) {
        std::fprintf(stderr, "crabit_sdk_preview: could not launch a named cooperative app page\n");
        return false;
    }
    app_name = name;
    return true;
}

bool updatePreview(WindowManager& window, QueuedInput& input, std::string& app_name) {
    AppManager::tick();
    while (!input.empty()) {
        window.update();
        if (reopenRequested) {
            reopenRequested = false;
            if (!launchSdkApp(app_name))
                return false;
        }
    }
    window.drawFrame();
    return true;
}

int runHeadless(const Options& options) {
    HostMemory memory;
    FrameCanvas canvas;
    QueuedInput input;
    Clock::init(options.clock_ms);
    crabit::sdk::host::SensorFixture::instance().reset();
    crabit::sdk::host::SensorFixture::instance().pump(options.clock_ms);
    input.init();

    WindowManager window(&canvas, &input);
    AppManager::init(&canvas, &input);
    AppManager::launch(new PreviewLauncher());
    std::string app_name;
    if (!launchSdkApp(app_name)) {
        AppManager::shutdown();
        return 1;
    }

    size_t next_action = 0;
    for (uint32_t frame = 0; frame < options.frames; ++frame) {
        const uint32_t now =
            options.clock_ms + static_cast<uint32_t>(frame * options.step_ms);
        Clock::set(now);
        crabit::sdk::host::SensorFixture::instance().pump(now);

        while (next_action < options.actions.size() &&
               options.actions[next_action].at_ms <= now) {
            input.push(options.actions[next_action].type);
            ++next_action;
        }

        if (!updatePreview(window, input, app_name)) {
            AppManager::shutdown();
            return 1;
        }
    }

    if (next_action != options.actions.size()) {
        std::fprintf(stderr,
                     "crabit_sdk_preview: %u action(s) were scheduled beyond the last frame\n",
                     static_cast<unsigned>(options.actions.size() - next_action));
        AppManager::shutdown();
        return 1;
    }

    const uint32_t displayed = canvas.displayCount();
    if (displayed == 0) {
        std::fprintf(stderr, "crabit_sdk_preview: app never produced a frame\n");
        AppManager::shutdown();
        return 1;
    }
    const uint32_t lit = canvas.litPixels();
    const bool saved = canvas.saveBmp(options.bmp_path);
    if (!saved) {
        std::fprintf(stderr, "crabit_sdk_preview: could not write '%s'\n", options.bmp_path);
        AppManager::shutdown();
        return 1;
    }

    std::printf(
        "crabit_sdk_preview app=\"%s\" id=\"%s\" frames=%u displayed=%u lit=%u "
        "actions=%u/%u page=%s bmp=\"%s\"\n",
        app_name.c_str(), CRABIT_SDK_APP_ID, static_cast<unsigned>(options.frames),
        static_cast<unsigned>(displayed), static_cast<unsigned>(lit),
        static_cast<unsigned>(next_action), static_cast<unsigned>(options.actions.size()),
        window.getStackSize() > 1 ? "app" : "launcher", options.bmp_path);

    AppManager::shutdown();

    return 0;
}

// Local bridge protocol: a first frame at startup, then one frame for every
// TICK or NanoUI event on stdin. Frames are 128x64, row-major, MSB-first.
bool writeStreamFrame(const FrameCanvas& canvas) {
    uint8_t packed[kWidth * kHeight / 8]{};
    const auto& pixels = canvas.pixels();
    for (size_t i = 0; i < pixels.size(); ++i)
        if (pixels[i])
            packed[i / 8] |= static_cast<uint8_t>(0x80u >> (i % 8));
    return std::fwrite(packed, 1, sizeof(packed), stdout) == sizeof(packed) &&
           std::fflush(stdout) == 0;
}

int runStream() {
#if defined(_WIN32)
    if (_setmode(_fileno(stdout), _O_BINARY) == -1)
        return 1;
#endif
    using Timer = std::chrono::steady_clock;
    const auto start = Timer::now();
    HostMemory memory;
    FrameCanvas canvas;
    QueuedInput input;
    Clock::init(0);
    crabit::sdk::host::SensorFixture::instance().reset();
    crabit::sdk::host::SensorFixture::instance().pump(0);
    input.init();

    WindowManager window(&canvas, &input);
    AppManager::init(&canvas, &input);
    AppManager::launch(new PreviewLauncher());
    std::string app_name;
    int status = 1;
    if (launchSdkApp(app_name) && updatePreview(window, input, app_name) && writeStreamFrame(canvas)) {
        char command[16];
        while (true) {
            if (!std::fgets(command, sizeof(command), stdin)) {
                if (std::feof(stdin) && !std::ferror(stdin))
                    status = 0;
                break;
            }
            char* end = std::strchr(command, '\n');
            if (!end) {
                std::fprintf(stderr, "crabit_sdk_preview: invalid stream command\n");
                break;
            }
            *end = '\0';
            EventType event = EVT_NONE;
            if (std::strcmp(command, "TICK") != 0 && !parseEvent(command, &event)) {
                std::fprintf(stderr, "crabit_sdk_preview: unknown stream command\n");
                break;
            }
            const auto elapsed = std::chrono::duration_cast<std::chrono::milliseconds>(
                Timer::now() - start);
            const auto now = static_cast<uint32_t>(elapsed.count());
            Clock::set(now);
            crabit::sdk::host::SensorFixture::instance().pump(now);
            if (event != EVT_NONE)
                input.push(event);
            if (!updatePreview(window, input, app_name) || !writeStreamFrame(canvas))
                break;
        }
    }
    AppManager::shutdown();
    return status;
}

#if defined(_WIN32)
FrameCanvas* g_canvas = nullptr;
QueuedInput* g_input = nullptr;

LRESULT CALLBACK windowProc(HWND hwnd, UINT message, WPARAM wParam, LPARAM lParam) {
    if (message == WM_PAINT) {
        PAINTSTRUCT paint;
        HDC dc = BeginPaint(hwnd, &paint);
        RECT client;
        GetClientRect(hwnd, &client);
        HBRUSH black = static_cast<HBRUSH>(GetStockObject(BLACK_BRUSH));
        FillRect(dc, &client, black);

        if (g_canvas) {
            BITMAPINFO info = {};
            info.bmiHeader.biSize = sizeof(BITMAPINFOHEADER);
            info.bmiHeader.biWidth = kWidth;
            info.bmiHeader.biHeight = -kHeight;
            info.bmiHeader.biPlanes = 1;
            info.bmiHeader.biBitCount = 32;
            info.bmiHeader.biCompression = BI_RGB;

            std::vector<uint32_t> rgb(static_cast<size_t>(kWidth) * kHeight);
            const auto& pixels = g_canvas->pixels();
            for (size_t i = 0; i < rgb.size(); ++i)
                rgb[i] = pixels[i] ? 0x00FFFFFFu : 0u;
            StretchDIBits(dc, 0, 0, kWidth * 4, kHeight * 4, 0, 0, kWidth, kHeight, rgb.data(),
                          &info, DIB_RGB_COLORS, SRCCOPY);
        }
        EndPaint(hwnd, &paint);
        return 0;
    }
    if (message == WM_KEYDOWN && g_input) {
        switch (wParam) {
        case VK_UP:
            g_input->push(EVT_UP);
            break;
        case VK_DOWN:
            g_input->push(EVT_DOWN);
            break;
        case VK_LEFT:
            g_input->push(EVT_LEFT);
            break;
        case VK_RIGHT:
            g_input->push(EVT_RIGHT);
            break;
        case VK_RETURN:
            g_input->push(EVT_OK);
            break;
        case VK_ESCAPE:
            g_input->push(EVT_BACK);
            break;
        default:
            break;
        }
        return 0;
    }
    if (message == WM_DESTROY) {
        PostQuitMessage(0);
        return 0;
    }
    return DefWindowProcA(hwnd, message, wParam, lParam);
}

uint32_t win32Ticks() { return GetTickCount(); }
void win32Delay(uint32_t ms) { Sleep(ms); }

int runWindow() {
    HostMemory memory;
    WNDCLASSA window_class = {};
    window_class.lpfnWndProc = windowProc;
    window_class.hInstance = GetModuleHandleA(nullptr);
    window_class.lpszClassName = "CrabitSdkPreviewWindow";
    window_class.hCursor = LoadCursor(nullptr, IDC_ARROW);
    if (!RegisterClassA(&window_class))
        return 1;

    RECT bounds = {0, 0, kWidth * 4, kHeight * 4};
    AdjustWindowRect(&bounds, WS_OVERLAPPEDWINDOW, FALSE);
    const std::string title = std::string("Crabit SDK Preview - ") + CRABIT_SDK_APP_ID;
    HWND window_handle =
        CreateWindowA(window_class.lpszClassName, title.c_str(), WS_OVERLAPPEDWINDOW,
                      CW_USEDEFAULT, CW_USEDEFAULT, bounds.right - bounds.left,
                      bounds.bottom - bounds.top, nullptr, nullptr, window_class.hInstance, nullptr);
    if (!window_handle)
        return 1;

    FrameCanvas canvas;
    QueuedInput input;
    g_canvas = &canvas;
    g_input = &input;
    HAL_Time::init(win32Ticks, win32Delay);
    crabit::sdk::host::SensorFixture::instance().reset();
    crabit::sdk::host::SensorFixture::instance().pump(crabit::sdk::nowMs());
    input.init();

    WindowManager window(&canvas, &input);
    AppManager::init(&canvas, &input);
    AppManager::launch(new PreviewLauncher());
    std::string app_name;
    int result = launchSdkApp(app_name) ? 0 : 1;
    bool running = result == 0;
    if (running)
        ShowWindow(window_handle, SW_SHOW);
    while (running) {
        MSG message;
        while (PeekMessage(&message, nullptr, 0, 0, PM_REMOVE)) {
            if (message.message == WM_QUIT) {
                running = false;
                break;
            }
            TranslateMessage(&message);
            DispatchMessage(&message);
        }
        if (!running)
            break;

        const uint32_t before = canvas.displayCount();
        crabit::sdk::host::SensorFixture::instance().pump(crabit::sdk::nowMs());
        if (!updatePreview(window, input, app_name)) {
            result = 1;
            break;
        }
        if (canvas.displayCount() != before)
            InvalidateRect(window_handle, nullptr, FALSE);
        Sleep(16);
    }

    AppManager::shutdown();
    g_canvas = nullptr;
    g_input = nullptr;
    if (IsWindow(window_handle))
        DestroyWindow(window_handle);
    return result;
}
#else
int runWindow() {
    std::fprintf(stderr, "crabit_sdk_preview: window mode requires Windows; use --headless\n");
    return 2;
}
#endif

} // namespace

int main(int argc, char** argv) {
    if (argc == 2 && std::strcmp(argv[1], "--stream") == 0)
        return runStream();
    for (int i = 1; i < argc; ++i) {
        if (std::strcmp(argv[i], "--help") == 0 || std::strcmp(argv[i], "-h") == 0) {
            usage();
            return 0;
        }
    }
    Options options;
    if (!parseOptions(argc, argv, &options))
        return 2;
    if (options.expected_app_id && std::strcmp(options.expected_app_id, CRABIT_SDK_APP_ID) != 0) {
        std::fprintf(stderr, "crabit_sdk_preview: expected app id '%s', built '%s'\n",
                     options.expected_app_id, CRABIT_SDK_APP_ID);
        return 2;
    }
    if (options.headless)
        return runHeadless(options);
    return runWindow();
}

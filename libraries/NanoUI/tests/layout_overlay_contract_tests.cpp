// Focused contracts for original overlay/composite widgets.
#include <NanoUI.h>
#include <array>
#include <cstdio>
#include <cstdlib>
#include <cstring>

class OverlayHeap final : public NanoUI::MemoryAdapter {
   public:
    size_t live = 0;
    void* alloc(size_t n) override {
        void* p = std::malloc(n);
        if (p)
            ++live;
        return p;
    }
    void free(void* p) override {
        if (p) {
            --live;
            std::free(p);
        }
    }
};

class OverlayCanvas final : public Canvas {
   public:
    static const int W = 160, H = 100;
    unsigned char pixels[W * H]{};
    void clear() override { std::memset(pixels, 0, sizeof pixels); }
    void display() override {}
    int16_t width() override { return W; }
    int16_t height() override { return H; }
    void drawPixel(int16_t x, int16_t y, uint16_t color) override {
        if (x < 0 || y < 0 || x >= W || y >= H)
            return;
        pixels[y * W + x] = color == C_WHITE;
    }
};

namespace {
int failures = 0;
#define CHECK(x)                                        \
    do {                                                \
        if (!(x)) {                                     \
            ++failures;                                 \
            std::printf("line %d: %s\n", __LINE__, #x); \
        }                                               \
    } while (false)
unsigned fakeTicks = 0;
unsigned getTicks() {
    return fakeTicks;
}

class LayoutProbe final : public RenderObject {
   public:
    Size desired;
    Point painted = {0, 0};
    explicit LayoutProbe(Size s) : desired(s) {}
    void performLayout() override { size = constraints.constrainSize(desired); }
    void paintWorker(Canvas* c, Point p) override {
        painted = p;
        c->fillRect(p.x, p.y, size.width, size.height, C_WHITE);
    }
};

void checkCarousel(OverlayCanvas& canvas) {
    RenderCarousel empty(4, NanoUI::StateKey{});
    empty.layout(BoxConstraints::tight(11, 9));
    CHECK(empty.size.width == 11 && empty.size.height == 9);
    CHECK(!empty.handleEvent({EVT_RIGHT, 0}));
    empty.paint(&canvas, {3, 5});

    RenderCarousel carousel(4, NanoUI::StateKey{});
    LayoutProbe* a = new LayoutProbe({30, 10});
    LayoutProbe* b = new LayoutProbe({35, 14});
    a->parent = &carousel;
    b->parent = &carousel;
    carousel.children.push_back(a);
    carousel.children.push_back(b);
    carousel.selectedIndex = 100;
    carousel.layout(BoxConstraints::tight(20, 8));
    CHECK(carousel.size.width == 20 && carousel.size.height == 8);
    CHECK(carousel.selectedIndex == 1);

    canvas.clear();
    canvas.resetClipRect();
    canvas.setClipRect({10, 10, 25, 25});
    Rect outer = canvas.getClipRect();
    carousel.paint(&canvas, {15, 15});
    Rect after = canvas.getClipRect();
    CHECK(std::memcmp(&outer, &after, sizeof(Rect)) == 0);
    for (int y = 0; y < OverlayCanvas::H; ++y)
        for (int x = 0; x < OverlayCanvas::W; ++x)
            if (x < 10 || x >= 25 || y < 10 || y >= 25)
                CHECK(canvas.pixels[y * OverlayCanvas::W + x] == 0);
    // Carousel owns both dynamically allocated probes until its destructor.
}

class LauncherCanvas final : public Canvas {
   public:
    using Frame = std::array<uint8_t, 1024>;
    Frame pixels{}, flushed{};
    unsigned flushes = 0;
    void clear() override { pixels.fill(0); }
    void display() override {
        flushed = pixels;
        ++flushes;
    }
    int16_t width() override { return 128; }
    int16_t height() override { return 64; }
    void drawPixel(int16_t x, int16_t y, uint16_t color) override {
        const Rect clip = getClipRect();
        if (x < 0 || y < 0 || x >= 128 || y >= 64 || x < clip.left || x >= clip.right ||
            y < clip.top || y >= clip.bottom)
            return;
        auto& byte = pixels[(y / 8) * 128 + x];
        const uint8_t bit = 1u << (y % 8);
        if (color == C_INVERT)
            byte ^= bit;
        else if (color == C_WHITE)
            byte |= bit;
        else
            byte &= ~bit;
    }
};

class LauncherFixtureApp final : public Application {
   public:
    const char* getAppName() override { return "Launcher child"; }
    Widget* buildUI() override { return new Button(new Text("APP", 8), [] {}); }
};

class LauncherFixture final : public Application {
   public:
    int builds = 0;
    const char* getAppName() override { return "Launcher fixture"; }
    Widget* buildUI() override {
        ++builds;
        return new PageTransition(
            new ModernMenu(
                {icon("B", [] {}), icon("W", [] {}), icon("G", [] {}),
                 icon("S", [] { AppManager::tryLaunchCooperativePage(new LauncherFixtureApp); })},
                {"BLE", "WIFI", "GAMES", "SDK APP"}, "launcher_main"),
            TransitionType::FadeOutIn);
    }

   private:
    static Widget* icon(const char* label, VoidCallback click) {
        return new Button(new Container(new Text(label, 8), 28, 28, 0, false, 2), click);
    }
};

void checkLauncherReturn() {
    const unsigned cadences[][4] = {
        {1, 1, 1, 1}, {4, 4, 4, 4}, {8, 8, 8, 8}, {16, 16, 16, 16}, {20, 20, 20, 20},
        {25, 25, 25, 25}, {30, 30, 30, 30}, {32, 32, 32, 32}, {38, 38, 38, 38},
        {39, 39, 39, 39}, {40, 40, 40, 40}, {8, 25, 17, 32}, {33, 12, 20, 7},
    };
    for (const auto& cadence : cadences) {
        LauncherCanvas canvas;
        WindowManager wm(&canvas, nullptr);
        AppManager::init(&canvas, nullptr);
        auto* launcher = new LauncherFixture;
        AppManager::launch(launcher);
        auto settle = [&] {
            const unsigned start = canvas.flushes;
            const auto deadline = fakeTicks + 3000;
            for (unsigned i = 0; fakeTicks < deadline; ++i) {
                fakeTicks += cadence[i % 4];
                wm.drawFrame();
            }
            CHECK(canvas.flushes > start);
            const unsigned end = canvas.flushes;
            for (unsigned i = 0; i < 16; ++i) {
                fakeTicks += cadence[i % 4];
                wm.drawFrame();
            }
            CHECK(canvas.flushes == end);
            return canvas.flushed;
        };
        const auto first = settle();
        for (int row = 0; row < 3; ++row) {
            wm.dispatchEvent({EVT_DOWN, 0});
            settle();
        }
        const auto before = canvas.flushed;
        CHECK(before != first);
        const auto key = NanoUI::makeStateKey("launcher_main");
        CHECK(wm.getState(key, -1) == 3);
        wm.dispatchEvent({EVT_OK, 0});
        CHECK(wm.getStackSize() == 2);
        CHECK(settle() != before);
        wm.dispatchEvent({EVT_BACK, 0});
        CHECK(wm.getStackSize() == 1 && wm.getPageOwner() == launcher);
        CHECK(launcher->builds == 2 && wm.getState(key, -1) == 3);
        const auto after = settle();
        unsigned changedBytes = 0;
        for (size_t i = 0; i < before.size(); ++i)
            changedBytes += before[i] != after[i];
        std::printf("launcher cadence %u/%u/%u/%u ms: changed OLED bytes=%u\n", cadence[0],
                    cadence[1], cadence[2], cadence[3], changedBytes);
        CHECK(before == after);
        AppManager::shutdown();
    }
}

void checkImageMenu(OverlayCanvas& canvas) {
    RenderImageMenu empty(nullptr, 0);
    empty.layout(BoxConstraints::loose({13, 4}));
    CHECK(empty.size.width == 13 && empty.size.height == 4);
    CHECK(!empty.handleEvent({EVT_DOWN, 0}));
    empty.paint(canvas.width() ? &canvas : nullptr, {8, 7});
}

void checkTransition(OverlayCanvas& canvas) {
    RenderPageTransition transition(TransitionType::CRT_Expand);
    LayoutProbe* content = new LayoutProbe({40, 22});
    transition.child = content;
    content->parent = &transition;
    transition.layout(BoxConstraints::tight(40, 22));
    CHECK(transition.size.width == 40 && transition.size.height == 22);
    canvas.clear();
    canvas.resetClipRect();
    canvas.setClipRect({12, 9, 30, 25});
    Rect before = canvas.getClipRect();
    transition.paint(&canvas, {10, 8});
    const Rect after = canvas.getClipRect();
    CHECK(std::memcmp(&before, &after, sizeof(Rect)) == 0);
}

void checkPopup(OverlayCanvas& canvas) {
    RenderPopupRoot root;
    Widget* pending = new SizedBox(14, 11);
    Popup::show(pending, 14, 11);
    root.layout(BoxConstraints::tight(36, 26));
    CHECK(root.size.width == 36 && root.size.height == 26);
    CHECK(root.popup && root.popup->size.width == 14 && root.popup->size.height == 11);
    const Size contentSize = root.popup->size;
    root.markNeedsLayout();
    root.layout(BoxConstraints::tight(36, 26));
    CHECK(root.popup->size.width == contentSize.width &&
          root.popup->size.height == contentSize.height);
    CHECK(root.popupFrame.width == contentSize.width + 6 &&
          root.popupFrame.height == contentSize.height + 6);
    Popup::hide();
    root.markNeedsLayout();
    root.layout(BoxConstraints::tight(4, 3));
    delete pending;  // Borrowed configuration outlives its RenderObject.
    CHECK(root.size.width == 4 && root.size.height == 3 && root.popup == nullptr);

    Widget* tiny = new SizedBox(15, 12);
    Popup::show(tiny, 15, 12);
    root.markNeedsLayout();
    root.layout(BoxConstraints::tight(3, 2));
    CHECK(root.size.width == 3 && root.size.height == 2);
    CHECK(root.popup && root.popup->size.width <= 0 && root.popup->size.height <= 0);
    Popup::hide();
    root.markNeedsLayout();
    root.layout(BoxConstraints::tight(3, 2));
    delete tiny;
    CHECK(root.popup == nullptr);
    canvas.clear();
    canvas.resetClipRect();
    canvas.setClipRect({20, 20, 24, 23});
    Rect oldClip = canvas.getClipRect();
    root.paint(&canvas, {18, 19});
    Rect newClip = canvas.getClipRect();
    CHECK(std::memcmp(&oldClip, &newClip, sizeof(Rect)) == 0);
}
}  // namespace

int main() {
    OverlayHeap heap;
    NanoUI::MemoryPool::instance().setAdapter(&heap);
    HAL_Time::init(getTicks, nullptr);
    OverlayCanvas canvas;
    checkCarousel(canvas);
    checkLauncherReturn();
    checkImageMenu(canvas);
    checkTransition(canvas);
    checkPopup(canvas);
    CHECK(NanoUI::MemoryPool::instance().getWidgetUsage() == 0);
    CHECK(NanoUI::MemoryPool::instance().getRenderUsage() == 0);
    CHECK(heap.live == 0);
    NanoUI::MemoryPool::instance().setAdapter(nullptr);
    std::printf("layout overlay failures=%d\n", failures);
    return failures ? 1 : 0;
}

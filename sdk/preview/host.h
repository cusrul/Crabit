#ifndef CRABIT_SDK_PREVIEW_HOST_H
#define CRABIT_SDK_PREVIEW_HOST_H

// Deterministic host port used by the Crabit SDK preview and its tests.
// It implements exactly the NanoUI Canvas / InputDriver / HAL_Time contracts;
// no product hardware service is involved.

#include <NanoUI/NanoUI.h>

#include <array>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <queue>

namespace crabit {
namespace sdk {
namespace host {

constexpr int kWidth = 128;
constexpr int kHeight = 64;

// The fixed-capacity NanoUI backend requires a platform allocator. The host
// uses the heap, so this does not reproduce the watch's byte-level RAM budget.
class HostMemory final : public NanoUI::MemoryAdapter {
public:
    HostMemory() { NanoUI::MemoryPool::instance().setAdapter(this); }
    ~HostMemory() override { NanoUI::MemoryPool::instance().setAdapter(nullptr); }
    void* alloc(size_t size) override { return std::malloc(size); }
    void free(void* ptr) override { std::free(ptr); }
};

// Monotonic test clock.  HAL_Time is process-global, so initialise it before
// launching an app and use Clock::set/advance between frames.
class Clock {
   public:
    static void init(uint32_t start_ms) {
        nowRef() = start_ms;
        HAL_Time::init(&Clock::ticks, &Clock::delay);
    }

    static uint32_t ticks() { return nowRef(); }
    static void set(uint32_t now_ms) { nowRef() = now_ms; }
    static void advance(uint32_t delta_ms) { nowRef() += delta_ms; }

   private:
    static uint32_t& nowRef() {
        static uint32_t now = 0;
        return now;
    }
    static void delay(uint32_t) {}
};

class FrameCanvas : public ::Canvas {
   public:
    FrameCanvas() { pixels_.fill(0); resetClipRect(); }

    void clear() override { pixels_.fill(0); }

    void display() override { ++display_count_; }

    void drawPixel(int16_t x, int16_t y, uint16_t color) override {
        if (x < 0 || x >= kWidth || y < 0 || y >= kHeight)
            return;
        uint8_t& pixel = pixels_[static_cast<size_t>(y) * kWidth + x];
        if (color == C_INVERT)
            pixel = pixel ? 0 : 1;
        else
            pixel = color == C_BLACK ? 0 : 1;
    }

    int16_t width() override { return kWidth; }
    int16_t height() override { return kHeight; }

    uint32_t displayCount() const { return display_count_; }
    bool anyLit() const {
        for (size_t i = 0; i < pixels_.size(); ++i) {
            if (pixels_[i])
                return true;
        }
        return false;
    }
    uint32_t litPixels() const {
        uint32_t count = 0;
        for (size_t i = 0; i < pixels_.size(); ++i) {
            if (pixels_[i])
                ++count;
        }
        return count;
    }
    const std::array<uint8_t, kWidth * kHeight>& pixels() const { return pixels_; }

    // 24-bit uncompressed BMP, bottom-up, written to an explicit path.
    bool saveBmp(const char* path) const {
        if (!path || !*path)
            return false;
        std::FILE* file = std::fopen(path, "wb");
        if (!file)
            return false;

        const uint32_t pixel_bytes = static_cast<uint32_t>(kWidth * kHeight * 3);
        unsigned char header[54] = {};
        header[0] = 'B';
        header[1] = 'M';
        put32(header + 2, 54 + pixel_bytes);
        put32(header + 10, 54);
        put32(header + 14, 40);
        put32(header + 18, kWidth);
        put32(header + 22, kHeight);
        put16(header + 26, 1);
        put16(header + 28, 24);
        put32(header + 34, pixel_bytes);

        bool ok = std::fwrite(header, 1, sizeof(header), file) == sizeof(header);
        for (int y = kHeight - 1; ok && y >= 0; --y) {
            for (int x = 0; x < kWidth; ++x) {
                const unsigned char level =
                    pixels_[static_cast<size_t>(y) * kWidth + x] ? 255 : 0;
                const unsigned char bgr[3] = {level, level, level};
                if (std::fwrite(bgr, 1, 3, file) != 3) {
                    ok = false;
                    break;
                }
            }
        }
        if (std::fclose(file) != 0)
            ok = false;
        return ok;
    }

   private:
    static void put16(unsigned char* p, uint16_t value) {
        p[0] = static_cast<unsigned char>(value & 255u);
        p[1] = static_cast<unsigned char>(value >> 8);
    }
    static void put32(unsigned char* p, uint32_t value) {
        p[0] = static_cast<unsigned char>(value & 255u);
        p[1] = static_cast<unsigned char>((value >> 8) & 255u);
        p[2] = static_cast<unsigned char>((value >> 16) & 255u);
        p[3] = static_cast<unsigned char>(value >> 24);
    }

    std::array<uint8_t, kWidth * kHeight> pixels_{};
    uint32_t display_count_ = 0;
};

class QueuedInput : public ::InputDriver {
   public:
    void init() override {
        while (!events_.empty())
            events_.pop();
    }

    UIEvent poll() override {
        if (events_.empty())
            return UIEvent{EVT_NONE, 0};
        const UIEvent event = events_.front();
        events_.pop();
        return event;
    }

    void push(EventType type) { events_.push(UIEvent{type, 0}); }
    bool empty() const { return events_.empty(); }

   private:
    std::queue<UIEvent> events_;
};

} // namespace host
} // namespace sdk
} // namespace crabit

#endif // CRABIT_SDK_PREVIEW_HOST_H

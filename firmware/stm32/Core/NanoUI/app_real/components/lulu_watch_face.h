#pragma once

#include "NanoUI/NanoUI.h"
#include "lulu_watch_face_asset.h"

class LuluWatchFace final : public Widget {
    const char* time;
    const NanoUI::NanoUIText* date;
    const uint8_t* frame;

    class Render final : public RenderObject {
        const char* time;
        const NanoUI::NanoUIText* date;
        const uint8_t* frame;

       public:
        Render(const char* time, const NanoUI::NanoUIText* date, const uint8_t* frame)
            : time(time), date(date), frame(frame) {}

        void performLayout() override { size = constraints.constrainSize({128, 64}); }

        void paintWorker(Canvas* canvas, Point p) override {
            canvas->drawText(p.x + 5, p.y + 5, "LULU", 8);
            {
                ScopedClip time_clip(canvas, {int16_t(p.x + 5), int16_t(p.y + 20),
                                              int16_t(p.x + 75), int16_t(p.y + 44)});
                canvas->drawChar(p.x + 5, p.y + 20, time[0], C_WHITE, 3);
                canvas->drawChar(p.x + 21, p.y + 20, time[1], C_WHITE, 3);
                canvas->fillRect(p.x + 38, p.y + 26, 3, 3, C_WHITE);
                canvas->fillRect(p.x + 38, p.y + 32, 3, 3, C_WHITE);
                canvas->drawChar(p.x + 43, p.y + 20, time[3], C_WHITE, 3);
                canvas->drawChar(p.x + 59, p.y + 20, time[4], C_WHITE, 3);
            }
            canvas->drawLine(p.x + 5, p.y + 47, p.x + 64, p.y + 47, C_WHITE);
            canvas->drawText(p.x + 5, p.y + 52, date->c_str(), 8);
            const auto* pixels = lulu_watch_face_asset + 12 + *frame * 288;
            canvas->drawBitmapPage(p.x + 76, p.y + 9, pixels, 48, 46, C_WHITE);
        }
    };

   public:
    static constexpr uint32_t frame_ms = 1000 / 17;
    static constexpr uint8_t frame_count = 14;

    LuluWatchFace(const char* time, const NanoUI::NanoUIText* date, const uint8_t* frame)
        : time(time), date(date), frame(frame) {}

    RenderObject* createRenderObject() override { return new Render(time, date, frame); }
};

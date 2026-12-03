#pragma once
#include <cstdint>

namespace CrabitWeather {
inline constexpr unsigned MaxDays = 1;
}
namespace Crabit::NetworkWeather {
struct Day { uint32_t date; int low, high; uint8_t code; };
inline unsigned phoneCount() { return 1; }
inline const Day& phoneDay(unsigned) {
    static constexpr Day day{20261123, 180, 245, 0};
    return day;
}
inline const char* condition(uint8_t) { return "晴"; }
}

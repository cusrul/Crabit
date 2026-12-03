#pragma once
#include <cstdint>

inline int hrtc;
inline constexpr int HAL_OK = 0;
inline constexpr int RTC_FORMAT_BIN = 0;
struct RTC_TimeTypeDef { uint8_t Hours, Minutes; };
struct RTC_DateTypeDef { uint8_t Year, Month, Date, WeekDay; };
inline int HAL_RTC_GetTime(int*, RTC_TimeTypeDef* time, int) {
    *time = {10, 8};
    return HAL_OK;
}
inline int HAL_RTC_GetDate(int*, RTC_DateTypeDef* date, int) {
    *date = {26, 11, 23, 1};
    return HAL_OK;
}

#pragma once

// Declarative settings/preferences description served to the phone.
//
// The phone renders its settings list from this table, so adding a field here
// (plus the firmware storage/parse work) is enough for an installed app to show
// the new control after it reconnects. The wire encoding stays ASCII key=value;
// this table only describes labels, grouping, control type and bounds.
//
// Chunk reply format (value length <= CrabitWire::MAX_VALUE):
//   schema=<version>:<index>/<count>;<field>;<field>...
// field:
//   key,label,group,type,format,min,max,step[,value:label|value:label...]
// group:  0 = settings, 1 = preferences
// type:   b = toggle, r = range, e = choice
// format: p = percent (0-100), d = deci-percent (tenths, e.g. brightness),
//         t = milliseconds, n = raw
//
// Keep labels free of ',', ';', '|' and ':'.

#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "crabit_wire.h"

namespace CrabitSettings {

struct SchemaField {
    const char* key;
    const char* label;
    uint8_t group;
    char type;
    char format;
    int32_t min;
    int32_t max;
    int32_t step;
    const char* options;  // nullptr for toggles/ranges
};

inline constexpr uint8_t SCHEMA_VERSION = 1;

// Order is the phone's display order inside each group.
inline constexpr SchemaField SCHEMA_FIELDS[] = {
    {"brightness", "亮度", 0, 'r', 'd', 0, 1000, 10, nullptr},
    {"invert", "反色显示", 0, 'b', 'n', 0, 1, 1, nullptr},
    {"screen_off_ms", "息屏时间", 0, 'e', 't', 0, 0, 0,
     "3000:3秒|5000:5秒|10000:10秒|15000:15秒|30000:30秒"},
    {"deep_sleep_ms", "息屏后深度休眠延迟", 0, 'e', 't', 0, 0, 0,
     "0:不进入|5000:5秒|10000:10秒|15000:15秒|30000:30秒|60000:60秒"},
    {"pat", "触摸操作（PAT）", 1, 'b', 'n', 0, 1, 1, nullptr},
    {"qmi", "倾斜操作（QMI）", 1, 'b', 'n', 0, 1, 1, nullptr},
    {"lift", "抬腕唤醒", 1, 'b', 'n', 0, 1, 1, nullptr},
    {"tap", "敲击唤醒", 1, 'b', 'n', 0, 1, 1, nullptr},
    {"sound", "声音反馈", 1, 'b', 'n', 0, 1, 1, nullptr},
    {"led", "灯光反馈", 1, 'b', 'n', 0, 1, 1, nullptr},
    {"volume", "音量", 1, 'r', 'p', 0, 100, 1, nullptr},
    {"led_level", "灯光强度", 1, 'r', 'p', 0, 100, 1, nullptr},
    {"face", "表盘", 1, 'e', 'n', 0, 4, 1,
     "0:反白底栏|1:点阵|2:极简|3:左右分区|4:双行时刻"},
};

inline constexpr uint8_t SCHEMA_FIELD_COUNT =
    sizeof(SCHEMA_FIELDS) / sizeof(SCHEMA_FIELDS[0]);

inline size_t formatSchemaField(char* out, size_t capacity, const SchemaField& field) {
    if (!out || capacity == 0) return 0;
    const int head = snprintf(out, capacity, "%s,%s,%u,%c,%c,%ld,%ld,%ld", field.key,
                              field.label, unsigned(field.group), field.type, field.format,
                              long(field.min), long(field.max), long(field.step));
    if (head < 0 || size_t(head) >= capacity) return 0;
    size_t length = size_t(head);
    if (field.options && field.options[0]) {
        const size_t options = strlen(field.options);
        if (length + 1 + options >= capacity) return 0;
        out[length++] = ',';
        memcpy(out + length, field.options, options);
        length += options;
    }
    return length;
}

// Builds one schema chunk. Returns false when the index is out of range.
inline bool buildSchemaChunk(uint8_t index, char* out, size_t capacity) {
    if (!out || capacity == 0) return false;
    // Worst-case header "schema=255:255/255" plus the NUL; reserve it while
    // measuring so the count does not depend on itself.
    constexpr size_t HEADER_RESERVE = 24;
    if (capacity <= HEADER_RESERVE) return false;
    const size_t body_capacity = capacity - HEADER_RESERVE;

    uint8_t count = 0;
    size_t used = 0;
    for (uint8_t i = 0; i < SCHEMA_FIELD_COUNT; ++i) {
        char field[CrabitWire::MAX_VALUE + 1];
        const size_t length = formatSchemaField(field, sizeof(field), SCHEMA_FIELDS[i]);
        if (length == 0) return false;
        const size_t need = length + 1;  // leading ';'
        if (used == 0 || used + need > body_capacity) {
            ++count;
            used = need;
        } else {
            used += need;
        }
    }
    if (index >= count) return false;

    const int header = snprintf(out, capacity, "schema=%u:%u/%u", unsigned(SCHEMA_VERSION),
                                unsigned(index), unsigned(count));
    if (header < 0 || size_t(header) >= capacity) return false;

    size_t length = size_t(header);
    uint8_t chunk = 0;
    size_t chunk_used = 0;
    for (uint8_t i = 0; i < SCHEMA_FIELD_COUNT; ++i) {
        char field[CrabitWire::MAX_VALUE + 1];
        const size_t field_length = formatSchemaField(field, sizeof(field), SCHEMA_FIELDS[i]);
        if (field_length == 0) return false;
        const size_t need = field_length + 1;
        if (chunk_used == 0 || chunk_used + need > body_capacity) {
            ++chunk;
            chunk_used = 0;
        }
        if (chunk - 1 != index) {
            chunk_used += need;
            continue;
        }
        if (length + need >= capacity) return false;
        out[length++] = ';';
        memcpy(out + length, field, field_length);
        length += field_length;
        chunk_used += need;
    }
    out[length] = '\0';
    return length <= CrabitWire::MAX_VALUE;
}

// Recognises "schema:<index>" and extracts the index.
inline bool parseSchemaCommand(const char* value, size_t size, uint8_t& index) {
    if (!value || size < 8 || memcmp(value, "schema:", 7) != 0) return false;
    uint32_t parsed = 0;
    for (size_t i = 7; i < size; ++i) {
        const char c = value[i];
        if (c < '0' || c > '9') return false;
        parsed = parsed * 10 + uint32_t(c - '0');
        if (parsed > 255) return false;
    }
    index = uint8_t(parsed);
    return true;
}

}  // namespace CrabitSettings

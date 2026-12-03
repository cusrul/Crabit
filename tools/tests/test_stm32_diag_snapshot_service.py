import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SERVICE = ROOT / "firmware/stm32/product/services/diagnostics/diagnostic_service.cpp"
SHARED = ROOT / "firmware/shared"

HEADERS = {
    "comms_link.h": """
#pragma once
#include <stdint.h>
namespace CrabitLink { void send(const char*, const char*, uint16_t); }
""",
    "main.h": """
#pragma once
#include <stdint.h>
uint32_t HAL_GetTick();
""",
    "sensor_snapshot.h": """
#pragma once
#include <stdint.h>
struct StmSensorSnapshot {
    uint32_t published_at;
    struct { float ax, ay, az; bool is_valid; uint32_t timestamp; } imu;
    struct { int32_t dx, dy; bool lifted; } optical;
    struct { float pressure, temperature; } pressure;
    struct { float voltage; int percent; bool is_valid, voltage_valid, charging_valid, is_charging; uint32_t timestamp; } battery;
};
bool STM32_ReadSensorSnapshot(StmSensorSnapshot*);
""",
    "topics.h": """
#pragma once
namespace Topics {
constexpr const char *DiagBattery = "diag/battery", *AppUsb = "app/usb",
    *AppBadusb = "app/badusb", *DiagEcho = "diag/echo", *DiagImu = "diag/imu",
    *DiagSnapshot = "diag/snapshot";
}
""",
    "usb.h": """
#pragma once
#include <stddef.h>
namespace Usb { void scriptHandle(const char*, size_t, char*, size_t); }
""",
}

PROGRAM = r"""
#include "diagnostic_service.h"
#include "sensor_snapshot.h"
#include <cassert>
#include <cmath>
#include <cstring>
#include <limits>
#include <string>

StmSensorSnapshot sample{};
bool available = true;
uint32_t tick = 5;
std::string reply;
uint32_t HAL_GetTick() { return tick; }
bool STM32_ReadSensorSnapshot(StmSensorSnapshot* out) {
    if (!available) return false;
    *out = sample;
    return true;
}
namespace CrabitLink {
void send(const char* topic, const char* value, uint16_t id) {
    assert(std::string(topic) == "diag/snapshot" && id == 42);
    reply = value;
}
}
namespace Usb { void scriptHandle(const char*, size_t, char*, size_t) {} }
std::string snapshot() {
    CrabitWire::Message msg{};
    std::strcpy(msg.topic, "diag/snapshot");
    msg.request_id = 42;
    DiagnosticService::handleLate(msg);
    assert(reply.size() <= CrabitWire::MAX_VALUE);
    return reply;
}
int main() {
    sample.published_at = 0xfffffff0u;
    sample.imu = {1.25f, -0.0001f, -0.0f, true, 0};
    sample.optical = {-23, 42, true};
    sample.pressure = {1013.25f, -3.125f};
    sample.battery.percent = 87;
    sample.battery.is_valid = true;
    assert(snapshot() == "imu=1.250,-0.000,-0.000;opt=-23,42,1;bmp=1013.25,-3.12;bat=87;at=4294967280;age=21");
    sample.imu = {-0.0012f, 1.9999f, 0.0625f, true, 0};
    sample.pressure = {0.125f, 0.375f};
    assert(snapshot().find("imu=-0.001,2.000,0.062;opt=-23,42,1;bmp=0.12,0.38;") == 0);
    sample.imu = {std::nextafter(0.0625f, 0.0f), 0.1875f, std::nextafter(0.0625f, 1.0f), true, 0};
    assert(snapshot().find("imu=0.062,0.188,0.063;") == 0);
    sample.battery.percent = 101;
    assert(snapshot().find(";bat=-1;") != std::string::npos);
    sample.imu.ax = 4294967.0f;
    assert(snapshot().find("imu=4294967.000,") == 0);
    sample.imu.ax = 4294968.0f;
    assert(snapshot() == "unavailable;at=4294967280;age=21");
    sample.imu.ax = std::numeric_limits<float>::max();
    assert(snapshot() == "unavailable;at=4294967280;age=21");
    sample.imu.ax = std::numeric_limits<float>::quiet_NaN();
    assert(snapshot() == "unavailable;at=4294967280;age=21");
    sample.imu.ax = 0;
    sample.pressure.temperature = -std::numeric_limits<float>::infinity();
    assert(snapshot() == "unavailable;at=4294967280;age=21");
    sample.pressure.temperature = 0;
    sample.imu = {-4294967.0f, -4294967.0f, -4294967.0f, true, 0};
    sample.pressure = {-42949672.0f, -42949672.0f};
    sample.optical = {INT32_MIN, INT32_MIN, true};
    assert(snapshot().size() <= CrabitWire::MAX_VALUE);
    assert(snapshot().find("imu=") == 0);
    available = false;
    assert(snapshot() == "unavailable");
}
"""


class DiagnosticSnapshotServiceTest(unittest.TestCase):
    def test_actual_service(self):
        compiler = shutil.which("g++")
        self.assertIsNotNone(compiler, "existing local g++ required")
        with tempfile.TemporaryDirectory(prefix="crabit-diag-service-") as directory:
            temp = Path(directory)
            for name, content in HEADERS.items():
                (temp / name).write_text(content, encoding="utf-8")
            source = temp / "test.cpp"
            source.write_text(PROGRAM, encoding="utf-8")
            binary = temp / "test.exe"
            build = subprocess.run(
                [compiler, "-std=c++17", "-I", str(temp), "-I", str(SHARED),
                 "-I", str(SERVICE.parent), str(SERVICE), str(source), "-o", str(binary)],
                capture_output=True, text=True,
            )
            self.assertEqual(build.returncode, 0, build.stdout + build.stderr)
            run = subprocess.run([str(binary)], capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)


if __name__ == "__main__":
    unittest.main()

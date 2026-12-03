#include "NanoUI_Preflight.h"
#include "crabit_shared/topics.h"
#include "NanoUI.h"
#include <SPI.h>
#include <FreeRTOS.h>
#include <task.h>
#include <queue.h>
#include "CrabitBuildProfile.h"
#include "crabit_shared/command_router.h"
#include "crabit_shared/comms_link.h"
#if CRABIT_BW16_ENABLE_OTA
#include <OTA.h>
#include <AmebaMDNS.h>
#endif
#include <WiFi.h>
#include <PowerSave.h>

#include "../AmebaTypes.h"
#include "../config.h"
#include "../Protocol.h"
#include "../AuditRelay.h"
#include "../NetManager.h"
#include "../AmebaStore.h"
#include "../AmebaEventBus.h"
#include "../AmebaServices.h"
#include "drivers/uart_input.h"
#include "drivers/uart_sensors.h"
#include "diagnostic_trace.h"
#if CRABIT_BW16_MEM_PROBE
#include "bw16_memory_probe.h"
#endif
#include "../app/core/launcher.h"
#include "../bw16_oled.h"

using namespace NanoUI;

// AmebaEventBus::subs
std::vector<Subscription> AmebaEventBus::subs;

// AmebaStore Physical Storage
float AmebaStore::imu_ax = 0, AmebaStore::imu_ay = 0, AmebaStore::imu_az = 0;
uint32_t AmebaStore::imu_updated_at = 0;
bool AmebaStore::imu_received = false;
int AmebaStore::display_contrast = -1;
bool AmebaStore::display_dim = false;
int AmebaStore::opt_dx = 0, AmebaStore::opt_dy = 0;
bool AmebaStore::opt_lifted = false;
int AmebaStore::battery_pct = 0;
uint8_t AmebaStore::raw_btn_mask = 0;
int AmebaStore::current_ui_event = 0;
QueueHandle_t AmebaStore::ui_event_queue = NULL;
QueueHandle_t AmebaServices::command_queue = NULL;
QueueHandle_t AmebaServices::notification_queue = NULL;
QueueHandle_t AmebaServices::sensor_queue = NULL;
QueueHandle_t AmebaServices::diagnostic_queue = NULL;

extern "C" void sys_reset(void);
volatile BW16Mode current_mode = MODE_WAITING;
uint32_t boot_time = 0;
volatile bool is_display_active = false;
Bw16RawCanvas canvas;
UartInputDriver input;
UartPAT9125Driver virtual_pat;
WindowManager wm(&canvas, &input);
QueueHandle_t json_msg_queue = NULL;
static bool mode_led_state = false;
static uint32_t mode_led_last_ms = 0;
static uint8_t mode_led_phase = 0;
static BW16Mode mode_led_last_mode = MODE_WAITING;
#if CRABIT_BW16_UI_FRAME_TRACE
static uint32_t last_ui_frame_ms = 0;
#endif
#if CRABIT_BW16_DIAG_HISTORY || CRABIT_BW16_DIAG_LEGACY_UART
static uint32_t boot_diag_last_ms = 0;
static uint32_t ui_alive_last_ms = 0;
static volatile uint32_t uart_trace_bytes = 0, uart_trace_frames = 0, uart_trace_bad = 0;
#define BW16_DIAG_COUNT(counter) (++counter)
#else
#define BW16_DIAG_COUNT(counter) ((void)0)
#endif

void initModeLed() {
  pinMode(PA26, OUTPUT);
  digitalWrite(PA26, LOW);
  mode_led_state = false;
  mode_led_last_ms = millis();
  mode_led_phase = 0;
  mode_led_last_mode = current_mode;
}

void setModeLed(bool on) {
  mode_led_state = on;
  digitalWrite(PA26, on ? HIGH : LOW);
}

uint8_t getModeLedPulseCount(BW16Mode mode) {
  switch (mode) {
    case MODE_WAITING: return 2;
    case MODE_SLEEP:   return 3;
    case MODE_BLE:     return 4;
    case MODE_WIFI:    return 5;
    case MODE_UI:      return 0;
    case MODE_OTA:     return 0;
    default:           return 2;
  }
}

void sendBootDiag(Bw16Diag::Event event, const char* stage) {
#if CRABIT_BW16_DIAG_HISTORY
  Bw16Diag::record(event, 0, static_cast<uint32_t>(current_mode), is_display_active);
#else
  (void)event;
#endif
#if CRABIT_BW16_DIAG_LEGACY_UART
  char msg[96];
  snprintf(
    msg,
    sizeof(msg),
    "%s t=%lu mode=%d ui=%d",
    stage,
    (unsigned long)(millis() - boot_time),
    (int)current_mode,
    is_display_active ? 1 : 0
  );
  Protocol::store_background_msg("boot", msg);
#else
  (void)stage;
#endif
}

void serviceBootDiag() {
#if CRABIT_BW16_DIAG_HISTORY || CRABIT_BW16_DIAG_LEGACY_UART
  uint32_t now = millis();

  if (current_mode == MODE_UI && is_display_active) {
    if (now - ui_alive_last_ms >= 1000) {
      ui_alive_last_ms = now;
      sendBootDiag(Bw16Diag::Event::UiAlive, "ui_alive");
    }
    return;
  }

  if (current_mode != MODE_WAITING
#if CRABIT_BW16_DIAG_HISTORY || CRABIT_BW16_DIAG_ATTACH_TRACE
      && current_mode != MODE_BLE
#endif
  ) return;

  if (now - boot_diag_last_ms >= 1000) {
    boot_diag_last_ms = now;
    if (current_mode == MODE_BLE) {
      Bw16Diag::record(Bw16Diag::Event::BleAlive);
#if CRABIT_BW16_DIAG_LEGACY_UART
      CrabitLink::send(Topics::DiagRadio, "BLE_ALIVE");
#endif
    } else sendBootDiag(Bw16Diag::Event::Waiting, "waiting");
    Bw16Diag::record(Bw16Diag::Event::UartRx, 0, uart_trace_bytes, uart_trace_frames, uart_trace_bad);
#if CRABIT_BW16_DIAG_LEGACY_UART
    char counts[64];
    snprintf(counts, sizeof(counts), "UART_RX:%lu,%lu,%lu",
        (unsigned long)uart_trace_bytes, (unsigned long)uart_trace_frames,
        (unsigned long)uart_trace_bad);
    CrabitLink::send(Topics::DiagRadio, counts);
#endif
  }
#endif
}

#if CRABIT_BW16_MEM_PROBE
// A9 development probe. Runs on the Arduino main task only, allocates nothing
// and only reads the installed FreeRTOS accounting. The configured heap pool
// and task stack sizes are deliberately not reported: only measured bytes are.
static TaskHandle_t mem_probe_main_task = NULL;
static TaskHandle_t mem_probe_uart_task = NULL;
static uint32_t mem_probe_last_ms = 0;
static bool mem_probe_armed = false;

static size_t memProbeHeapFree() { return xPortGetFreeHeapSize(); }
static size_t memProbeHeapMinEver() { return xPortGetMinimumEverFreeHeapSize(); }

static bool memProbeTaskStack(void* task, uint32_t* bytes) {
    if (!task || !bytes) return false;
    TaskStatus_t info{};
    vTaskGetInfo(static_cast<TaskHandle_t>(task), &info, pdTRUE, eInvalid);
    *bytes = static_cast<uint32_t>(info.usStackHighWaterMark) *
             static_cast<uint32_t>(sizeof(StackType_t));
    return true;
}

static void emitMemorySample() {
    Bw16Memory::Sample values{};
    if (!Bw16Memory::sample(values)) return;
    char line[48];
    if (Bw16Memory::formatHeap(line, sizeof(line), values)) {
        CrabitLink::sendBestEffort(Topics::DiagRadio, line);
    }
    if (Bw16Memory::formatStack(line, sizeof(line), values)) {
        CrabitLink::sendBestEffort(Topics::DiagRadio, line);
    }
}

static void serviceMemoryProbe() {
    if (current_mode != MODE_UI || !is_display_active) {
        // One final sample when the UI session ends: the low-water marks are
        // cumulative, so this preserves a short session's floor.
        if (mem_probe_armed) {
            mem_probe_armed = false;
            emitMemorySample();
        }
        return;
    }
    const uint32_t now = millis();
    if (!mem_probe_armed) {
        mem_probe_armed = true;
        // Entry snapshot, then one bounded sample per period.
        mem_probe_last_ms = now - CRABIT_BW16_MEM_PROBE_PERIOD_MS;
    }
    if (!Bw16Memory::due(now, mem_probe_last_ms, CRABIT_BW16_MEM_PROBE_PERIOD_MS)) return;
    mem_probe_last_ms = now;
    emitMemorySample();
}
#endif

void serviceModeLed() {
  if (mode_led_last_mode != current_mode) {
    mode_led_last_mode = current_mode;
    mode_led_phase = 0;
    mode_led_last_ms = millis();
    setModeLed(false);
  }

  uint32_t now = millis();
  uint8_t pulses = getModeLedPulseCount(current_mode);

  if (current_mode == MODE_UI) {
    if (!mode_led_state || now - mode_led_last_ms >= 400) {
      mode_led_last_ms = now;
      setModeLed(true);
    }
    return;
  }

  if (current_mode == MODE_OTA) {
    if (now - mode_led_last_ms >= 100) {
      mode_led_last_ms = now;
      setModeLed(!mode_led_state);
    }
    return;
  }

  const uint16_t on_ms = 120;
  const uint16_t gap_ms = 200;
  const uint32_t cycle_pause_ms = 1600;

  if (mode_led_phase < pulses * 2) {
    if (!mode_led_state) {
      if (now - mode_led_last_ms >= gap_ms) {
        mode_led_last_ms = now;
        setModeLed(true);
      }
    } else {
      if (now - mode_led_last_ms >= on_ms) {
        mode_led_last_ms = now;
        setModeLed(false);
        mode_led_phase++;
      }
    }
  } else {
    if (now - mode_led_last_ms >= cycle_pause_ms) {
      mode_led_last_ms = now;
      mode_led_phase = 0;
    }
  }
}

void releaseOledBus() {
  SPI.end();
  pinMode(PA12, INPUT); pinMode(PA14, INPUT); pinMode(PB1, INPUT); pinMode(PA15, INPUT); pinMode(PB2, INPUT_PULLUP);
}

#if CRABIT_BW16_ENABLE_OTA
void run_ota_mode_tick() {
    static bool ota_started = false;
    static OTA ota;
    if (ota_started) return;
    ota_started = true;
    sendBootDiag(Bw16Diag::Event::OtaBegin, "ota_begin");
    is_display_active = false;
    releaseOledBus();

    // OTA never owns credentials. The caller must establish Wi-Fi through
    // NetManager first; otherwise leave OTA mode rather than blocking forever
    // on placeholder credentials.
    if (WiFi.status() != WL_CONNECTED) {
        CrabitLink::send(Topics::SysNotify, "OTA_WIFI_REQUIRED");
        current_mode = MODE_SLEEP;
        return;
    }

    MDNS.begin();
    ota.beginOTA(8082);
    CrabitLink::send(Topics::SysNotify, "OTA_READY");
}
#endif

bool start_ui_mode(uint16_t request_id) {
    if (!is_display_active) {
        sendBootDiag(Bw16Diag::Event::UiInitBegin, "ui_init_begin");
        canvas.initHardware(); is_display_active = true;
        sendBootDiag(Bw16Diag::Event::UiOledReady, "ui_oled_ready");
        // Only the UI mode binds the manager to this canvas and input.
        AppManager::init(&canvas, &input);
        sendBootDiag(Bw16Diag::Event::AppManagerReady, "appmgr_ready");
        AppManager::launch(request_id ? new LauncherApp([request_id]() {
            return CrabitLink::send(Topics::SysAck, "UI_RETURN", request_id);
        }) : new LauncherApp());
        sendBootDiag(Bw16Diag::Event::UiLauncherReady, "ui_launcher_ready");
#if CRABIT_BW16_DIAG_HISTORY || CRABIT_BW16_DIAG_LEGACY_UART
        ui_alive_last_ms = millis();
#endif
    }
    return is_display_active;
}

void Task_UART_Worker(void *pvParameters) {
    (void)pvParameters; uint8_t rx_buf[512]; int rx_ptr = 0;
    while (1) {
        while (Serial.available()) {
            uint8_t c = Serial.read();
            BW16_DIAG_COUNT(uart_trace_bytes);
            if (rx_ptr < (int)sizeof(rx_buf)) rx_buf[rx_ptr++] = c;
            if (rx_ptr >= 2) {
                uint16_t payload_len = (uint16_t)rx_buf[0] | ((uint16_t)rx_buf[1] << 8);
                int expected = (int)payload_len + 4;
                if (payload_len < 5 || expected > (int)sizeof(rx_buf)) {
                    BW16_DIAG_COUNT(uart_trace_bad);
                    rx_ptr = 0;
                    continue;
                }
                if (rx_ptr == expected) {
                    uint8_t payload[CrabitWire::PAYLOAD_SIZE]; size_t actual = 0;
                    CrabitWire::Message message;
                    if (CrabitWire::decode_frame(rx_buf, rx_ptr, payload, sizeof(payload), &actual) &&
                        CrabitWire::decode_message(payload, actual, &message)) {
                        BW16_DIAG_COUNT(uart_trace_frames);
                        if (strcmp(message.topic, Topics::AuditPut) == 0) {
                            AuditRelay::receive(message);
                            rx_ptr = 0;
                            continue;
                        }
                        if (strcmp(message.topic, "ack") == 0 ||
                            strncmp(message.topic, Topics::DiagPrefix, 5) == 0 ||
                            strcmp(message.topic, Topics::SysSettings) == 0 ||
                            strcmp(message.topic, Topics::SysSettingsSet) == 0 ||
                            strcmp(message.topic, Topics::SysPrefs) == 0 ||
                            strcmp(message.topic, Topics::SysPrefsSet) == 0 ||
                            strcmp(message.topic, Topics::AuditRead) == 0 ||
                            strcmp(message.topic, Topics::AuditAck) == 0 ||
                            strcmp(message.topic, Topics::AppUsb) == 0 ||
                            strcmp(message.topic, Topics::AppNet) == 0 ||
                            strcmp(message.topic, Topics::AppWeather) == 0 ||
                            strcmp(message.topic, Topics::AppBadusb) == 0) {
                            AmebaServices::enqueueNotification(message);
                        }
                        if (strcmp(message.topic, Topics::SysMode) == 0 && message.request_id &&
                            (strcmp(message.value, "BLE") == 0 || strcmp(message.value, "WIFI") == 0 ||
                             strcmp(message.value, "UI") == 0)) {
                            AmebaServices::enqueueMode(message);
                        } else if (strcmp(message.topic, Topics::SysBwPair) == 0) {
                            AmebaServices::enqueueModePair(message);
                        } else if (strcmp(message.topic, Topics::SysComm) == 0) {
                            RadioSvc::traceCompanionReceived(message.request_id);
                            AmebaServices::enqueueCompanion(message);
                        } else if (strcmp(message.topic, Topics::SysBwPing) == 0 && message.request_id &&
                                   strcmp(message.value, "BLE_UART") == 0) {
                            AmebaServices::enqueueUartProbe(message);
                        }
#if CRABIT_BW16_ENABLE_NETWORK_SYNC
                        else if (strncmp(message.topic, Topics::NetPrefix, 4) == 0) {
                            NetworkSync::enqueue(message);
                        }
#endif
                        else if (!CrabitLink::dispatch(message.topic, message.value, message.request_id))
                            AmebaEventBus::dispatch(message.topic, message.value);
                    } else {
                        BW16_DIAG_COUNT(uart_trace_bad);
                    }
                    rx_ptr = 0;
                }
            }
        }
        vTaskDelay(pdMS_TO_TICKS(1));
    }
}

void main_setup() {
    Serial.begin(460800); boot_time = millis();
#if CRABIT_BW16_MEM_PROBE
    // setup()/loop() run on the Arduino main task ("init"); every NanoUI and
    // App frame shares this stack.
    mem_probe_main_task = xTaskGetCurrentTaskHandle();
#endif
    initModeLed();
#if CRABIT_BW16_DIAG_HISTORY || CRABIT_BW16_DIAG_LEGACY_UART
    boot_diag_last_ms = boot_time;
#endif
    sendBootDiag(Bw16Diag::Event::SetupBegin, "setup_begin");
    HAL_Time::init([]() -> uint32_t { return millis(); }, [](uint32_t ms) { delay(ms); });
    AmebaStore::initRuntimeQueues();
    sendBootDiag(Bw16Diag::Event::HalReady, "hal_ready");
    AmebaServices::init(); input.init();
    sendBootDiag(Bw16Diag::Event::ServicesReady, "services_ready");
    SensorManager::getInstance().registerSensor(&virtual_pat);
#if CRABIT_BW16_MEM_PROBE
    TaskHandle_t uart_task = NULL;
    TaskHandle_t* uart_handle_out = &uart_task;
#else
    TaskHandle_t* const uart_handle_out = NULL;
#endif
    if (xTaskCreate(Task_UART_Worker, "UART_TSK", 1024, NULL, 3, uart_handle_out) == pdPASS) {
        RadioSvc::initTracing();
        sendBootDiag(Bw16Diag::Event::UartReady, "uart_ready");
        // Informational only: STM32's existing delayed START remains valid.
        // No wireless SDK or OLED initialization has happened at this point.
        Bw16Diag::record(Bw16Diag::Event::BootReady);
#if CRABIT_BW16_DIAG_LEGACY_UART
        CrabitLink::send(Topics::DiagRadio, "BOOT_READY");
#endif
    } else {
        sendBootDiag(Bw16Diag::Event::UartFailed, "uart_failed");
    }
#if CRABIT_BW16_MEM_PROBE
    // NULL when creation failed: the stack sample is then reported as "na".
    mem_probe_uart_task = uart_task;
    Bw16Memory::install(
        Bw16Memory::Port{memProbeHeapFree, memProbeHeapMinEver, memProbeTaskStack},
        mem_probe_main_task, mem_probe_uart_task);
#endif
}

#if CRABIT_BW16_UI_FRAME_TRACE
// Verification-only: report a changed OLED frame digest on the existing
// diagnostic topic. Bounded to one line per 200 ms; nothing runs unless the
// SDK build enables the macro, and it never touches mode, power or timing.
static void serviceUiFrameTrace() {
    if (current_mode != MODE_UI || !is_display_active) return;
    const uint32_t now = millis();
    if (now - last_ui_frame_ms < 200) return;
    uint32_t digest = 0;
    if (!canvas.takeFrameDigest(digest)) return;
    char value[24];
    snprintf(value, sizeof(value), "UI_FRAME %08lx", (unsigned long)digest);
    CrabitLink::send(Topics::DiagRadio, value);
    last_ui_frame_ms = now;
}
#endif

void main_loop() {
    AmebaServices::service();
    serviceBootDiag();
    serviceModeLed();
    NetManager::tickWiFi();
    NetManager::tickPairing();
    if (current_mode == MODE_WAITING) {
        // Await an explicit STM32 mode selection, regardless of boot duration.
        // There is no autonomous wireless/UI start or fallback mode switch.
        delay(10);
    }
    if (current_mode == MODE_UI) {
        AuditRelay::tick();
        if (is_display_active) {
            SensorManager::getInstance().tick(millis());
            AppManager::tick();
            if (!AppManager::frameAppActive()) {
                wm.update();
                wm.drawFrame();
            } else {
                delay(16);
            }
#if CRABIT_BW16_UI_FRAME_TRACE
            serviceUiFrameTrace();
#endif
        } else delay(10);
    }
    else if (current_mode == MODE_OTA) {
#if CRABIT_BW16_ENABLE_OTA
        run_ota_mode_tick();
#else
        current_mode = MODE_SLEEP;
#endif
    }
    else delay(10);
#if CRABIT_BW16_MEM_PROBE
    // After this iteration's UI work, so the entry and exit samples include
    // the frame/App allocations just made. All other modes are a no-op.
    serviceMemoryProbe();
#endif
}

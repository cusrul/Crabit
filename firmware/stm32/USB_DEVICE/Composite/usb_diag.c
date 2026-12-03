#include "usb_diag.h"
#include "bw16_usb_bridge_control.h"
#include "stm32_usb_dfu.h"
#if CRABIT_MANAGED_PREFLASH_STOP
#include "preflash_ble_stop.h"
#endif
#if CRABIT_SDK_VERIFY
#include "sdk_runtime_proof.h"
#endif
#if CRABIT_DIAG_HISTORY
#include "companion_history.h"
#endif
#if CRABIT_MSP_PROBE
#include "msp_probe.h"
#endif
#include "usb_keyboard.h"
#include "usbd_cdc_if.h"
#include <stdio.h>
#include <string.h>
#include <stdlib.h>

#if CRABIT_SDK_CDC_INPUT && !CRABIT_DIAG_UI_START
#error "CRABIT_SDK_CDC_INPUT requires CRABIT_DIAG_UI_START"
#endif

/* Read-only identity line. The layout id and build id are the same values the
 * offline verifier pins; the workshop maps them back to a release manifest.
 * Keep this line additive: unknown key=value fields are ignored by older
 * hosts, and the DFU handoff keeps its own version 1 reply. */
#if CRABIT_APP_A7_KV_LAYOUT
#define CRABIT_INFO_SCHEME "a7"
#define CRABIT_INFO_LAYOUT 3
#else
#define CRABIT_INFO_SCHEME "stock"
#define CRABIT_INFO_LAYOUT 1
#endif
#ifdef CRABIT_A7_OFFLINE_BUILD_ID
#define CRABIT_INFO_BUILD CRABIT_A7_OFFLINE_BUILD_ID
#else
#define CRABIT_INFO_BUILD "unknown"
#endif

extern volatile uint8_t bw16_flash_mode;
enum { LINE_SIZE = 64, QUEUE_SIZE = 4 };
static char assembling[LINE_SIZE], queue[QUEUE_SIZE][LINE_SIZE];
static uint8_t used, discarding;
static volatile uint8_t head, tail, count, overflow;
static volatile uint32_t epoch;
/* Only the UI task owns these reply fields. IRQ reset invalidates via epoch. */
static char reply[112];
static uint16_t reply_length;
static uint32_t reply_epoch, reply_started;
/* Which mailbox owns the one pending CDC reply. Reset invalidates via epoch. */
enum { REPLY_TARGET_NONE, REPLY_TARGET_UI_START, REPLY_TARGET_BW16_START,
       REPLY_TARGET_BW16_KEY, REPLY_TARGET_UI_KEY };
static uint8_t reply_target;
#if CRABIT_APP_A7_KV_LAYOUT && CRABIT_STM32_USB_DFU_CONTROL && CRABIT_MANAGED_PREFLASH_STOP
/* A7 update protocol capability. The host scans the image for this exact
 * null-terminated literal. Advertise it only when the A7 layout and the
 * managed DFU handoff it describes are both available. */
static const char a7_protocol_reply_format[] __attribute__((used)) =
    "CRABIT:DFU:PROTOCOL %s 1\n";
#endif
#if CRABIT_DIAG_UI_START
enum { UI_START_EMPTY, UI_START_REPLY, UI_START_READY };
static uint8_t ui_start_state;
static uint32_t ui_start_token, ui_start_at;

uint8_t CrabitUsb_DiagTakeUiStart(uint32_t *token)
{
  uint32_t mask = __get_PRIMASK();
  __disable_irq();
  uint8_t ready = ui_start_state == UI_START_READY && !bw16_flash_mode &&
                  (uint32_t)(HAL_GetTick() - ui_start_at) < 1000U;
  if (ui_start_state == UI_START_READY) ui_start_state = UI_START_EMPTY;
  if (ready) *token = ui_start_token;
  __set_PRIMASK(mask);
  return ready;
}
#endif

#if CRABIT_SDK_CDC_INPUT
enum { BW_IDLE, BW_START_REPLY, BW_START_READY, BW_STARTING, BW_RUNNING };
enum { BW_KEY_EMPTY, BW_KEY_REPLY, BW_KEY_READY };
enum { BW_START_TTL = 1000, BW_SESSION_TTL = 30000, BW_KEY_TTL = 250 };
static uint8_t bw_state, bw_key_state, bw_key;
static uint32_t bw_token, bw_at, bw_key_token, bw_key_at;

/* Callers hold the USB IRQ mask; USB reset also clears both mailboxes. */
static void bw_clear_key(void)
{
  bw_key_state = BW_KEY_EMPTY;
  bw_key = CRABIT_BW16_KEY_NONE;
  bw_key_token = 0;
  bw_key_at = 0;
}

static void bw_clear(void)
{
  if (reply_target == REPLY_TARGET_BW16_START || reply_target == REPLY_TARGET_BW16_KEY) {
    reply_length = 0;
    reply_target = REPLY_TARGET_NONE;
  }
  bw_state = BW_IDLE;
  bw_token = 0;
  bw_at = 0;
  bw_clear_key();
}

static void bw_reap_expired(void)
{
  const uint32_t elapsed = HAL_GetTick() - bw_at;
  if ((bw_state == BW_START_READY && elapsed >= BW_START_TTL) ||
      ((bw_state == BW_STARTING || bw_state == BW_RUNNING) && elapsed >= BW_SESSION_TTL))
    bw_clear();
}

static uint8_t bw_valid(uint32_t token)
{
  return !bw16_flash_mode && token == bw_token &&
         (bw_state == BW_STARTING || bw_state == BW_RUNNING) &&
         (uint32_t)(HAL_GetTick() - bw_at) < BW_SESSION_TTL;
}

uint8_t CrabitUsb_DiagTakeBw16Start(uint32_t *token)
{
  uint32_t mask = __get_PRIMASK();
  __disable_irq();
  uint8_t ready = bw_state == BW_START_READY && !bw16_flash_mode &&
                  (uint32_t)(HAL_GetTick() - bw_at) < BW_START_TTL;
  if (ready) {
    *token = bw_token;
    bw_state = BW_STARTING;
    bw_at = HAL_GetTick();
    bw_clear_key();
  } else if (bw_state == BW_START_READY) bw_clear();
  __set_PRIMASK(mask);
  return ready;
}

uint8_t CrabitUsb_DiagBw16SessionValid(uint32_t token)
{
  uint32_t mask = __get_PRIMASK();
  __disable_irq();
  uint8_t valid = bw_valid(token);
  __set_PRIMASK(mask);
  return valid;
}

void CrabitUsb_DiagBw16Ready(uint32_t token)
{
  uint32_t mask = __get_PRIMASK();
  __disable_irq();
  if (bw_state == BW_STARTING && bw_valid(token)) bw_state = BW_RUNNING;
  __set_PRIMASK(mask);
}

uint8_t CrabitUsb_DiagTakeBw16Key(uint32_t token)
{
  uint32_t mask = __get_PRIMASK();
  __disable_irq();
  uint8_t key = CRABIT_BW16_KEY_NONE;
  if (bw_key_state == BW_KEY_READY && bw_key_token == token) {
    if (bw_state == BW_RUNNING && bw_valid(token) &&
        (uint32_t)(HAL_GetTick() - bw_key_at) < BW_KEY_TTL) key = bw_key;
    bw_clear_key();  /* one-shot: consume even when the TTL has elapsed. */
  }
  __set_PRIMASK(mask);
  return key;
}

void CrabitUsb_DiagEndBw16Session(uint32_t token)
{
  uint32_t mask = __get_PRIMASK();
  __disable_irq();
  if (bw_state != BW_IDLE && token == bw_token) {
    bw_clear();
  }
  __set_PRIMASK(mask);
}

/* STM32 menu session: one bounded slot that only feeds the live UI task. */
enum { UI_SESSION_IDLE, UI_SESSION_ACTIVE };
enum { UI_KEY_EMPTY, UI_KEY_QUEUED, UI_KEY_READY };
static uint8_t ui_session, ui_key_state, ui_key_id;
static uint32_t ui_token, ui_at, ui_key_at;

static void ui_clear_key(void)
{
  ui_key_state = UI_KEY_EMPTY;
  ui_key_id = CRABIT_BW16_KEY_NONE;
  ui_key_at = 0;
}

static void ui_clear(void)
{
  if (reply_target == REPLY_TARGET_UI_KEY) {
    reply_length = 0;
    reply_target = REPLY_TARGET_NONE;
  }
  ui_session = UI_SESSION_IDLE;
  ui_token = 0;
  ui_at = 0;
  ui_clear_key();
}

static uint8_t ui_valid(void)
{
  return !bw16_flash_mode && ui_session == UI_SESSION_ACTIVE &&
         (uint32_t)(HAL_GetTick() - ui_at) < BW_SESSION_TTL;
}

uint8_t CrabitUsb_DiagUiSessionValid(void)
{
  uint32_t mask = __get_PRIMASK();
  __disable_irq();
  uint8_t valid = ui_valid();
  __set_PRIMASK(mask);
  return valid;
}

uint32_t CrabitUsb_DiagUiSessionToken(void) { return ui_token; }

uint8_t CrabitUsb_DiagTakeUiKey(uint8_t *key)
{
  uint32_t mask = __get_PRIMASK();
  __disable_irq();
  uint8_t result = CRABIT_BW16_KEY_NONE;
  if (ui_key_state == UI_KEY_READY) {
    if (ui_valid() && (uint32_t)(HAL_GetTick() - ui_key_at) < BW_KEY_TTL) result = ui_key_id;
    ui_clear_key();  /* one-shot: consume even when the TTL has elapsed. */
  }
  __set_PRIMASK(mask);
  if (key) *key = result;
  return result;
}

void CrabitUsb_DiagEndUiSession(uint32_t token)
{
  uint32_t mask = __get_PRIMASK();
  __disable_irq();
  if (ui_session != UI_SESSION_IDLE && token == ui_token) ui_clear();
  __set_PRIMASK(mask);
}
#endif

void CrabitUsb_DiagReset(void)
{
#if CRABIT_SDK_CDC_INPUT
  bw_clear();
  ui_clear();
#endif
#if CRABIT_DIAG_UI_START
  ui_start_state = UI_START_EMPTY;
#endif
#if CRABIT_STM32_USB_DFU_CONTROL
  CrabitDfu_Cancel();
#endif
#if CRABIT_MANAGED_PREFLASH_STOP
  PreflashBleStop_Cancel();
#endif
#if CRABIT_BW16_USB_BRIDGE_CONTROL
  BW16_UsbBridgeCancelPending();
#endif
  reply_target = REPLY_TARGET_NONE;
  used = discarding = head = tail = count = overflow = 0;
  ++epoch;
}

void CrabitUsb_DiagReceive(const uint8_t *bytes, uint32_t length)
{
  if (bw16_flash_mode) return;
  for (uint32_t i = 0; i < length; ++i) {
    uint8_t byte = bytes[i];
    if (byte == '\n') {
      if (!discarding && used) {
        assembling[used] = '\0';
        if (count < QUEUE_SIZE) {
          memcpy(queue[head], assembling, used + 1U);
          head = (head + 1U) % QUEUE_SIZE;
          ++count;
        } else overflow = 1;
      }
      used = discarding = 0;
    } else if (byte != '\r') {
      if (byte < 32 || byte > 126 || used == LINE_SIZE - 1U) {
        discarding = 1;
        overflow = 1;
      } else if (!discarding) assembling[used++] = (char)byte;
    }
  }
}

static uint8_t valid_nonce(const char *nonce)
{
  if (strlen(nonce) != 8U) return 0;
  for (unsigned i = 0; i < 8U; ++i) {
    char c = nonce[i];
    if (!((c >= '0' && c <= '9') || (c >= 'a' && c <= 'f') ||
          (c >= 'A' && c <= 'F'))) return 0;
  }
  return 1;
}

#if CRABIT_SDK_CDC_INPUT
static uint8_t bw_parse_key(char *suffix)
{
  char *name = strchr(suffix, ':');
  if (name == NULL) return CRABIT_BW16_KEY_NONE;
  *name++ = '\0';
  if (!valid_nonce(suffix) || bw_state != BW_RUNNING ||
      !bw_valid((uint32_t)strtoul(suffix, NULL, 16))) return CRABIT_BW16_KEY_NONE;
  if (!strcmp(name, "UP")) return CRABIT_BW16_KEY_UP;
  if (!strcmp(name, "DOWN")) return CRABIT_BW16_KEY_DOWN;
  if (!strcmp(name, "OK")) return CRABIT_BW16_KEY_OK;
  if (!strcmp(name, "BACK")) return CRABIT_BW16_KEY_BACK;
  return CRABIT_BW16_KEY_NONE;
}
#endif

static void prepare_reply(char *line)
{
  static const char *const states[] = {"IDLE", "RUNNING", "DONE", "FAILED"};
  char *nonce = strchr(line, ' ');
  if (nonce == NULL || !valid_nonce(nonce + 1)) return;
  *nonce++ = '\0';
  reply_target = REPLY_TARGET_NONE;
  int size = 0;
  if (!strcmp(line, "CRABIT:INFO")) {
    /* Read-only: no Flash, no DFU, no companion state is touched. */
    size = snprintf(reply, sizeof(reply),
                    "CRABIT:INFO %s 1 scheme=%s layout=%u build=%s\n",
                    nonce, CRABIT_INFO_SCHEME, (unsigned)CRABIT_INFO_LAYOUT,
                    CRABIT_INFO_BUILD);
    if (size > 0 && (unsigned)size < sizeof(reply)) reply_length = (uint16_t)size;
    return;
  }
#if CRABIT_MANAGED_PREFLASH_STOP
  if (!strcmp(line, "CRABIT:PREFLASH:BLE")) {
    /* Queue one nonce-bound request. The UI task answers after this parser
     * returns, so no companion, power or UI work runs under the IRQ mask. */
    PreflashBleStop_Request(nonce);
    return;
  }
#endif
#if CRABIT_SDK_CDC_INPUT
  if (!strcmp(line, "CRABIT:SDK:BW16")) {
    if (ui_start_state == UI_START_READY &&
        (uint32_t)(HAL_GetTick() - ui_start_at) >= 1000U) ui_start_state = UI_START_EMPTY;
    const char *status = "BUSY";
    if (bw_state == BW_IDLE && ui_start_state == UI_START_EMPTY && !ui_valid()) {
      bw_clear_key();
      bw_token = (uint32_t)strtoul(nonce, NULL, 16);
      bw_state = BW_START_REPLY;
      reply_target = REPLY_TARGET_BW16_START;
      status = "QUEUED";
    }
    size = snprintf(reply, sizeof(reply), "CRABIT:SDK:BW16 %s %s\n", nonce, status);
  } else if (!strncmp(line, "CRABIT:SDK:KEY:", sizeof("CRABIT:SDK:KEY:") - 1U)) {
    uint8_t key = bw_parse_key(line + sizeof("CRABIT:SDK:KEY:") - 1U);
    const char *status = "REJECTED";
    if (key != CRABIT_BW16_KEY_NONE) {
      if (bw_key_state == BW_KEY_READY &&
          (uint32_t)(HAL_GetTick() - bw_key_at) >= BW_KEY_TTL) bw_clear_key();
      status = "BUSY";
      if (bw_key_state == BW_KEY_EMPTY) {
        bw_key = key;
        bw_key_token = bw_token;
        bw_key_state = BW_KEY_REPLY;
        reply_target = REPLY_TARGET_BW16_KEY;
        status = "QUEUED";
      }
    }
    size = snprintf(reply, sizeof(reply), "CRABIT:SDK:KEY %s %s\n", nonce, status);
  } else if (!strcmp(line, "CRABIT:SDK:UI")) {
    /* Starts a bounded STM32 menu session. No App is launched or replaced and
     * the BW16 diag/UI owners must be idle: those paths own the panel. */
    if (ui_start_state == UI_START_READY &&
        (uint32_t)(HAL_GetTick() - ui_start_at) >= 1000U) ui_start_state = UI_START_EMPTY;
    const char *status = "BUSY";
    if ((!ui_session || !ui_valid()) &&
#if CRABIT_DIAG_UI_START
        ui_start_state == UI_START_EMPTY &&
#endif
        bw_state == BW_IDLE) {
      ui_clear_key();
      ui_token = (uint32_t)strtoul(nonce, NULL, 16);
      ui_session = UI_SESSION_ACTIVE;
      ui_at = HAL_GetTick();
      status = "QUEUED";
    }
    size = snprintf(reply, sizeof(reply), "CRABIT:SDK:UI %s %s\n", nonce, status);
  } else if (!strncmp(line, "CRABIT:SDK:UIKEY:", sizeof("CRABIT:SDK:UIKEY:") - 1U)) {
    char *suffix = line + sizeof("CRABIT:SDK:UIKEY:") - 1U;
    char *name = strchr(suffix, ':');
    uint8_t key = CRABIT_BW16_KEY_NONE;
    if (name != NULL) {
      *name++ = '\0';
      if (valid_nonce(suffix) && ui_valid() &&
          (uint32_t)strtoul(suffix, NULL, 16) == ui_token) {
        if (!strcmp(name, "UP")) key = CRABIT_BW16_KEY_UP;
        else if (!strcmp(name, "DOWN")) key = CRABIT_BW16_KEY_DOWN;
        else if (!strcmp(name, "OK")) key = CRABIT_BW16_KEY_OK;
        else if (!strcmp(name, "BACK")) key = CRABIT_BW16_KEY_BACK;
      }
    }
    const char *status = "REJECTED";
    if (key != CRABIT_BW16_KEY_NONE) {
      if (ui_key_state == UI_KEY_READY &&
          (uint32_t)(HAL_GetTick() - ui_key_at) >= BW_KEY_TTL) ui_clear_key();
      status = "BUSY";
      if (ui_key_state == UI_KEY_EMPTY) {
        ui_key_id = key;
        ui_key_state = UI_KEY_QUEUED;
        reply_target = REPLY_TARGET_UI_KEY;
        status = "QUEUED";
      }
    }
    size = snprintf(reply, sizeof(reply), "CRABIT:SDK:UIKEY %s %s\n", nonce, status);
  } else if (!strcmp(line, "CRABIT:SDK:UIEND")) {
    /* Closes one bounded menu session; the token must match the live one. */
    const char *status = "REJECTED";
    if (ui_session == UI_SESSION_ACTIVE &&
        (uint32_t)strtoul(nonce, NULL, 16) == ui_token) {
      ui_clear();
      status = "ENDED";
    }
    size = snprintf(reply, sizeof(reply), "CRABIT:SDK:UIEND %s %s\n", nonce, status);
  }
  if (size > 0 && (unsigned)size < sizeof(reply)) {
    reply_length = (uint16_t)size;
    return;
  }
#endif
#if CRABIT_DIAG_HISTORY
  /* D1:<8-hex cursor> <8-hex nonce>; only reads STM32's local history. */
  if (!strncmp(line, "CRABIT:D1:", 10) && valid_nonce(line + 10)) {
    reply_length = CrabitDiag_Read(reply, sizeof(reply), nonce,
                                  (uint32_t)strtoul(line + 10, NULL, 16));
    return;
  }
#endif
#if CRABIT_DIAG_UI_START
  if (!strcmp(line, "CRABIT:UI:VERIFY")) {
    if (ui_start_state == UI_START_EMPTY
#if CRABIT_SDK_CDC_INPUT
        && bw_state == BW_IDLE && !CrabitUsb_DiagUiSessionValid()
#endif
    ) {
      ui_start_token = (uint32_t)strtoul(nonce, NULL, 16);
      ui_start_state = UI_START_REPLY;
      reply_target = REPLY_TARGET_UI_START;
      size = snprintf(reply, sizeof(reply), "CRABIT:UI:VERIFY %s QUEUED\n", nonce);
    } else {
      size = snprintf(reply, sizeof(reply), "CRABIT:UI:VERIFY %s BUSY\n", nonce);
    }
    if (size > 0 && (unsigned)size < sizeof(reply)) reply_length = (uint16_t)size;
    return;
  }
#endif
#if CRABIT_SDK_VERIFY
  if (!strncmp(line, "CRABIT:SDK:VERIFY:", sizeof("CRABIT:SDK:VERIFY:") - 1U)) {
    /* Queues one bounded UI-task session; no work starts from this line. */
    const char *build = line + sizeof("CRABIT:SDK:VERIFY:") - 1U;
    uint8_t state = strcmp(build, CRABIT_SDK_VERIFY_BUILD_ID) == 0
        ? CrabitSdkVerify_Request((uint32_t)strtoul(nonce, NULL, 16))
        : CRABIT_SDK_VERIFY_UNAVAILABLE;
    size = snprintf(reply, sizeof(reply), "CRABIT:SDK:VERIFY %s %s\n", nonce,
                    state == CRABIT_SDK_VERIFY_QUEUED ? "QUEUED" :
                    state == CRABIT_SDK_VERIFY_BUSY ? "BUSY" : "UNAVAILABLE");
    if (size > 0 && (unsigned)size < sizeof(reply)) reply_length = (uint16_t)size;
    return;
  }
#endif
#if CRABIT_BW16_USB_BRIDGE_CONTROL
  if (!strcmp(line, "CRABIT:BW16:ENTER")) {
    BW16_UsbBridgeRequest(nonce);
    return;
  }
#endif
#if CRABIT_APP_A7_KV_LAYOUT && CRABIT_STM32_USB_DFU_CONTROL && CRABIT_MANAGED_PREFLASH_STOP
  if (!strcmp(line, "CRABIT:DFU:PROTOCOL")) {
    /* Read-only capability: version 1 means this managed A7 handoff exists.
     * The nonce is already validated and echoed by the shared parser. */
    size = snprintf(reply, sizeof(reply), a7_protocol_reply_format, nonce);
    if (size > 0 && (unsigned)size < sizeof(reply)) reply_length = (uint16_t)size;
    return;
  }
#endif
#if CRABIT_STM32_USB_DFU_CONTROL
  if (!strcmp(line, "CRABIT:DFU:ARM")) {
    CrabitDfu_Arm(nonce);
    size = snprintf(reply, sizeof(reply), "CRABIT:DFU:ARMED %s\n", nonce);
    if (size > 0 && (unsigned)size < sizeof(reply)) reply_length = (uint16_t)size;
    return;
  }
  if (!strcmp(line, "CRABIT:DFU:ENTER")) {
    CrabitDfu_Request(nonce);
    return;
  }
#if CRABIT_BENCH_IWDG
  if (!strcmp(line, "CRABIT:DFU:WDT")) {
    CrabitDfu_RequestWdt(nonce);
    return;
  }
  if (!strcmp(line, "CRABIT:DFU:IWDG")) {
    size = snprintf(reply, sizeof(reply), "CRABIT:DFU:IWDG %s %08lx\n",
                    nonce, (unsigned long)CrabitDfu_IwdgMarker());
    if (size > 0 && (unsigned)size < sizeof(reply)) reply_length = (uint16_t)size;
    return;
  }
#endif
  if (!strcmp(line, "CRABIT:DFU:STATUS")) {
    size = snprintf(reply, sizeof(reply), "CRABIT:DFU:STATUS %s %s\n",
                    nonce, CrabitDfu_Status());
    if (size > 0 && (unsigned)size < sizeof(reply)) reply_length = (uint16_t)size;
    return;
  }
#endif
  if (!strcmp(line, "CRABIT:WAKE:GET")) {
    reply_length = CrabitWakeHistory_Read(reply, sizeof(reply), (uint32_t)strtoul(nonce, NULL, 16));
    return;
#if CRABIT_MSP_PROBE
  } else if (!strcmp(line, "CRABIT:MSP:GET")) {
    // Development-only MSP/interrupt stack watermark. Read-only RAM snapshot:
    // no peripheral, clock, power, RTOS or allocation access on this task.
    CrabitMspWatermark wm;
    if (CrabitMspProbe_Sample(&wm) && wm.valid) {
      size = snprintf(reply, sizeof(reply),
                      "CRABIT:MSP %s region=%lu used=%lu free=%lu boot=%lu floor=%s\n",
                      nonce, (unsigned long)wm.region, (unsigned long)wm.used,
                      (unsigned long)wm.free, (unsigned long)wm.boot,
                      wm.heap_limited ? "heap" : "static");
    } else {
      // A build that never painted reports that fact, never a zero reading.
      size = snprintf(reply, sizeof(reply), "CRABIT:MSP %s UNAVAILABLE\n", nonce);
    }
    if (size > 0 && (unsigned)size < sizeof(reply)) reply_length = (uint16_t)size;
    return;
#endif
  } else if (!strcmp(line, "CRABIT:USB:STATUS")) {
    size = snprintf(reply, sizeof(reply),
                    "CRABIT:USB:STATUS %s cdc=1 hid=1 test=%s\n", nonce,
                    states[CrabitUsb_KeyboardStatus()]);
  } else if (!strcmp(line, "CRABIT:USB:ECHO")) {
    size = snprintf(reply, sizeof(reply), "CRABIT:USB:ECHO %s\n", nonce);
  } else if (!strcmp(line, "CRABIT:USB:TYPE")) {
    uint8_t result = CrabitUsb_KeyboardRequest();
    size = snprintf(reply, sizeof(reply), "CRABIT:USB:TYPE %s %s\n", nonce,
                    result == USBD_OK ? "QUEUED" : result == USBD_BUSY ? "BUSY" : "REJECTED");
  }
  if (size > 0 && (unsigned)size < sizeof(reply)) reply_length = (uint16_t)size;
}

void CrabitUsb_DiagTick(void)
{
  char line[LINE_SIZE] = {0};
  uint32_t mask = __get_PRIMASK();
  __disable_irq();
  if (bw16_flash_mode) {
    CrabitUsb_DiagReset();
    reply_length = 0;
    __set_PRIMASK(mask);
    return;
  }
  if (reply_epoch != epoch) reply_length = 0;
  reply_epoch = epoch;
#if CRABIT_SDK_CDC_INPUT
  /* A taken start can expire even when no UI owner mounted the App. Do not
   * transmit a pending key acknowledgement after the session has expired. */
  bw_reap_expired();
  if (ui_session == UI_SESSION_ACTIVE && !ui_valid()) ui_clear();
#endif
  if (!reply_length) {
    if (overflow) {
      overflow = 0;
      memcpy(line, "!OVERFLOW", 10);
    } else if (count) {
      memcpy(line, queue[tail], LINE_SIZE);
      tail = (tail + 1U) % QUEUE_SIZE;
      --count;
    }
  }
  __set_PRIMASK(mask);
  if (line[0]) {
    /* A reset between dequeue and processing must not execute an old TYPE.
     * Bounded formatting only; no waits, RTOS calls or arbitrary user text. */
    mask = __get_PRIMASK();
    __disable_irq();
    if (reply_epoch != epoch || bw16_flash_mode) {
      __set_PRIMASK(mask);
      return;
    }
    if (!strcmp(line, "!OVERFLOW")) {
      reply_target = REPLY_TARGET_NONE;
      strcpy(reply, "CRABIT:USB:ERROR OVERFLOW\n");
      reply_length = (uint16_t)strlen(reply);
    } else prepare_reply(line);
    reply_started = HAL_GetTick();
    __set_PRIMASK(mask);
  }
  mask = __get_PRIMASK();
  __disable_irq();
  if (reply_epoch != epoch || bw16_flash_mode) reply_length = 0;
  if (reply_length) {
    uint8_t result = CDC_Transmit_FS((uint8_t *)reply, reply_length);
    if (result == USBD_OK || (uint32_t)(HAL_GetTick() - reply_started) >= 2000U) {
#if CRABIT_SDK_CDC_INPUT
      if (reply_target == REPLY_TARGET_BW16_START && bw_state == BW_START_REPLY) {
        if (result == USBD_OK) {
          bw_state = BW_START_READY;
          bw_at = HAL_GetTick();
        } else bw_clear();
      }
      if (reply_target == REPLY_TARGET_BW16_KEY && bw_key_state == BW_KEY_REPLY) {
        if (result == USBD_OK) {
          bw_key_state = BW_KEY_READY;  /* TTL starts only after CDC accepts it. */
          bw_key_at = HAL_GetTick();
        } else bw_clear_key();
      }
      if (reply_target == REPLY_TARGET_UI_KEY && ui_key_state == UI_KEY_QUEUED) {
        if (result == USBD_OK) {
          ui_key_state = UI_KEY_READY;  /* TTL starts only after CDC accepts it. */
          ui_key_at = HAL_GetTick();
        } else ui_clear_key();
      }
#endif
#if CRABIT_DIAG_UI_START
      if (reply_target == REPLY_TARGET_UI_START && ui_start_state == UI_START_REPLY) {
        ui_start_state = result == USBD_OK ? UI_START_READY : UI_START_EMPTY;
        ui_start_at = HAL_GetTick();
      }
#endif
      reply_target = REPLY_TARGET_NONE;
      reply_length = 0;
    }
  }
  __set_PRIMASK(mask);
}

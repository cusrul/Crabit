#include "companion_trace.h"
#include "companion_history.h"
#include "topics.h"
#include "main.h"
#include "usb.h"
#include <stdio.h>
#include <string.h>

extern volatile uint8_t bw16_flash_mode;
namespace Crabit { namespace CompanionTrace {
#if CRABIT_DIAG_HISTORY || CRABIT_DIAG_LIVE
namespace {
struct Entry { uint32_t at, a, b; uint16_t session, event; };
#if CRABIT_DIAG_LIVE
constexpr unsigned Capacity = 48;
Entry entries[Capacity];
unsigned head = 0, tail = 0, count = 0;
uint32_t dropped = 0;
char pending[144];
uint16_t pending_size = 0;
uint32_t pending_at = 0;
#endif
const char* const names[] = {
    "START", "LEGACY_STOP", "BOOT_BEGIN", "BOOT_END", "RX_PREPARED", "START_QUEUED",
    "TX_BEGIN", "TX_END", "RX_COUNTS", "FRAME_COUNTS", "PHASE", "POWER_OFF",
    "QUEUE_COUNTS", "MSG_OTHER", "QUEUED", "READY", "CONNECTED", "AUTHENTICATED", "DISCONNECTED",
    "FAILED", "BUSY", "REJECTED", "STOPPED", "PAIR_WAIT", "PAIR_TIMEOUT",
    "BW_SETUP", "BW_HAL", "BW_SERVICES", "BW_APPMGR", "BW_UART_READY", "BW_UART_FAILED",
    "BW_WAITING", "BW_CMD_RX", "BW_START_OWNER", "BW_PREFS_BEGIN", "BW_PREFS_DONE",
    "BW_BLE_INIT_BEGIN", "BW_BLE_INIT_DONE", "BW_PERIPH_BEGIN", "BW_PERIPH_DONE", "BW_TRACE_DROPPED",
    "BW_RX_COUNTS", "BW_BAD_FRAMES", "PROBE_ONLY", "PONG", "PONG_ACCEPTED",
    "RX_EVENT", "RX_DMA", "RX_BYTES", "RX_CLASSES", "UART_ERROR", "RX_EMPTY_IDLE", "MANUAL_BLE_ONLY",
    "BW_CMD_QUEUED", "BW_ATTACH_OWNER", "BW_ATTACH_RAM_READY", "BW_ATTACH_REPLY_BEGIN",
    "BW_ATTACH_REPLY_SENT", "BW_ATTACH_REPLY_FAIL", "ATTACHED", "BW_BLE_ALIVE",
    "BW_CMD_REJECTED", "BW_ATTACH_REJECTED", "BW_ATTACH_RAM_BEGIN_DONE",
    "BW_ATTACH_REPLY_QUEUED", "BW_ATTACH_REPLY_REJECTED",
    "UART_PROBE_QUEUED", "UART_PROBE_PASS", "UART_PROBE_FAILED", "UART_PROBE_TIMEOUT", "PAIR_CANCELLED",
    "TIME_RX", "TIME_QUEUED", "TIME_HANDLED", "TIME_REJECTED", "TIME_APPLIED", "TIME_READBACK", "TIME_RESULT",
    "UI_ENTRY", "UI_STAGE", "UI_HEARTBEAT", "MODE_QUEUED", "MODE_TX_BEGIN", "MODE_TX_END",
    "BLE_STOP_REQUESTED", "BLE_OFF_COMPLETE", "BLE_RESUME_QUEUED",
    "BW_UI_INIT_BEGIN", "BW_UI_OLED_READY", "BW_UI_LAUNCHER_READY", "UI_CLAIM_CONFIRMED",
    "UI_DIAG_REQUEST", "UI_DIAG_CLOSED", "UI_FRAME", "UI_KEY",
    "BW_MEM_HEAP", "BW_MEM_STACK", "BW_MEM_REJECTED"
};
static_assert(sizeof(names) / sizeof(names[0]) == BwMemRejected + 1, "trace names");
struct NameEvent { const char* name; Event event; };

// A9 BW16 memory telemetry. UINT32_MAX is the probe's "not measured" marker: it
// cannot be a real byte count here (the whole BW16 heap is 256000 B and the
// largest task stack is 16384 B), so a measured 0 and an unavailable field stay
// distinguishable on the wire and in every report.
constexpr uint32_t MemNotMeasured = UINT32_MAX;
enum MemRejectReason : uint32_t { MemRejectHeap = 1, MemRejectStack = 2 };
uint16_t mem_rejected_session = 0;
bool mem_rejected_seen = false;

// Strictly decimal-or-"na". Digits are capped at 10 and the accumulated value
// must fit uint32_t, so an overflow or a stray byte can never be reported as a
// byte count.
bool memField(const char*& p, uint32_t& out) {
    if (p[0] == 'n' && p[1] == 'a') { p += 2; out = MemNotMeasured; return true; }
    if (*p < '0' || *p > '9') return false;
    uint32_t value = 0;
    unsigned digits = 0;
    while (*p >= '0' && *p <= '9') {
        if (++digits > 10) return false;
        const uint32_t digit = uint32_t(*p++ - '0');
        if (value > (UINT32_MAX - digit) / 10) return false;
        value = value * 10 + digit;
    }
    if (value == MemNotMeasured) return false;
    out = value;
    return true;
}

// Exactly "<first>,<second>" and nothing else. The value buffer is bounded by
// the wire contract, so this never walks past its terminator.
bool memPair(const char* p, uint32_t& first, uint32_t& second) {
    if (!memField(p, first)) return false;
    if (*p++ != ',') return false;
    if (!memField(p, second)) return false;
    return *p == '\0';
}

// One rejection record per session keeps a broken peer from evicting the
// bounded history ring; a new session restarts the allowance. The caller
// records it so the provenance stays with the peer text that caused it.
bool memRejectionAllowed(uint16_t session) {
    const uint32_t mask = __get_PRIMASK();
    __disable_irq();
    const bool seen = mem_rejected_seen && mem_rejected_session == session;
    if (!seen) { mem_rejected_seen = true; mem_rejected_session = session; }
    __set_PRIMASK(mask);
    return !seen;
}
#if CRABIT_DIAG_HISTORY
struct HistoryEntry { Entry entry; bool remote; };
constexpr uint32_t HistoryCapacity = 32;
HistoryEntry history[HistoryCapacity];
uint32_t history_last = 0;
#endif
}
#if CRABIT_DIAG_HISTORY
static void recordFrom(bool remote, Event event, uint16_t session, uint32_t a, uint32_t b) {
#else
void record(Event event, uint16_t session, uint32_t a, uint32_t b) {
#endif
    if (bw16_flash_mode) return;
    const uint32_t mask = __get_PRIMASK();
    __disable_irq();
#if CRABIT_DIAG_HISTORY
    // Independent of the CDC streaming queue and unaffected when USB is absent.
    const uint32_t tick = HAL_GetTick();
    if (history_last != UINT32_MAX) {
        history[history_last % HistoryCapacity] = {{tick, a, b, session, uint16_t(event)}, remote};
        ++history_last;
    }
#endif
#if CRABIT_DIAG_LIVE
    if (count < Capacity) {
#if CRABIT_DIAG_HISTORY
        entries[head] = {tick, a, b, session, uint16_t(event)};
#else
        entries[head] = {HAL_GetTick(), a, b, session, uint16_t(event)};
#endif
        head = (head + 1) % Capacity; ++count;
    } else ++dropped;
#endif
    __set_PRIMASK(mask);
}
#if CRABIT_DIAG_HISTORY
void record(Event event, uint16_t session, uint32_t a, uint32_t b) {
    recordFrom(false, event, session, a, b);
}
#endif
void message(const char* topic, const char* value, uint16_t session) {
#if CRABIT_DIAG_HISTORY
    const auto record = [](Event event, uint16_t sid, uint32_t a = 0, uint32_t b = 0) {
        recordFrom(true, event, sid, a, b);
    };
#endif
    // Deliberately never log arbitrary payload text or tokens.
    if (strcmp(topic, Topics::SysNotify) == 0 && strcmp(value, "BW16 PONG OK!") == 0) {
        record(ProbePong, session); return;
    }
    const bool boot = strcmp(topic, "boot") == 0;
    const bool radio = strcmp(topic, Topics::DiagRadio) == 0;
    const bool status = strcmp(topic, Topics::SysComm) == 0 || strcmp(topic, Topics::SysBle) == 0;
    if (!boot && !radio && !status) return;
    if (status) {
        static const NameEvent pairing[] = {
            {"PAIR_WAIT:", PairWait}, {"AUTHENTICATED:", Authenticated},
            {"PAIR_TIMEOUT:", PairTimeout}, {"PAIR_CANCELLED:", PairCancelled},
            {"PAIR_REJECTED:", Rejected}
        };
        for (const auto& item : pairing) {
            const size_t length = strlen(item.name);
            if (strncmp(value, item.name, length)) continue;
            uint32_t sequence = 0;
            const char* digit = value + length;
            bool valid = *digit != '\0';
            for (; *digit && valid; ++digit) {
                if (*digit < '0' || *digit > '9' ||
                        sequence > (UINT32_MAX - uint32_t(*digit - '0')) / 10) valid = false;
                else sequence = sequence * 10 + uint32_t(*digit - '0');
            }
            if (valid && sequence) { record(item.event, session, 3, sequence); return; }
        }
    }
    if (radio && strncmp(value, "UART_RX:", 8) == 0) {
        uint32_t counts[3] = {};
        const char* p = value + 8;
        for (unsigned i = 0; i < 3; ++i) {
            if (*p < '0' || *p > '9') return;
            while (*p >= '0' && *p <= '9') {
                const uint32_t digit = uint32_t(*p++ - '0');
                if (counts[i] > (UINT32_MAX - digit) / 10) return;
                counts[i] = counts[i] * 10 + digit;
            }
            if (i < 2) { if (*p++ != ',') return; }
            else if (*p) return;
        }
        record(BwRxCounts, session, counts[0], counts[1]);
        record(BwBadFrames, session, counts[2]); return;
    }
    if (radio && strncmp(value, "UI_FRAME ", 9) == 0) {
        // Bounded 8-hex digest of the flushed BW16 frame; no other text is read.
        uint32_t digest = 0;
        const char* p = value + 9;
        for (unsigned i = 0; i < 8; ++i) {
            const char c = *p++;
            uint32_t nibble;
            if (c >= '0' && c <= '9') nibble = uint32_t(c - '0');
            else if (c >= 'a' && c <= 'f') nibble = uint32_t(c - 'a') + 10u;
            else return;
            digest = (digest << 4) | nibble;
        }
        if (*p != '\0') return;
        record(UiFrame, session, 0, digest); return;
    }
    if (radio && strncmp(value, "MEMH ", 5) == 0) {
        // Bounded A9 heap pair: free, min-ever-free. A malformed line is
        // reported once per session and never falls through with its numbers
        // reinterpreted as another event.
        uint32_t first = 0, second = 0;
        if (memPair(value + 5, first, second)) record(BwMemHeap, session, first, second);
        else if (memRejectionAllowed(session))
            record(BwMemRejected, session, MemRejectHeap);
        return;
    }
    if (radio && strncmp(value, "MEMS ", 5) == 0) {
        // Bounded A9 task stack pair: main, UART_TSK.
        uint32_t first = 0, second = 0;
        if (memPair(value + 5, first, second)) record(BwMemStack, session, first, second);
        else if (memRejectionAllowed(session))
            record(BwMemRejected, session, MemRejectStack);
        return;
    }
    static const NameEvent boot_names[] = {
        {"setup_begin", SetupBegin}, {"hal_ready", HalReady}, {"services_ready", ServicesReady},
        {"appmgr_ready", AppManagerReady}, {"uart_ready", UartReady},
        {"uart_failed", UartFailed}, {"waiting", Waiting},
        {"ui_init_begin", BwUiInitBegin}, {"ui_oled_ready", BwUiOledReady},
        {"ui_launcher_ready", BwUiLauncherReady}
    };
    static const NameEvent radio_names[] = {
        {"CMD_RX", CommandReceived}, {"START_OWNER", StartOwner},
        {"PREFS_BEGIN", PrefsBegin}, {"PREFS_DONE", PrefsDone},
        {"BLE_INIT_BEGIN", BleInitBegin}, {"BLE_INIT_DONE", BleInitDone},
        {"PERIPH_BEGIN", PeripheralBegin}, {"PERIPH_DONE", PeripheralDone}, {"TRACE_DROPPED", BwTraceDropped},
        {"CMD_QUEUED", BwCommandQueued}, {"ATTACH_OWNER", BwAttachOwner},
        {"ATTACH_RAM_READY", BwAttachRamReady}, {"ATTACH_REPLY_BEGIN", BwAttachReplyBegin},
        {"ATTACH_REPLY_SENT", BwAttachReplySent}, {"ATTACH_REPLY_FAIL", BwAttachReplyFail},
        {"CMD_REJECTED", BwCommandRejected}, {"ATTACH_REJECTED", BwAttachRejected},
        {"ATTACH_RAM_BEGIN_DONE", BwAttachRamBeginDone}, {"ATTACH_REPLY_QUEUED", BwAttachReplyQueued},
        {"ATTACH_REPLY_REJECTED", BwAttachReplyRejected}, {"BLE_ALIVE", BwBleAlive}
    };
    static const NameEvent status_names[] = {
        {"QUEUED", Queued}, {"READY", Ready}, {"ADVERTISING", Ready},
        {"CONNECTED", Connected}, {"AUTHENTICATED", Authenticated},
        {"DISCONNECTED", Disconnected}, {"FAILED", Failed}, {"TIMEOUT", Failed},
        {"BUSY", Busy}, {"REJECTED", Rejected}, {"STOPPED", Stopped},
        {"PAIR_TIMEOUT", PairTimeout}, {"PAIR_CANCELLED", PairTimeout}, {"ATTACHED", Attached}
    };
    const NameEvent* table = boot ? boot_names : radio ? radio_names : status_names;
    const unsigned length = boot ? sizeof(boot_names)/sizeof(boot_names[0]) :
        radio ? sizeof(radio_names)/sizeof(radio_names[0]) : sizeof(status_names)/sizeof(status_names[0]);
    for (unsigned i = 0; i < length; ++i) {
        const size_t n = strlen(table[i].name);
        if ((boot && strncmp(value, table[i].name, n) == 0 &&
                (value[n] == ' ' || value[n] == '\0')) ||
            (!boot && strcmp(value, table[i].name) == 0)) {
            record(table[i].event, session, boot ? 1 : radio ? 2 : 3, 0); return;
        }
    }
    record(strncmp(value, "PAIR_WAIT:", 10) == 0 ? PairWait : MessageOther, session);
}
void poll() {
#if CRABIT_DIAG_LIVE
    // The CDC adapter copies accepted bytes to its own buffer. Never wait for
    // host, change USB mode, or interfere with the flash bridge.
    if (bw16_flash_mode) {
        const uint32_t mask = __get_PRIMASK(); __disable_irq();
        head = tail = count = 0; dropped = 0; pending_size = 0;
        __set_PRIMASK(mask); return;
    }
    if (!pending_size) {
        Entry entry{}; bool available = false; uint32_t lost;
        const uint32_t mask = __get_PRIMASK(); __disable_irq();
        lost = dropped;
        if (count) { entry = entries[tail]; tail = (tail + 1) % Capacity; --count; available = true; }
        __set_PRIMASK(mask);
        if (!available) return;
        const int n = snprintf(pending, sizeof(pending),
            "CRABIT:RADIO t=%lu sid=%u ev=%s a=%lu b=%lu lost=%lu\r\n",
            (unsigned long)entry.at, unsigned(entry.session), names[entry.event],
            (unsigned long)entry.a, (unsigned long)entry.b, (unsigned long)lost);
        if (n <= 0 || unsigned(n) >= sizeof(pending)) return;
        pending_size = uint16_t(n); pending_at = HAL_GetTick();
    }
    if (Usb::transmit(reinterpret_cast<const uint8_t*>(pending), pending_size)) pending_size = 0;
    else if (uint32_t(HAL_GetTick() - pending_at) >= 1000) {
        const uint32_t mask = __get_PRIMASK(); __disable_irq(); ++dropped; __set_PRIMASK(mask);
        pending_size = 0;
    }
#endif
}
#else
void record(Event, uint16_t, uint32_t, uint32_t) {}
void message(const char*, const char*, uint16_t) {}
void poll() {}
#endif
} }

#if CRABIT_DIAG_HISTORY
extern "C" uint16_t CrabitDiag_Read(char* out, uint16_t capacity, const char* nonce,
                                    uint32_t cursor) {
    using namespace Crabit::CompanionTrace;
    const uint32_t mask = __get_PRIMASK();
    __disable_irq();
    const uint32_t last = history_last;
    const uint32_t first = last > HistoryCapacity ? last - HistoryCapacity + 1 : 1;
    uint32_t seq = 0;
    HistoryEntry item{};
    if (!bw16_flash_mode && cursor < last) {
        seq = cursor + 1 < first ? first : cursor + 1;
        item = history[(seq - 1) % HistoryCapacity];
    }
    __set_PRIMASK(mask);
    int n;
    if (seq) {
        const Entry& e = item.entry;
        n = snprintf(out, capacity, "CRABIT:D1 %s %lu %c %lu %u %s %lu %lu\n", nonce,
                     (unsigned long)seq, item.remote ? 'B' : 'S', (unsigned long)e.at,
                     unsigned(e.session), names[e.event], (unsigned long)e.a, (unsigned long)e.b);
    } else {
        n = snprintf(out, capacity, "CRABIT:D1 %s %s %lu\n", nonce,
                     cursor > last ? "RESET" : "END", (unsigned long)last);
    }
    return n > 0 && n < capacity ? uint16_t(n) : 0;
}
#endif

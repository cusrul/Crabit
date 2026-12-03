#include "stm32_usb_dfu.h"

#include <cstring>

#if CRABIT_BENCH_IWDG
#include "bench_iwdg.h"
#endif

#include "app_real/components/bw16_power_state.h"
#include "flash_store.h"
#include "main.h"
#include "uart_owner.h"
#include "usb.h"
#include "usb_keyboard.h"

#ifndef STM32L432xx
#error STM32 ROM DFU handoff is specific to STM32L432
#endif

namespace {
constexpr uint32_t kRomBase = 0x1FFF0000u;  // STM32L4 system bootloader, ST AN2606.
constexpr uint32_t kRomEnd = 0x1FFF7000u;
constexpr uint32_t kTicket = 0xD4F1B007u;
constexpr uint32_t kArmMs = 5000;  // Host waits at most 2 s for the ARM reply.
struct ResetRequest { uint32_t magic, inverse; };
__attribute__((section(".crabit_reset_request"))) volatile ResetRequest reset_request;

// These fields are only accessed with IRQs masked. USB reset cancels the
// request, including while the UI is checking I2C/Flash ownership.
char armed_nonce[8];
bool armed, pending;
#if CRABIT_BENCH_IWDG
bool pending_wdt;
#endif
uint32_t armed_at, generation;
enum class Status : uint8_t {
    Idle, Armed, Queued, Checking, Canceled, NotArmed, Expired, NonceMismatch,
    Usb, Uart, Keyboard, Ameba, Ble, Bw16Power, Store, FlashUnlocked, FlashBusy
};
Status last_status;

bool armFresh() {
    return HAL_GetTick() - armed_at < kArmMs;
}

Status usbGate() {
    if (!Usb::configured()) return Status::Usb;
    if (!UartOwner_Normal()) return Status::Uart;
    if (CrabitUsb_KeyboardBusy()) return Status::Keyboard;
    return Status::Checking;
}

Status ownershipGate() {
    const Status status = usbGate();
    if (status != Status::Checking) return status;
    if (Crabit::amebaTransitionActive()) return Status::Ameba;
    if (Crabit::CompanionBle::hardwareActive() || Crabit::CompanionBle::hardwareTransitioning())
        return Status::Ble;
    if (Crabit::Bw16Power::availability() != Crabit::Bw16Power::Availability::Off)
        return Status::Bw16Power;
    return FlashStore::tryHoldForReset() ? Status::Checking : Status::Store;
}

// Called with the FlashStore mutex held and IRQs masked. GO from ROM is not
// a peripheral reset: an idle controller can be left write-enabled. Lock
// only an unarmed controller, then verify the same invariant before reset.
Status secureFlashForReset() {
    constexpr uint32_t operations = FLASH_CR_PG | FLASH_CR_PER | FLASH_CR_MER1 |
                                    FLASH_CR_STRT | FLASH_CR_OPTSTRT | FLASH_CR_FSTPG |
                                    FLASH_CR_OBL_LAUNCH;
    const uint32_t control = FLASH->CR;
    if ((FLASH->SR & FLASH_SR_BSY) || (control & operations))
        return Status::FlashBusy;
    if (!(control & FLASH_CR_LOCK))
        FLASH->CR = control | FLASH_CR_LOCK;
    if (!(FLASH->CR & FLASH_CR_LOCK))
        return Status::FlashUnlocked;
    return (FLASH->SR & FLASH_SR_BSY) ? Status::FlashBusy : Status::Checking;
}

__attribute__((naked, noreturn)) void branchToRom(uint32_t, uint32_t) {
    asm volatile("msr msp, r0\n"
                 "dsb\n"
                 "isb\n"
                 "cpsie i\n"
                 "bx r1\n");
}
}

extern "C" void CrabitDfu_EarlyBoot() {
    const bool requested = __HAL_RCC_GET_FLAG(RCC_FLAG_SFTRST) &&
                           reset_request.magic == kTicket && reset_request.inverse == ~kTicket;
    reset_request.magic = 0;
    reset_request.inverse = 0;
    if (!requested)
        return;

    const auto* vectors = reinterpret_cast<const volatile uint32_t*>(kRomBase);
    const uint32_t sp = vectors[0], pc = vectors[1];
    const bool stack_ok = ((sp > 0x20000000u && sp <= 0x20010000u) ||
                           (sp > 0x10000000u && sp <= 0x10004000u)) && !(sp & 7u);
    if (!stack_ok || !(pc & 1u) || pc < kRomBase || pc >= kRomEnd)
        return;  // Unknown ROM vector: continue ordinary application startup.

    __disable_irq();
    __HAL_RCC_SYSCFG_CLK_ENABLE();
    __HAL_SYSCFG_REMAPMEMORY_SYSTEMFLASH();
    SCB->VTOR = kRomBase;
    branchToRom(sp, pc);
}

extern "C" void CrabitDfu_Cancel() {
    const uint32_t mask = __get_PRIMASK();
    __disable_irq();
    if (armed || pending || last_status == Status::Checking)
        last_status = Status::Canceled;
    armed = pending = false;
#if CRABIT_BENCH_IWDG
    pending_wdt = false;
#endif
    ++generation;
    __set_PRIMASK(mask);
}

extern "C" void CrabitDfu_Arm(const char* nonce) {
    CrabitDfu_Cancel();
    std::memcpy(armed_nonce, nonce, sizeof(armed_nonce));
    armed_at = HAL_GetTick();
    armed = true;
    last_status = Status::Armed;
}

extern "C" void CrabitDfu_Request(const char* nonce) {
    if (pending)
        return;  // A queued one-shot request cannot be undone by a repeated line.
    if (!armed || !armFresh() || std::memcmp(armed_nonce, nonce, sizeof(armed_nonce)) != 0) {
        const Status refusal = !armed ? Status::NotArmed
                               : !armFresh() ? Status::Expired : Status::NonceMismatch;
        CrabitDfu_Cancel();
        last_status = refusal;
        return;
    }
    armed = false;
    pending = true;
    last_status = Status::Queued;
}

#if CRABIT_BENCH_IWDG
extern "C" void CrabitDfu_RequestWdt(const char* nonce) {
    // Same one-shot nonce and freshness contract as ENTER, but no reset ticket
    // and no direct reset. The UI owner commits it only after the shared USB,
    // ownership and Flash gates pass, then halts so the IWDG must reset.
    if (pending)
        return;
    if (!armed || !armFresh() || std::memcmp(armed_nonce, nonce, sizeof(armed_nonce)) != 0) {
        const Status refusal = !armed ? Status::NotArmed
                               : !armFresh() ? Status::Expired : Status::NonceMismatch;
        CrabitDfu_Cancel();
        last_status = refusal;
        return;
    }
    armed = false;
    pending = true;
    pending_wdt = true;
    last_status = Status::Queued;
}
#endif

extern "C" const char* CrabitDfu_Status() {
    static constexpr const char* names[] = {
        "idle", "armed", "queued", "checking", "canceled", "not_armed", "expired",
        "nonce_mismatch", "usb_not_configured", "uart_busy", "keyboard_busy",
        "ameba_transition", "ble_busy", "bw16_not_off", "flash_store_busy",
        "flash_unlocked", "flash_busy"
    };
    static_assert(sizeof(names) / sizeof(*names) == static_cast<unsigned>(Status::FlashBusy) + 1);
    return names[static_cast<unsigned>(last_status)];
}

#if CRABIT_BENCH_IWDG
extern "C" uint32_t CrabitDfu_IwdgMarker() {
    // The resident boot stage writes RECOVERY_MARKER | RecIwdg (0x52454313)
    // into BKP3R before entering ROM DFU. Read it without changing it so the
    // host can compare a pre-test value with the post-reset value.
    __HAL_RCC_PWR_CLK_ENABLE();
    __HAL_RCC_RTCAPB_CLK_ENABLE();
    const bool was_enabled = (PWR->CR1 & PWR_CR1_DBP) != 0u;
    HAL_PWR_EnableBkUpAccess();
    const uint32_t marker = RTC->BKP3R;
    if (!was_enabled)
        HAL_PWR_DisableBkUpAccess();
    return marker;
}
#endif

extern "C" void CrabitDfu_Poll() {
    // UI-task only: BW16 power and session transitions are serialized by the
    // caller's I2C lock. Keep the final commit atomic with USB reset/CDC state.
    __disable_irq();
    const uint32_t request_generation = generation;
    const bool requested = pending && armFresh();
#if CRABIT_BENCH_IWDG
    const bool wdt = pending_wdt;
    pending_wdt = false;
#endif
    if (pending) last_status = requested ? Status::Checking : Status::Expired;
    pending = false;  // One attempt, even when a resource is busy.
    __enable_irq();

    if (!requested)
        return;

    const Status status = ownershipGate();
    __disable_irq();
    if (generation == request_generation) {
        last_status = status;
        if (status == Status::Checking) {
            last_status = armFresh() ? usbGate() : Status::Expired;
            if (last_status == Status::Checking)
                last_status = secureFlashForReset();
            if (last_status == Status::Checking) {
#if CRABIT_BENCH_IWDG
                if (wdt) {
                    // No ticket and no direct reset. Disconnect USB first so
                    // the host can observe both interfaces absent, start the
                    // software IWDG, then halt progress without feeding it.
                    // IRQs already masked; FlashStore hold and FLASH lock stay.
                    __HAL_RCC_CLEAR_RESET_FLAGS();
                    reset_request.magic = 0;
                    reset_request.inverse = 0;
                    USB->BCDR &= static_cast<uint16_t>(~USB_BCDR_DPPU);
                    __DSB();
                    (void)BenchIwdg::start();
                    for (;;) {
                        __NOP();
                    }
                }
#endif
                __HAL_RCC_CLEAR_RESET_FLAGS();
                reset_request.inverse = ~kTicket;
                reset_request.magic = kTicket;
                USB->BCDR &= static_cast<uint16_t>(~USB_BCDR_DPPU);
                __DSB();
                NVIC_SystemReset();
            }
        }
    }
    __enable_irq();
    if (status == Status::Checking)
        FlashStore::releaseResetHold();
}

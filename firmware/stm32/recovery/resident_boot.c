/*
 * Minimal resident boot stage for the single-USB development recovery layout.
 *
 * It owns [0x08000000, 0x08004000). On every reset it validates the commit
 * record and the application, then jumps to the application or to the STM32
 * ROM DFU. It never writes Flash, enables USB or starts a watchdog. A valid
 * application is never rewritten by this stage.
 *
 * This is development-only. It is not part of the product build and must not
 * be programmed until the one-time layout migration is explicitly authorized.
 */
#include "boot_record.h"

#include "stm32l4xx.h"

#define ROM_DFU_BASE 0x1FFF0000u
#define ROM_DFU_END 0x1FFF7000u
#define RECOVERY_MARKER 0x52454300u /* "REC" */
#define FAULT_MAGIC 0x43524200u     /* kept in sync with health.cpp */

enum {
    RecRecord = 0x10,
    RecCrc = 0x11,
    RecWwdg = 0x12,
    RecIwdg = 0x13,
};

static void crc_begin(void) {
    RCC->AHB1ENR |= RCC_AHB1ENR_CRCEN;
    (void)RCC->AHB1ENR;
    CRC->CR = CRC_CR_RESET;
}

static void crc_feed(uint32_t word) {
    /* The CRC unit shifts each 32-bit word MSB-first. Byte-swap so the CRC
       covers the bytes in memory order, matching the host tool. */
    CRC->DR = __REV(word);
}

static uint32_t crc_record(const CrabitBootRecord* record) {
    crc_begin();
    const volatile uint32_t* words = (const volatile uint32_t*)record;
    for (uint32_t i = 0; i < CRABIT_BOOT_CRC_WORDS; ++i) {
        crc_feed(words[i]);
    }
    return CRC->DR;
}

static uint32_t crc_application(uint32_t bytes) {
    crc_begin();
    const volatile uint32_t* words = (const volatile uint32_t*)CRABIT_APP_BASE;
    const uint32_t whole = bytes / 4u;
    for (uint32_t i = 0; i < whole; ++i) {
        crc_feed(words[i]);
    }
    const uint32_t remainder = bytes & 3u;
    if (remainder != 0u) {
        uint32_t last = 0xFFFFFFFFu;
        const volatile uint8_t* tail = (const volatile uint8_t*)(CRABIT_APP_BASE + whole * 4u);
        last = (last & 0xFFFFFF00u) | tail[0];
        if (remainder > 1u) last = (last & 0xFFFF0000u) | ((uint32_t)tail[1] << 8);
        if (remainder > 2u) last = (last & 0xFF000000u) | ((uint32_t)tail[2] << 16);
        crc_feed(last);
    }
    return CRC->DR;
}

static void load_record(CrabitBootRecord* record) {
    const volatile uint32_t* source = (const volatile uint32_t*)CRABIT_COMMIT_BASE;
    uint32_t* target = (uint32_t*)record;
    for (uint32_t i = 0; i < CRABIT_BOOT_RECORD_WORDS; ++i) {
        target[i] = source[i];
    }
}

static int stack_plausible(uint32_t msp) {
    return (msp & 7u) == 0u &&
           ((msp > 0x20000000u && msp <= 0x20010000u) ||
            (msp > 0x10000000u && msp <= 0x10004000u));
}

static int record_plausible(const CrabitBootRecord* record) {
    if (record->magic != CRABIT_BOOT_MAGIC || record->version != CRABIT_BOOT_VERSION ||
        (record->flags & CRABIT_BOOT_FLAG_VALID) == 0u ||
        record->record_crc != crc_record(record)) {
        return 0;
    }
    if (record->app_bytes < 8u || record->app_bytes > CRABIT_APP_END - CRABIT_APP_BASE) {
        return 0;
    }
    if (!stack_plausible(record->initial_msp)) return 0;
    const uint32_t reset = record->reset_vector;
    if ((reset & 1u) == 0u) return 0;
    const uint32_t entry = reset & ~1u;
    if (entry < CRABIT_APP_BASE + 8u || entry > CRABIT_APP_BASE + record->app_bytes - 2u) return 0;
    const volatile uint32_t* vectors = (const volatile uint32_t*)CRABIT_APP_BASE;
    return vectors[0] == record->initial_msp && vectors[1] == record->reset_vector;
}

static uint32_t recovery_reason(const CrabitBootRecord* record) {
    RCC->APB1ENR1 |= RCC_APB1ENR1_PWREN | RCC_APB1ENR1_RTCAPBEN;
    (void)RCC->APB1ENR1;
    PWR->CR1 |= PWR_CR1_DBP;
    (void)PWR->CR1;

    const uint32_t saved = RTC->BKP1R;
    if ((saved & 0xFFFFFF00u) == FAULT_MAGIC) {
        RTC->BKP1R = 0u;
        if ((saved & 0xFFu) != 0u) {
            RTC->BKP3R = RECOVERY_MARKER | (saved & 0xFFu);
            RCC->CSR |= RCC_CSR_RMVF;
            (void)RCC->CSR;
            return (saved & 0xFFu);
        }
    }
    if ((RCC->CSR & RCC_CSR_WWDGRSTF) != 0u) {
        RTC->BKP3R = RECOVERY_MARKER | RecWwdg;
        RCC->CSR |= RCC_CSR_RMVF;
        (void)RCC->CSR;
        return RecWwdg;
    }
    if ((RCC->CSR & RCC_CSR_IWDGRSTF) != 0u) {
        RTC->BKP3R = RECOVERY_MARKER | RecIwdg;
        RCC->CSR |= RCC_CSR_RMVF;
        (void)RCC->CSR;
        return RecIwdg;
    }
    if (!record_plausible(record)) {
        RTC->BKP3R = RECOVERY_MARKER | RecRecord;
        return RecRecord;
    }
    if (crc_application(record->app_bytes) != record->app_crc) {
        RTC->BKP3R = RECOVERY_MARKER | RecCrc;
        return RecCrc;
    }
    return 0u;
}

static void jump_to(uint32_t vtor, uint32_t msp, uint32_t reset) __attribute__((noreturn));
static void jump_to(uint32_t vtor, uint32_t msp, uint32_t reset) {
    __disable_irq();
    for (uint32_t i = 0; i < 8u; ++i) {
        NVIC->ICER[i] = 0xFFFFFFFFu;
        NVIC->ICPR[i] = 0xFFFFFFFFu;
    }
    SysTick->CTRL = 0u;
    SysTick->LOAD = 0u;
    SysTick->VAL = 0u;
    SCB->VTOR = vtor;
    __DSB();
    __ISB();
    __set_MSP(msp);
    ((void (*)(void))reset)();
    for (;;) {
    }
}

static void enter_rom_dfu(void) __attribute__((noreturn));
static void enter_rom_dfu(void) {
    RCC->APB2ENR |= RCC_APB2ENR_SYSCFGEN;
    (void)RCC->APB2ENR;
    SYSCFG->MEMRMP = SYSCFG_MEMRMP_MEM_MODE_0;
    const volatile uint32_t* vectors = (const volatile uint32_t*)ROM_DFU_BASE;
    const uint32_t msp = vectors[0];
    const uint32_t reset = vectors[1];
    if (stack_plausible(msp) && (reset & 1u) != 0u && reset >= ROM_DFU_BASE &&
        reset < ROM_DFU_END) {
        jump_to(ROM_DFU_BASE, msp, reset);
    }
    for (;;) {
        __WFI();
    }
}

int main(void) {
    CrabitBootRecord record;
    load_record(&record);
    if (recovery_reason(&record) == 0u) {
        jump_to(CRABIT_APP_BASE, record.initial_msp, record.reset_vector);
    }
    enter_rom_dfu();
}

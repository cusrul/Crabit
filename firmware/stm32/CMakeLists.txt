cmake_minimum_required(VERSION 3.22)

# ==========================================================
# 1. 基础配置与工具链
# ==========================================================
if(NOT CMAKE_BUILD_TYPE)
    set(CMAKE_BUILD_TYPE "MinSizeRel")
endif()

set(CMAKE_PROJECT_NAME crabit_st)
option(CRABIT_FLASH_LAYOUT_TRIAL "Build a split-Flash ELF for offline validation only" OFF)
option(CRABIT_APP_OFFSET_LAYOUT "Offline-only: link the application at the proposed 0x08004800 recovery partition" OFF)
option(CRABIT_APP_A7_KV_LAYOUT "Offline-only: link the A7 three-page draft (216 KiB App, identity page 117, KV 118-119)" OFF)
option(CRABIT_APP_KV_ADAPTER_PROBE "Offline-only: link the SDK KV API and FlashStore adapter into the A7 layout" OFF)
option(CRABIT_A7_SDK_UPDATE "Emit the SDK update marker for an enrolled A7 device" OFF)
option(CRABIT_A7_PRODUCT_UPDATE "Build an enrolled A7 update without an SDK App" OFF)
set(CRABIT_A7_OFFLINE_ROLE "" CACHE STRING
    "Offline-only A7 artifact role: update or rollback (requires the A7 layout)")
set(CRABIT_A7_OFFLINE_BUILD_ID "" CACHE STRING
    "Offline-only A7 artifact identity: exactly 32 lowercase hex characters")
if(CRABIT_APP_KV_ADAPTER_PROBE AND NOT CRABIT_APP_A7_KV_LAYOUT)
    message(FATAL_ERROR "CRABIT_APP_KV_ADAPTER_PROBE requires the offline A7 three-page layout")
endif()
if(CRABIT_APP_A7_KV_LAYOUT)
    if(NOT CRABIT_APP_OFFSET_LAYOUT OR CRABIT_FLASH_LAYOUT_TRIAL)
        message(FATAL_ERROR "CRABIT_APP_A7_KV_LAYOUT requires only CRABIT_APP_OFFSET_LAYOUT")
    endif()
    if(NOT CRABIT_A7_OFFLINE_ROLE MATCHES "^(update|rollback)$")
        message(FATAL_ERROR
            "CRABIT_A7_OFFLINE_ROLE must be exactly 'update' or 'rollback'")
    endif()
    string(LENGTH "${CRABIT_A7_OFFLINE_BUILD_ID}" _a7_build_id_length)
    if(NOT _a7_build_id_length EQUAL 32 OR
       NOT CRABIT_A7_OFFLINE_BUILD_ID MATCHES "^[0-9a-f]+$")
        message(FATAL_ERROR
            "CRABIT_A7_OFFLINE_BUILD_ID must be exactly 32 lowercase hex characters")
    endif()
endif()

# 必须在 project() 之前引入 STM32 工具链
include("cmake/gcc-arm-none-eabi.cmake")

# 声明项目并启用 C, C++, 汇编
project(${CMAKE_PROJECT_NAME} C CXX ASM)
message("✅ Build type: " ${CMAKE_BUILD_TYPE})

# ==========================================================
# 🚨 2. 核心修复：全局强制注入“极限瘦身”指令！
# 必须放在 add_subdirectory 之前，确保 NanoUI 静态库也能吃到优化！
# ==========================================================
# C++ 极致瘦身：尺寸优化、LTO、禁用异常、禁用 RTTI、禁用线程安全静态变量
set(CMAKE_CXX_FLAGS "${CMAKE_CXX_FLAGS} -Os -flto -finput-charset=UTF-8 -fexec-charset=UTF-8 -fno-exceptions -fno-rtti -fno-threadsafe-statics -fno-use-cxa-atexit")
# C 极致瘦身：尺寸优化、LTO
set(CMAKE_C_FLAGS "${CMAKE_C_FLAGS} -Os -flto")

# 🚨 【决战修复点】链接器瘦身：加入 -Wl,-u,vTaskSwitchContext 防止 FreeRTOS 汇编函数被 LTO 误杀！
set(CMAKE_EXE_LINKER_FLAGS "${CMAKE_EXE_LINKER_FLAGS} -Os -flto -Wl,--gc-sections -Wl,-u,vTaskSwitchContext")
if(CRABIT_APP_OFFSET_LAYOUT)
    # The ARM toolchain default max-page-size (64 KiB) would round the first
    # PT_LOAD down to Flash base. Keep segment congruence at the 2 KiB page so
    # the loaded image starts exactly at ORIGIN(APP) in the offset linker script.
    set(CMAKE_EXE_LINKER_FLAGS "${CMAKE_EXE_LINKER_FLAGS} -Wl,-z,max-page-size=0x800")
endif()

# ==========================================================
# 3. 语言标准设置
# ==========================================================
set(CMAKE_C_STANDARD 11)
set(CMAKE_C_STANDARD_REQUIRED ON)
set(CMAKE_C_EXTENSIONS ON)

# NanoUI 必须使用 C++17 标准
set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS ON)

set(CMAKE_EXPORT_COMPILE_COMMANDS TRUE)

# ==========================================================
# 4. 创建目标与引入子模块
# ==========================================================
add_executable(${CMAKE_PROJECT_NAME})
set_property(TARGET ${CMAKE_PROJECT_NAME} APPEND PROPERTY LINK_DEPENDS "${CRABIT_STM32_LINKER_SCRIPT}")
if(CRABIT_FLASH_LAYOUT_TRIAL)
    set_target_properties(${CMAKE_PROJECT_NAME} PROPERTIES OUTPUT_NAME crabit_st_layout_trial)
elseif(CRABIT_APP_A7_KV_LAYOUT)
    set_target_properties(${CMAKE_PROJECT_NAME} PROPERTIES
        OUTPUT_NAME "crabit_st_a7_${CRABIT_A7_OFFLINE_ROLE}")
elseif(CRABIT_APP_OFFSET_LAYOUT)
    # Clearly non-stock artifact name: this ELF is an offline layout proof only.
    set_target_properties(${CMAKE_PROJECT_NAME} PROPERTIES OUTPUT_NAME crabit_st_app_offset)
endif()
if(CRABIT_APP_OFFSET_LAYOUT)
    # The HAL only relocates the vector table when USER_VECT_TAB_ADDRESS is
    # defined. The offset must match ORIGIN(APP) in stm32l432kc_app_offset.ld
    # and stay a multiple of 0x200 as required by SCB->VTOR.
    target_compile_definitions(${CMAKE_PROJECT_NAME} PRIVATE
        USER_VECT_TAB_ADDRESS=1
        VECT_TAB_OFFSET=0x00004800U)
endif()
set(CRABIT_SDK_APP_DIR "" CACHE PATH
    "Absolute path to a Crabit SDK v0.1 app folder (app.json + app.h); empty keeps the default firmware")
# Development-only SDK App runtime proof. A non-empty identity is the switch:
# the CLI generates 32 lowercase hex characters per artifact and its recovery
# build embeds the same string in the ELF. Empty keeps every normal build free
# of the diagnostic command and its state.
set(CRABIT_SDK_VERIFY_BUILD_ID "" CACHE STRING
    "Development only: 32 lowercase hex build identity for the SDK App runtime proof; empty disables it")
if(CRABIT_SDK_VERIFY_BUILD_ID)
    string(LENGTH "${CRABIT_SDK_VERIFY_BUILD_ID}" _sdk_verify_id_length)
    if(NOT _sdk_verify_id_length EQUAL 32 OR
       NOT CRABIT_SDK_VERIFY_BUILD_ID MATCHES "^[0-9a-f]+$")
        message(FATAL_ERROR
            "CRABIT_SDK_VERIFY_BUILD_ID must be exactly 32 lowercase hex characters: '${CRABIT_SDK_VERIFY_BUILD_ID}'")
    endif()
endif()
if(CRABIT_SDK_VERIFY_BUILD_ID AND NOT CRABIT_SDK_APP_DIR)
    message(FATAL_ERROR "CRABIT_SDK_VERIFY_BUILD_ID requires CRABIT_SDK_APP_DIR")
endif()
if(CRABIT_APP_KV_ADAPTER_PROBE AND NOT CRABIT_SDK_APP_DIR)
    message(FATAL_ERROR "CRABIT_APP_KV_ADAPTER_PROBE requires a validated SDK App")
endif()
option(CRABIT_QMI_RUN_PROBE "Awake-only QMI WoM/physical EXTI diagnostic root" OFF)
option(CRABIT_DIAG_HISTORY "Expose bounded RAM diagnostic history over USB CDC" OFF)
if(CRABIT_DIAG_HISTORY)
    target_compile_definitions(${CMAKE_PROJECT_NAME} PRIVATE CRABIT_DIAG_HISTORY=1)
endif()
option(CRABIT_DIAG_UI_START "Development only: USB request to launch the existing BW16 UI app" OFF)
if(CRABIT_DIAG_UI_START)
    if(NOT CRABIT_DIAG_HISTORY)
        message(FATAL_ERROR "CRABIT_DIAG_UI_START requires CRABIT_DIAG_HISTORY")
    endif()
    if(CRABIT_QMI_RUN_PROBE)
        message(FATAL_ERROR "CRABIT_DIAG_UI_START requires the normal clock root")
    endif()
    target_compile_definitions(${CMAKE_PROJECT_NAME} PRIVATE CRABIT_DIAG_UI_START=1)
endif()
option(CRABIT_DIAG_LIVE "Stream legacy CRABIT:RADIO lines over USB CDC" OFF)
if(CRABIT_DIAG_LIVE)
    target_compile_definitions(${CMAKE_PROJECT_NAME} PRIVATE CRABIT_DIAG_LIVE=1)
endif()
option(CRABIT_DIAG_TEXT "Development only: enable ASCII USB CDC text logs" OFF)
if(CRABIT_DIAG_TEXT)
    target_compile_definitions(${CMAKE_PROJECT_NAME} PRIVATE CRABIT_DIAG_TEXT=1)
endif()
option(CRABIT_UI_ALLOC_DIAG "Diagnostic UI pool failure screen; reset required after failure" OFF)
option(CRABIT_BW16_USB_BRIDGE_CONTROL "Development only: allow explicit USB control of the BW16 flash bridge" OFF)
option(CRABIT_STM32_USB_DFU_CONTROL "Development only: allow local USB entry into STM32 ROM DFU" OFF)
option(CRABIT_BENCH_IWDG "Development bench only: explicit one-shot IWDG test fault" OFF)
# Development-only SDK A9 measurement: paint the unused MSP region after the
# protected DFU early-boot decision and answer one read-only CDC query with the
# cumulative MSP/interrupt stack watermark. Off in every ordinary image; it
# changes no peripheral, clock, power, STOP2 or USB behavior, but it does add a
# bounded paint loop before HAL_Init(), so it is never enabled for release
# firmware.
option(CRABIT_MSP_PROBE "Development only: measure the STM32 MSP/interrupt stack watermark" OFF)
if(CRABIT_MSP_PROBE)
    if(NOT CRABIT_BW16_USB_BRIDGE_CONTROL)
        message(FATAL_ERROR
            "CRABIT_MSP_PROBE requires the normal-mode CDC build (CRABIT_BW16_USB_BRIDGE_CONTROL) "
            "so the host can prove it is not talking to the flash bridge")
    endif()
    target_sources(${CMAKE_PROJECT_NAME} PRIVATE Core/Src/msp_probe.c)
    target_compile_definitions(${CMAKE_PROJECT_NAME} PRIVATE CRABIT_MSP_PROBE=1)
    message(STATUS "Crabit STM32 MSP probe: enabled (development only)")
endif()
if(CRABIT_STM32_USB_DFU_CONTROL)
    if(CRABIT_FLASH_LAYOUT_TRIAL)
        message(FATAL_ERROR "STM32 USB DFU control requires the normal Flash layout")
    endif()
    # With CRABIT_APP_OFFSET_LAYOUT the application ticket is consumed by the
    # resident boot stage: the app resets, the resident validates and starts the
    # app again, and the app's early boot enters ROM DFU. The app is never
    # flashed alone; the offset layout is offline-only until migration.
    target_sources(${CMAKE_PROJECT_NAME} PRIVATE Core/Src/stm32_usb_dfu.cpp)
    target_compile_definitions(${CMAKE_PROJECT_NAME} PRIVATE CRABIT_STM32_USB_DFU_CONTROL=1)
    if(CRABIT_BENCH_IWDG)
        target_compile_definitions(${CMAKE_PROJECT_NAME} PRIVATE CRABIT_BENCH_IWDG=1)
    endif()
endif()
if(CRABIT_BW16_USB_BRIDGE_CONTROL)
    target_compile_definitions(${CMAKE_PROJECT_NAME} PRIVATE CRABIT_BW16_USB_BRIDGE_CONTROL=1)
    target_sources(${CMAKE_PROJECT_NAME} PRIVATE Core/Src/bw16_usb_bridge_control.cpp)
endif()
option(CRABIT_MANAGED_PREFLASH_STOP "Development only: normal-owner USB request for an explicit pre-flash companion BLE stop" OFF)
if(CRABIT_MANAGED_PREFLASH_STOP)
    # The host tools use the existing CDC BREAK reply before sending a stop
    # request. The firmware checks current ownership separately in the UI task.
    if(NOT CRABIT_BW16_USB_BRIDGE_CONTROL)
        message(FATAL_ERROR
            "CRABIT_MANAGED_PREFLASH_STOP requires the normal-mode CDC build "
            "(CRABIT_BW16_USB_BRIDGE_CONTROL) for the host's normal-owner proof")
    endif()
    target_sources(${CMAKE_PROJECT_NAME} PRIVATE Core/Src/preflash_ble_stop.cpp)
    target_compile_definitions(${CMAKE_PROJECT_NAME} PRIVATE CRABIT_MANAGED_PREFLASH_STOP=1)
    message(STATUS "Crabit managed pre-flash BLE stop: enabled (development only)")
endif()
if(CRABIT_UI_ALLOC_DIAG)
    target_compile_definitions(${CMAKE_PROJECT_NAME} PRIVATE CRABIT_UI_ALLOC_DIAG=1)
endif()
if(CRABIT_QMI_RUN_PROBE)
    target_compile_definitions(${CMAKE_PROJECT_NAME} PRIVATE CRABIT_QMI_RUN_PROBE=1)
endif()
option(CRABIT_COMPANION_UART_PROBE_ONLY "Diagnostic PING instead of BLE START; no BLE autostart" OFF)
if(CRABIT_COMPANION_UART_PROBE_ONLY)
    target_compile_definitions(${CMAKE_PROJECT_NAME} PRIVATE CRABIT_COMPANION_UART_PROBE_ONLY=1)
endif()
option(CRABIT_COMPANION_SKIP_LEGACY_AUTOSTART "Diagnostic explicit-start only; preserve saved BLE preference" OFF)
if(CRABIT_COMPANION_SKIP_LEGACY_AUTOSTART)
    target_compile_definitions(${CMAKE_PROJECT_NAME} PRIVATE CRABIT_COMPANION_SKIP_LEGACY_AUTOSTART=1)
endif()
option(CRABIT_DIAG_SKIP_ATTACH "Legacy no-op: ordinary BLE mode no longer sends ATTACH" OFF)
if(CRABIT_DIAG_SKIP_ATTACH)
    target_compile_definitions(${CMAKE_PROJECT_NAME} PRIVATE CRABIT_DIAG_SKIP_ATTACH=1)
endif()
option(CRABIT_DEBUG_STAY_AWAKE "Debug only: inhibit automatic screen-off and deep sleep" OFF)
if(CRABIT_DEBUG_STAY_AWAKE)
    target_compile_definitions(${CMAKE_PROJECT_NAME} PRIVATE CRABIT_DEBUG_STAY_AWAKE=1)
endif()
option(CRABIT_POWER_SCREEN_ONLY "Conservative screen-off only: keep DC1 at 3.3V and inhibit STOP2" ON)
if(CRABIT_POWER_SCREEN_ONLY)
    target_compile_definitions(${CMAKE_PROJECT_NAME} PRIVATE CRABIT_POWER_SCREEN_ONLY=1)
else()
    target_compile_definitions(${CMAKE_PROJECT_NAME} PRIVATE CRABIT_POWER_SCREEN_ONLY=0)
endif()
option(CRABIT_SDK_CDC_INPUT "Development bench only: logical keys for a bounded BW16 UI session" OFF)
if(CRABIT_SDK_CDC_INPUT)
    if(NOT CRABIT_DIAG_UI_START OR NOT CRABIT_APP_OFFSET_LAYOUT OR NOT CRABIT_POWER_SCREEN_ONLY)
        message(FATAL_ERROR "CRABIT_SDK_CDC_INPUT requires AppOffsetBench diagnostic settings")
    endif()
    target_compile_definitions(${CMAKE_PROJECT_NAME} PRIVATE CRABIT_SDK_CDC_INPUT=1)
endif()

# 此时引入子目录，它们会自动继承上面的全局优化指令！
add_subdirectory(cmake/stm32cubemx)
add_subdirectory(Core/NanoUI)

# ==========================================================
# 5. 配置源文件与链接库
# ==========================================================
target_sources(${CMAKE_PROJECT_NAME} PRIVATE
    Core/Src/nanoui_port.cpp
    Core/Src/app_services.cpp  # NanoUI 硬件桥接文件
    Core/Src/comms_link.cpp
    Core/Src/flash_store.cpp
    Core/Src/health.cpp
    Core/Src/usb.cpp
    Core/Src/startup.cpp
    product/board/board.cpp
    product/services/settings/settings_service.cpp
    product/services/audio/game_tone_service.cpp
    product/services/link/link_queue.cpp
    product/features/audit/audit_service.cpp
    product/services/diagnostics/diagnostic_service.cpp
    Core/Src/i2c_bus.cpp
    Core/Src/sensor_task.cpp
    Core/Src/display.cpp
    Core/Src/uart_task.cpp
    product/features/companion/companion_ble.cpp
    product/features/network/network_weather.cpp
    product/services/diagnostics/companion_trace.cpp
    Core/Src/app_bw16_flash.cpp
    Core/Src/axp2101.c
)

target_link_libraries(${CMAKE_PROJECT_NAME} PRIVATE
    stm32cubemx      # 链接 CubeMX 底层库
    nanoui_core      # 链接 NanoUI 核心静态库
)

target_include_directories(${CMAKE_PROJECT_NAME} PRIVATE
    ${CMAKE_CURRENT_SOURCE_DIR}/../shared
    ${CMAKE_CURRENT_SOURCE_DIR}/product/board
    ${CMAKE_CURRENT_SOURCE_DIR}/product/features/companion
    ${CMAKE_CURRENT_SOURCE_DIR}/product/services/link
    ${CMAKE_CURRENT_SOURCE_DIR}/product/services/settings
    ${CMAKE_CURRENT_SOURCE_DIR}/product/services/audio
    ${CMAKE_CURRENT_SOURCE_DIR}/product/services/diagnostics
    ${CMAKE_CURRENT_SOURCE_DIR}/product/features/audit
    ${CMAKE_CURRENT_SOURCE_DIR}/product/features/network
)

# Offline A7 three-page draft. These sources add only the KV contract and a
# data-only role/build identity; no boot, clock, power, USB or NMI path changes.
if(CRABIT_APP_A7_KV_LAYOUT)
    target_sources(${CMAKE_PROJECT_NAME} PRIVATE
        Core/Src/a7_offline_identity.c
        Core/Src/app_kv_snapshot.c
    )
    target_compile_definitions(${CMAKE_PROJECT_NAME} PRIVATE
        CRABIT_APP_A7_KV_LAYOUT=1
        CRABIT_A7_OFFLINE_ROLE="${CRABIT_A7_OFFLINE_ROLE}"
        CRABIT_A7_OFFLINE_BUILD_ID="${CRABIT_A7_OFFLINE_BUILD_ID}"
    )
    if(NOT CRABIT_APP_KV_ADAPTER_PROBE)
        # The rollback image links the same KV contract but never calls a
        # writer. Keep the functions so the offline pair check can prove the
        # identical format is present, not merely reserved. The role and build
        # ID are data-only and retained for offline artifact inspection.
        target_link_options(${CMAKE_PROJECT_NAME} PRIVATE
            -Wl,-u,app_kv_get -Wl,-u,app_kv_put
            -Wl,-u,crabit_a7_offline_role
            -Wl,-u,crabit_a7_offline_build_id
            -Wl,-u,crabit_a7_offline_layout_version)
    endif()
    message(STATUS
        "Crabit A7 offline layout: ${CRABIT_A7_OFFLINE_ROLE} ${CRABIT_A7_OFFLINE_BUILD_ID}")
endif()

if(CRABIT_A7_SDK_UPDATE OR CRABIT_A7_PRODUCT_UPDATE)
    if(NOT CRABIT_APP_A7_KV_LAYOUT OR
        NOT CRABIT_A7_OFFLINE_ROLE STREQUAL "update" OR
        CRABIT_A7_FAULT_BENCH OR CRABIT_A7_RESET_BENCH OR CRABIT_BENCH_IWDG OR
        CRABIT_MSP_PROBE OR CRABIT_QMI_RUN_PROBE)
        message(FATAL_ERROR "A7 update requires the non-fault A7 update layout")
    endif()
    if(CRABIT_A7_PRODUCT_UPDATE)
        if(CRABIT_A7_SDK_UPDATE OR CRABIT_SDK_APP_DIR OR CRABIT_APP_KV_ADAPTER_PROBE OR
            CRABIT_SDK_VERIFY_BUILD_ID OR NOT CRABIT_STM32_USB_DFU_CONTROL OR
            NOT CRABIT_BW16_USB_BRIDGE_CONTROL OR NOT CRABIT_DIAG_UI_START)
            message(FATAL_ERROR "A7 product update requires the normal UI and update controls without an SDK App")
        endif()
        target_compile_definitions(${CMAKE_PROJECT_NAME} PRIVATE CRABIT_A7_PRODUCT_UPDATE=1)
    elseif(NOT CRABIT_APP_KV_ADAPTER_PROBE OR
        NOT CRABIT_SDK_VERIFY_BUILD_ID STREQUAL CRABIT_A7_OFFLINE_BUILD_ID)
        message(FATAL_ERROR "A7 SDK update requires the A7 adapter and matching runtime build identity")
    endif()
    target_compile_definitions(${CMAKE_PROJECT_NAME} PRIVATE CRABIT_A7_SDK_UPDATE=1)
    target_link_options(${CMAKE_PROJECT_NAME} PRIVATE -Wl,-u,crabit_a7_sdk_update)
endif()

# Development bench only: an explicit USB request starts a software IWDG and
# halts the UI owner so the watchdog, not a direct reset, restarts the MCU.
# The option is absent from every production/default configuration. Screen-only
# is mandatory because STOP2 would suspend the RTOS progress being supervised.
if(CRABIT_BENCH_IWDG)
    if(NOT CRABIT_POWER_SCREEN_ONLY)
        message(FATAL_ERROR "CRABIT_BENCH_IWDG requires CRABIT_POWER_SCREEN_ONLY (no STOP2)")
    endif()
    if(NOT CRABIT_STM32_USB_DFU_CONTROL)
        message(FATAL_ERROR "CRABIT_BENCH_IWDG requires CRABIT_STM32_USB_DFU_CONTROL")
    endif()
    if(NOT CRABIT_APP_OFFSET_LAYOUT)
        message(FATAL_ERROR "CRABIT_BENCH_IWDG requires the resident recovery application layout")
    endif()
    if(NOT CRABIT_BW16_USB_BRIDGE_CONTROL)
        message(FATAL_ERROR "CRABIT_BENCH_IWDG requires CDC normal-mode proof")
    endif()
    target_sources(${CMAKE_PROJECT_NAME} PRIVATE Core/Src/bench_iwdg.cpp)
endif()

# Optional Crabit App SDK v0.1 source app.  The default build is unchanged when
# this cache path is empty; no SDK header or definition is added in that case.
if(CRABIT_SDK_APP_DIR)
    include("${CMAKE_CURRENT_SOURCE_DIR}/../../sdk/cmake/CrabitSdkApp.cmake")
    crabit_sdk_load_app("${CRABIT_SDK_APP_DIR}" TARGET stm32-watch)
    set(_sdk "${CMAKE_CURRENT_SOURCE_DIR}/../../sdk")
    configure_file("${_sdk}/internal/app_entry.cpp.in" crabit_sdk_app_entry.cpp @ONLY)
    target_include_directories(${CMAKE_PROJECT_NAME} PRIVATE
        "${_sdk}/include" "${_sdk}/internal")
    # Read-only SDK sensor API adapter.  It only copies the existing snapshot;
    # no default-build source or hardware path changes when the option is empty.
    # The phone adapter likewise only copies the typed companion-link view and
    # the committed phone forecast; it adds no radio or power behavior.
    target_sources(${CMAKE_PROJECT_NAME} PRIVATE
        "${CMAKE_CURRENT_BINARY_DIR}/crabit_sdk_app_entry.cpp"
        product/services/sdk/sdk_sensor_adapter.cpp
        product/services/sdk/sdk_phone_adapter.cpp)
    target_compile_definitions(${CMAKE_PROJECT_NAME} PRIVATE CRABIT_SDK_APP=1)
    message(STATUS "Crabit SDK app: ${CRABIT_SDK_APP_ID} (${CRABIT_SDK_APP_DIR})")

    # Offline A7 only: expose the KV contract through the SDK storage API.
    # The adapter reads/writes pages 118-119 and nothing else. It is not part
    # of any deployment path; the v3 descriptor is rejected by every writer.
    if(CRABIT_APP_KV_ADAPTER_PROBE)
        target_sources(${CMAKE_PROJECT_NAME} PRIVATE
            product/services/sdk/sdk_storage_adapter.cpp)
        target_compile_definitions(${CMAKE_PROJECT_NAME} PRIVATE
            CRABIT_SDK_KV_ADAPTER_PROBE=1
            CRABIT_SDK_APP_ID="${CRABIT_SDK_APP_ID}")
        target_link_options(${CMAKE_PROJECT_NAME} PRIVATE
            -Wl,-u,crabit_sdk_kv_load -Wl,-u,crabit_sdk_kv_save)
        message(STATUS "Crabit A7 KV adapter: pages 118-119, offline only")
    endif()

    # Development-only runtime proof for that one App. It is not part of the
    # public SDK: the identity must name this artifact and the build must be the
    # reachable development bench, where a host can drive CDC in normal mode.
    if(CRABIT_SDK_VERIFY_BUILD_ID)
        if(NOT CRABIT_APP_OFFSET_LAYOUT)
            message(FATAL_ERROR
                "CRABIT_SDK_VERIFY_BUILD_ID requires the migration application layout (CRABIT_APP_OFFSET_LAYOUT)")
        endif()
        if(NOT CRABIT_BW16_USB_BRIDGE_CONTROL)
            message(FATAL_ERROR
                "CRABIT_SDK_VERIFY_BUILD_ID requires the normal-mode CDC build (CRABIT_BW16_USB_BRIDGE_CONTROL)")
        endif()
        if(NOT CRABIT_DIAG_UI_START)
            message(FATAL_ERROR "CRABIT_SDK_VERIFY_BUILD_ID requires existing diagnostic screen preparation")
        endif()
        if(CRABIT_QMI_RUN_PROBE)
            message(FATAL_ERROR "CRABIT_SDK_VERIFY_BUILD_ID requires the normal UI root")
        endif()
        target_sources(${CMAKE_PROJECT_NAME} PRIVATE
            product/services/sdk/sdk_runtime_proof.cpp
            product/services/sdk/sdk_runtime_proof_stm32.cpp)
        target_include_directories(${CMAKE_PROJECT_NAME} PRIVATE
            ${CMAKE_CURRENT_SOURCE_DIR}/product/services/sdk)
        target_compile_definitions(${CMAKE_PROJECT_NAME} PRIVATE
            CRABIT_SDK_VERIFY=1
            CRABIT_SDK_APP_ID="${CRABIT_SDK_APP_ID}"
            CRABIT_SDK_VERIFY_BUILD_ID="${CRABIT_SDK_VERIFY_BUILD_ID}")
        message(STATUS "Crabit SDK runtime proof: ${CRABIT_SDK_VERIFY_BUILD_ID}")
    endif()
endif()

target_compile_definitions(${CMAKE_PROJECT_NAME} PRIVATE
    # 自定义宏加在这里
)

target_link_directories(${CMAKE_PROJECT_NAME} PRIVATE
    # 自定义库目录加在这里
)

# ==========================================================
# 6. 现代 CMake LTO 开启方式 (可选保险)
# ==========================================================
include(CheckIPOSupported)
check_ipo_supported(RESULT ipo_supported)
if(ipo_supported)
    set(CMAKE_INTERPROCEDURAL_OPTIMIZATION TRUE)
    message("✅ LTO/IPO 极致瘦身已确认开启！")
endif()

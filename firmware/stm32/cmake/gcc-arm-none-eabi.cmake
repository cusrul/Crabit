set(CMAKE_SYSTEM_NAME               Generic)
set(CMAKE_SYSTEM_PROCESSOR          arm)

set(CMAKE_C_COMPILER_FORCED TRUE)
set(CMAKE_CXX_COMPILER_FORCED TRUE)
set(CMAKE_C_COMPILER_ID GNU)
set(CMAKE_CXX_COMPILER_ID GNU)

# Some default GCC settings
# arm-none-eabi- must be part of path environment
set(TOOLCHAIN_PREFIX                arm-none-eabi-)

set(CMAKE_C_COMPILER                ${TOOLCHAIN_PREFIX}gcc)
set(CMAKE_ASM_COMPILER              ${CMAKE_C_COMPILER})
set(CMAKE_CXX_COMPILER              ${TOOLCHAIN_PREFIX}g++)
set(CMAKE_LINKER                    ${TOOLCHAIN_PREFIX}g++)
set(CMAKE_OBJCOPY                   ${TOOLCHAIN_PREFIX}objcopy)
set(CMAKE_SIZE                      ${TOOLCHAIN_PREFIX}size)

set(CMAKE_EXECUTABLE_SUFFIX_ASM     ".elf")
set(CMAKE_EXECUTABLE_SUFFIX_C       ".elf")
set(CMAKE_EXECUTABLE_SUFFIX_CXX     ".elf")

set(CMAKE_TRY_COMPILE_TARGET_TYPE STATIC_LIBRARY)

# MCU specific flags
set(TARGET_FLAGS "-mcpu=cortex-m4 -mfpu=fpv4-sp-d16 -mfloat-abi=hard ")

set(CMAKE_C_FLAGS "${CMAKE_C_FLAGS} ${TARGET_FLAGS}")
set(CMAKE_C_FLAGS "${CMAKE_C_FLAGS} -Wall -Wextra -Wpedantic -fdata-sections -ffunction-sections")
if(CMAKE_BUILD_TYPE MATCHES Debug)
    set(CMAKE_C_FLAGS "${CMAKE_C_FLAGS} -O0 -g3")
endif()
if(CMAKE_BUILD_TYPE MATCHES Release)
    set(CMAKE_C_FLAGS "${CMAKE_C_FLAGS} -Os -g0")
endif()

set(CMAKE_ASM_FLAGS "${CMAKE_C_FLAGS} -x assembler-with-cpp -MMD -MP")
set(CMAKE_CXX_FLAGS "${CMAKE_C_FLAGS} -fno-rtti -fno-exceptions -fno-threadsafe-statics")

set(CMAKE_C_LINK_FLAGS "${TARGET_FLAGS}")
if(CRABIT_FLASH_LAYOUT_TRIAL AND CRABIT_APP_OFFSET_LAYOUT)
    message(FATAL_ERROR "CRABIT_FLASH_LAYOUT_TRIAL and CRABIT_APP_OFFSET_LAYOUT are mutually exclusive")
elseif(CRABIT_APP_A7_KV_LAYOUT)
    if(NOT CRABIT_APP_OFFSET_LAYOUT OR CRABIT_FLASH_LAYOUT_TRIAL)
        message(FATAL_ERROR "CRABIT_APP_A7_KV_LAYOUT requires only the offset layout")
    endif()
    set(CRABIT_STM32_LINKER_SCRIPT "${CMAKE_CURRENT_LIST_DIR}/stm32l432kc_app_a7_kv.ld")
elseif(CRABIT_APP_OFFSET_LAYOUT)
    set(CRABIT_STM32_LINKER_SCRIPT "${CMAKE_CURRENT_LIST_DIR}/stm32l432kc_app_offset.ld")
elseif(CRABIT_FLASH_LAYOUT_TRIAL)
    set(CRABIT_STM32_LINKER_SCRIPT "${CMAKE_CURRENT_LIST_DIR}/stm32l432kc_layout_trial.ld")
else()
    set(CRABIT_STM32_LINKER_SCRIPT "${CMAKE_CURRENT_LIST_DIR}/../STM32L432KBUx_FLASH.ld")
endif()
cmake_path(NORMAL_PATH CRABIT_STM32_LINKER_SCRIPT)
set(CMAKE_C_LINK_FLAGS "${CMAKE_C_LINK_FLAGS} -T \"${CRABIT_STM32_LINKER_SCRIPT}\"")
set(CMAKE_C_LINK_FLAGS "${CMAKE_C_LINK_FLAGS} --specs=nano.specs")
set(CMAKE_C_LINK_FLAGS "${CMAKE_C_LINK_FLAGS} -Wl,-Map=${CMAKE_PROJECT_NAME}.map -Wl,--gc-sections")
set(CMAKE_C_LINK_FLAGS "${CMAKE_C_LINK_FLAGS} -Wl,--start-group -lc -lm -Wl,--end-group")
set(CMAKE_C_LINK_FLAGS "${CMAKE_C_LINK_FLAGS} -Wl,--print-memory-usage")

set(CMAKE_CXX_LINK_FLAGS "${CMAKE_C_LINK_FLAGS} -Wl,--start-group -lstdc++ -lsupc++ -Wl,--end-group")

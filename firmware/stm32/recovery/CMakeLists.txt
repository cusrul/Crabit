cmake_minimum_required(VERSION 3.22)

# Standalone resident boot stage for the offline recovery proposal.
# Build with: cmake -S firmware/stm32/recovery -B build/resident -G Ninja
set(CMAKE_TOOLCHAIN_FILE "${CMAKE_CURRENT_LIST_DIR}/toolchain.cmake")
project(crabit_resident C ASM)

add_executable(crabit_resident
    resident_boot.c
    ../Core/Src/system_stm32l4xx.c
    ../startup_stm32l432xx.s
)

target_include_directories(crabit_resident PRIVATE
    ${CMAKE_CURRENT_LIST_DIR}
    ${CMAKE_CURRENT_LIST_DIR}/../Drivers/CMSIS/Device/ST/STM32L4xx/Include
    ${CMAKE_CURRENT_LIST_DIR}/../Drivers/CMSIS/Include
)
target_compile_definitions(crabit_resident PRIVATE STM32L432xx)

add_custom_command(TARGET crabit_resident POST_BUILD
    COMMAND ${CMAKE_OBJCOPY} -O binary
            $<TARGET_FILE:crabit_resident>
            ${CMAKE_CURRENT_BINARY_DIR}/crabit_resident.bin
    COMMAND ${CMAKE_SIZE} $<TARGET_FILE:crabit_resident>
)

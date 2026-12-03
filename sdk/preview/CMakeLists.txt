cmake_minimum_required(VERSION 3.22)
project(crabit_sdk_preview LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

# Resolve dependencies from the source tree, not from the current build dir.
get_filename_component(CRABIT_ROOT "${CMAKE_CURRENT_SOURCE_DIR}/../.." ABSOLUTE)
set(CRABIT_SDK_ROOT "${CRABIT_ROOT}/sdk")
set(NANOUI_ROOT "${CRABIT_ROOT}/libraries/NanoUI")
set(CRABIT_NANOUI_ROOT "${CRABIT_ROOT}/firmware/stm32/Core/NanoUI")

if(NOT EXISTS "${CRABIT_ROOT}/README.md" OR NOT EXISTS "${NANOUI_ROOT}/src/NanoUI.h")
    message(FATAL_ERROR "Unable to locate the Crabit repository from ${CMAKE_CURRENT_SOURCE_DIR}")
endif()

include("${CRABIT_SDK_ROOT}/cmake/CrabitSdkApp.cmake")

# The CLI passes an absolute app directory.  The bundled timer app is the
# default so a developer can build the preview before writing a manifest.
set(CRABIT_SDK_APP_DIR "${CRABIT_SDK_ROOT}/examples/timer" CACHE PATH
    "Absolute path to a Crabit SDK app folder")
crabit_sdk_load_app("${CRABIT_SDK_APP_DIR}" PREVIEW)
message(STATUS "Crabit SDK app: ${CRABIT_SDK_APP_ID} (${CRABIT_SDK_APP_DIR})")

set(NANOUI_BUILD_TESTS OFF CACHE BOOL "" FORCE)
set(NANOUI_BUILD_EXPERIMENTAL_TESTS OFF CACHE BOOL "" FORCE)
set(NANOUI_DYNAMIC_STORAGE OFF CACHE BOOL "" FORCE)
add_subdirectory("${NANOUI_ROOT}" "${CMAKE_CURRENT_BINARY_DIR}/nanoui-framework")

# The host port uses the same NanoUI widget core and the same generated font
# data as the STM32 product.  ASCII uses the built-in 5x7 font in both builds.
add_library(crabit_sdk_host STATIC
    "${CRABIT_NANOUI_ROOT}/src/font_engine.cpp"
    "${CRABIT_NANOUI_ROOT}/assets/generated/desktop/nanoui_assets.cpp"
    "${CMAKE_CURRENT_SOURCE_DIR}/phone_host.cpp"
    "${CMAKE_CURRENT_SOURCE_DIR}/sensors_host.cpp")
target_link_libraries(crabit_sdk_host PUBLIC NanoUI::core)
if(CRABIT_SDK_APP_DIR STREQUAL "${CRABIT_SDK_ROOT}/workshop/stm32-face")
    target_include_directories(crabit_sdk_host BEFORE PUBLIC
        "${CRABIT_SDK_ROOT}/workshop/stm32-face/host"
        "${CRABIT_ROOT}/firmware/shared")
endif()
target_include_directories(crabit_sdk_host BEFORE PUBLIC
    "${CRABIT_SDK_ROOT}/include"
    "${CRABIT_NANOUI_ROOT}/assets/generated/desktop"
    "${CRABIT_NANOUI_ROOT}/include"
    "${CRABIT_NANOUI_ROOT}"
    "${CMAKE_CURRENT_SOURCE_DIR}")
target_compile_definitions(crabit_sdk_host PUBLIC
    NANOUI_SIMULATOR=1)

configure_file("${CRABIT_SDK_ROOT}/internal/app_entry.cpp.in" crabit_sdk_app_entry.cpp @ONLY)
add_library(crabit_sdk_selected_app STATIC "${CMAKE_CURRENT_BINARY_DIR}/crabit_sdk_app_entry.cpp")
target_include_directories(crabit_sdk_selected_app PUBLIC "${CRABIT_SDK_ROOT}/internal")
target_compile_definitions(crabit_sdk_selected_app PUBLIC
    CRABIT_SDK_APP_ID="${CRABIT_SDK_APP_ID}")
target_link_libraries(crabit_sdk_selected_app PUBLIC crabit_sdk_host)

add_executable(crabit_sdk_preview main.cpp)
target_link_libraries(crabit_sdk_preview PRIVATE crabit_sdk_selected_app)
target_compile_definitions(crabit_sdk_preview PRIVATE
    CRABIT_SDK_APP_ID="${CRABIT_SDK_APP_ID}")
if(WIN32)
    target_link_libraries(crabit_sdk_preview PRIVATE user32 gdi32)
endif()
if(MSVC)
    target_compile_options(crabit_sdk_preview PRIVATE /utf-8)
    target_compile_options(crabit_sdk_selected_app PRIVATE /utf-8)
    target_compile_definitions(crabit_sdk_preview PRIVATE _CRT_SECURE_NO_WARNINGS)
    target_compile_definitions(crabit_sdk_selected_app PRIVATE _CRT_SECURE_NO_WARNINGS)
endif()

include(CTest)
if(BUILD_TESTING)
    add_executable(crabit_sdk_contract_tests
        "${CMAKE_CURRENT_SOURCE_DIR}/../tests/portable_tests.cpp")
    target_link_libraries(crabit_sdk_contract_tests PRIVATE crabit_sdk_selected_app)
    add_executable(crabit_timer_model_tests
        "${CMAKE_CURRENT_SOURCE_DIR}/../tests/timer_model_tests.cpp")
    target_link_libraries(crabit_timer_model_tests PRIVATE crabit_sdk_host)
    add_executable(crabit_sensor_model_tests
        "${CMAKE_CURRENT_SOURCE_DIR}/../tests/sensor_model_tests.cpp")
    target_link_libraries(crabit_sensor_model_tests PRIVATE crabit_sdk_host)
    add_executable(crabit_stm_sensor_adapter_tests
        "${CRABIT_SDK_ROOT}/tests/stm_sensor_adapter_tests.cpp"
        "${CRABIT_ROOT}/firmware/stm32/product/services/sdk/sdk_sensor_adapter.cpp")
    target_include_directories(crabit_stm_sensor_adapter_tests PRIVATE
        "${CRABIT_ROOT}/firmware/stm32/Core/Inc")
    target_link_libraries(crabit_stm_sensor_adapter_tests PRIVATE crabit_sdk_host)
    add_executable(crabit_dashboard_app_tests
        "${CMAKE_CURRENT_SOURCE_DIR}/../tests/dashboard_app_tests.cpp")
    target_link_libraries(crabit_dashboard_app_tests PRIVATE crabit_sdk_host)
    # The public review export intentionally omits the offline A7 fixture.
    set(A7_KV_APP_TEST "${CRABIT_SDK_ROOT}/tests/a7_kv_app_tests.cpp")
    if(EXISTS "${A7_KV_APP_TEST}")
        add_executable(crabit_a7_kv_app_tests "${A7_KV_APP_TEST}")
        target_compile_definitions(crabit_a7_kv_app_tests PRIVATE CRABIT_SDK_KV_ADAPTER_PROBE=1)
        target_link_libraries(crabit_a7_kv_app_tests PRIVATE crabit_sdk_host)
        if(MSVC)
            target_compile_options(crabit_a7_kv_app_tests PRIVATE /utf-8)
            target_compile_definitions(crabit_a7_kv_app_tests PRIVATE _CRT_SECURE_NO_WARNINGS)
        endif()
        add_test(NAME crabit_a7_kv_app_tests COMMAND crabit_a7_kv_app_tests)
    endif()
    add_executable(crabit_reflex_model_tests
        "${CMAKE_CURRENT_SOURCE_DIR}/../tests/reflex_model_tests.cpp")
    target_link_libraries(crabit_reflex_model_tests PRIVATE crabit_sdk_host)

    # Development-only runtime proof. The state machine is the firmware source;
    # only the platform port and the launcher (in the refusal case) are test
    # fixtures, so this covers the exact code the watch runs.
    set(CRABIT_SDK_PROOF_ID "00112233445566778899aabbccddeeff")
    set(CRABIT_SDK_PROOF_SOURCE
        "${CRABIT_ROOT}/firmware/stm32/product/services/sdk/sdk_runtime_proof.cpp")
    set(CRABIT_SDK_PROOF_INCLUDES
        "${CRABIT_ROOT}/firmware/stm32/product/services/sdk"
        "${CRABIT_SDK_ROOT}/internal"
        "${CRABIT_SDK_ROOT}/tests")

    # The refusal case supplies its own launcher, so it is App-independent.
    add_executable(crabit_sdk_runtime_proof_refusal_tests
        "${CRABIT_SDK_ROOT}/tests/runtime_proof_refusal_tests.cpp"
        "${CRABIT_SDK_PROOF_SOURCE}")
    target_include_directories(crabit_sdk_runtime_proof_refusal_tests PRIVATE
        ${CRABIT_SDK_PROOF_INCLUDES})
    target_compile_definitions(crabit_sdk_runtime_proof_refusal_tests PRIVATE
        CRABIT_SDK_APP_ID="${CRABIT_SDK_APP_ID}"
        CRABIT_SDK_VERIFY_BUILD_ID="${CRABIT_SDK_PROOF_ID}")
    target_link_libraries(crabit_sdk_runtime_proof_refusal_tests PRIVATE crabit_sdk_host)

    # The full session needs the bundled Timer App's real button/repaint path.
    if(CRABIT_SDK_APP_DIR STREQUAL "${CRABIT_SDK_ROOT}/examples/timer")
        add_executable(crabit_sdk_runtime_proof_tests
            "${CRABIT_SDK_ROOT}/tests/runtime_proof_tests.cpp"
            "${CRABIT_SDK_PROOF_SOURCE}")
        target_include_directories(crabit_sdk_runtime_proof_tests PRIVATE
            ${CRABIT_SDK_PROOF_INCLUDES})
        target_compile_definitions(crabit_sdk_runtime_proof_tests PRIVATE
            CRABIT_SDK_APP_ID="${CRABIT_SDK_APP_ID}"
            CRABIT_SDK_VERIFY_BUILD_ID="${CRABIT_SDK_PROOF_ID}")
        target_link_libraries(crabit_sdk_runtime_proof_tests PRIVATE crabit_sdk_selected_app)
    endif()

    # The Dashboard branch compiles the instrumented Dashboard App source
    # directly, so this fixture is independent of which App the preview selects.
    # It uses the exact firmware state machine and the host sensor fixture.
    add_executable(crabit_sdk_runtime_proof_dashboard_tests
        "${CRABIT_SDK_ROOT}/tests/runtime_proof_dashboard_tests.cpp"
        "${CRABIT_SDK_PROOF_SOURCE}")
    target_include_directories(crabit_sdk_runtime_proof_dashboard_tests PRIVATE
        ${CRABIT_SDK_PROOF_INCLUDES})
    target_include_directories(crabit_sdk_runtime_proof_dashboard_tests PRIVATE
        "${CRABIT_SDK_ROOT}/examples/dashboard")
    target_compile_definitions(crabit_sdk_runtime_proof_dashboard_tests PRIVATE
        CRABIT_SDK_VERIFY=1
        CRABIT_SDK_APP_ID="dashboard"
        CRABIT_SDK_VERIFY_BUILD_ID="${CRABIT_SDK_PROOF_ID}")
    target_link_libraries(crabit_sdk_runtime_proof_dashboard_tests PRIVATE crabit_sdk_host)

    if(MSVC)
        target_compile_options(crabit_sdk_contract_tests PRIVATE /utf-8)
        target_compile_options(crabit_timer_model_tests PRIVATE /utf-8)
        target_compile_options(crabit_sensor_model_tests PRIVATE /utf-8)
        target_compile_options(crabit_dashboard_app_tests PRIVATE /utf-8)
        target_compile_options(crabit_reflex_model_tests PRIVATE /utf-8)
        target_compile_options(crabit_sdk_runtime_proof_refusal_tests PRIVATE /utf-8)
        target_compile_options(crabit_sdk_runtime_proof_dashboard_tests PRIVATE /utf-8)
        if(TARGET crabit_sdk_runtime_proof_tests)
            target_compile_options(crabit_sdk_runtime_proof_tests PRIVATE /utf-8)
        endif()
        target_compile_definitions(crabit_sdk_contract_tests PRIVATE _CRT_SECURE_NO_WARNINGS)
        target_compile_definitions(crabit_timer_model_tests PRIVATE _CRT_SECURE_NO_WARNINGS)
        target_compile_definitions(crabit_sensor_model_tests PRIVATE _CRT_SECURE_NO_WARNINGS)
        target_compile_definitions(crabit_dashboard_app_tests PRIVATE _CRT_SECURE_NO_WARNINGS)
        target_compile_definitions(crabit_reflex_model_tests PRIVATE _CRT_SECURE_NO_WARNINGS)
        target_compile_definitions(crabit_sdk_runtime_proof_refusal_tests PRIVATE _CRT_SECURE_NO_WARNINGS)
        target_compile_definitions(crabit_sdk_runtime_proof_dashboard_tests PRIVATE _CRT_SECURE_NO_WARNINGS)
        if(TARGET crabit_sdk_runtime_proof_tests)
            target_compile_definitions(crabit_sdk_runtime_proof_tests PRIVATE _CRT_SECURE_NO_WARNINGS)
        endif()
    endif()
    add_test(NAME crabit_sdk_contract_tests COMMAND crabit_sdk_contract_tests)
    add_test(NAME crabit_timer_model_tests COMMAND crabit_timer_model_tests)
    add_test(NAME crabit_sensor_model_tests COMMAND crabit_sensor_model_tests)
    add_test(NAME crabit_stm_sensor_adapter_tests COMMAND crabit_stm_sensor_adapter_tests)
    add_test(NAME crabit_dashboard_app_tests COMMAND crabit_dashboard_app_tests)
    add_test(NAME crabit_reflex_model_tests COMMAND crabit_reflex_model_tests)
    add_test(NAME crabit_sdk_runtime_proof_refusal_tests COMMAND crabit_sdk_runtime_proof_refusal_tests)
    add_test(NAME crabit_sdk_runtime_proof_dashboard_tests COMMAND crabit_sdk_runtime_proof_dashboard_tests)
    if(TARGET crabit_sdk_runtime_proof_tests)
        add_test(NAME crabit_sdk_runtime_proof_tests COMMAND crabit_sdk_runtime_proof_tests)
    endif()
    add_test(NAME crabit_sdk_preview_headless
        COMMAND crabit_sdk_preview
            --headless "${CMAKE_CURRENT_BINARY_DIR}/crabit-sdk-smoke.bmp"
            --clock-ms 5000 --frames 8 --step-ms 250
            --action "OK@5250,OK@5500"
            --action "DOWN@5750"
            --action "OK@6000")
    if(CRABIT_SDK_APP_DIR STREQUAL "${CRABIT_SDK_ROOT}/examples/timer")
        add_test(NAME crabit_sdk_preview_lifecycle
            COMMAND "${CMAKE_COMMAND}" "-DPREVIEW=$<TARGET_FILE:crabit_sdk_preview>"
                -P "${CRABIT_SDK_ROOT}/tests/preview_lifecycle.cmake")
        find_package(Python3 QUIET COMPONENTS Interpreter)
        if(Python3_Interpreter_FOUND)
            add_test(NAME crabit_sdk_preview_stream
                COMMAND "${Python3_EXECUTABLE}" "${CRABIT_SDK_ROOT}/tests/preview_stream_test.py"
                    "$<TARGET_FILE:crabit_sdk_preview>")
        endif()
    endif()
endif()

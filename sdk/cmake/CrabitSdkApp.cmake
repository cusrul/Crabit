# Crabit App SDK app-folder validation.
#
# Kept in one place so the firmware option, the host preview and the BW16
# builder reject the same manifests.  This is build-time validation of trusted
# source, not a sandbox.
#
# The app.json rules live in tools/crabit_sdk_manifest.py, the same validator the
# CLI uses.  CMake only runs it, so a manifest cannot pass CMake and fail
# `python tools/crabit_sdk.py validate`.  Python is looked up when an App folder
# is actually validated, so firmware builds without CRABIT_SDK_APP_DIR never
# need it.
#
# Schema 1 (the original v0.1 manifest) declares no target, SDK API or
# capability and is accepted unchanged.  A schema 2 manifest opts into those
# declarations, so the caller states which contract it is configuring for:
# firmware passes TARGET, the Windows preview passes PREVIEW.  An App that does
# not declare the requested target, needs an unknown capability or declares an
# incompatible SDK API or firmware contract fails here, before compilation.

# crabit_sdk_load_app(<absolute_app_dir> [TARGET <name> | PREVIEW])
#
# Reads and validates <app_dir>/app.json and <app_dir>/app.h.
# Sets these variables in the parent scope:
#   CRABIT_SDK_APP_ID       validated lowercase id
#   CRABIT_SDK_APP_TITLE    optional title, or the id when absent
#   CRABIT_SDK_APP_DIR      canonical absolute app directory
function(crabit_sdk_load_app app_dir)
    if(NOT app_dir)
        message(FATAL_ERROR "CRABIT_SDK_APP_DIR is empty")
    endif()
    if(NOT IS_ABSOLUTE "${app_dir}")
        message(FATAL_ERROR "CRABIT_SDK_APP_DIR must be an absolute path: ${app_dir}")
    endif()

    cmake_parse_arguments(_sdk "PREVIEW" "TARGET" "" ${ARGN})
    if(_sdk_UNPARSED_ARGUMENTS)
        message(FATAL_ERROR
            "crabit_sdk_load_app: unknown arguments: ${_sdk_UNPARSED_ARGUMENTS}")
    endif()
    if(_sdk_PREVIEW AND _sdk_TARGET)
        message(FATAL_ERROR "crabit_sdk_load_app takes TARGET or PREVIEW, not both")
    endif()
    set(_selector)
    if(_sdk_TARGET)
        list(APPEND _selector --target "${_sdk_TARGET}")
    elseif(_sdk_PREVIEW)
        list(APPEND _selector --preview)
    endif()

    # CMAKE_CURRENT_FUNCTION_LIST_DIR keeps the repository-relative path correct
    # even though the function runs from a caller's CMakeLists/script.
    get_filename_component(_validator
        "${CMAKE_CURRENT_FUNCTION_LIST_DIR}/../../tools/crabit_sdk_manifest.py" ABSOLUTE)
    if(NOT EXISTS "${_validator}")
        message(FATAL_ERROR "Crabit SDK manifest validator is missing: ${_validator}")
    endif()
    find_package(Python3 3.8 COMPONENTS Interpreter REQUIRED)

    execute_process(
        COMMAND "${Python3_EXECUTABLE}" -X utf8 "${_validator}" "${app_dir}" ${_selector}
        OUTPUT_VARIABLE _manifest_json
        ERROR_VARIABLE _manifest_error
        RESULT_VARIABLE _manifest_status
        OUTPUT_STRIP_TRAILING_WHITESPACE
        ERROR_STRIP_TRAILING_WHITESPACE
        ENCODING UTF-8)
    if(NOT _manifest_status EQUAL 0)
        string(STRIP "${_manifest_error}" _manifest_error)
        if(NOT _manifest_error)
            set(_manifest_error "manifest validator exited with status ${_manifest_status}")
        endif()
        message(FATAL_ERROR "Crabit SDK app manifest error: ${_manifest_error}")
    endif()

    string(JSON _app_id GET "${_manifest_json}" app_id)
    string(JSON _title GET "${_manifest_json}" title)
    string(JSON _app_dir GET "${_manifest_json}" directory)
    if(_app_id STREQUAL "" OR _app_dir STREQUAL "")
        message(FATAL_ERROR "Crabit SDK manifest validator returned an empty result")
    endif()

    # A manifest or rule change must re-run validation; app.h is a source
    # dependency of the generated entry and needs only recompilation.
    set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS
        "${_app_dir}/app.json"
        "${_validator}")

    set(CRABIT_SDK_APP_ID "${_app_id}" PARENT_SCOPE)
    set(CRABIT_SDK_APP_TITLE "${_title}" PARENT_SCOPE)
    set(CRABIT_SDK_APP_DIR "${_app_dir}" PARENT_SCOPE)
endfunction()

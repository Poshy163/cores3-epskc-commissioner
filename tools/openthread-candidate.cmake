# Opt in for both the S3 host and H2 RCP builds. ESP-IDF's own OpenThread
# installation remains the default and is never modified.
if("$ENV{CORES3_OPENTHREAD_CANDIDATE}" STREQUAL "1")
    set(ot_candidate_default ON)
else()
    set(ot_candidate_default OFF)
endif()
option(CORES3_OPENTHREAD_CANDIDATE "Build the pinned OpenThread candidate" ${ot_candidate_default})
if(CORES3_OPENTHREAD_CANDIDATE)
    set(ot_tools "${CMAKE_CURRENT_LIST_DIR}")
    if(PYTHON)
        set(ot_python "${PYTHON}")
    else()
        find_program(ot_python NAMES python python3 REQUIRED)
    endif()
    execute_process(
        COMMAND "${ot_python}" "${ot_tools}/prepare_openthread.py"
                --idf "$ENV{IDF_PATH}" --cache "${CMAKE_BINARY_DIR}/cores3-openthread"
        OUTPUT_VARIABLE candidate_component OUTPUT_STRIP_TRAILING_WHITESPACE
        COMMAND_ERROR_IS_FATAL ANY)
    list(APPEND EXTRA_COMPONENT_DIRS "${candidate_component}")
    set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS
        "${ot_tools}/openthread-pin.json" "${ot_tools}/prepare_openthread.py"
        "${ot_tools}/openthread-idf.patch")
endif()

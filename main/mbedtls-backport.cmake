# ESP-IDF 6.1.1 pins espressif/mbedtls at ce3f3485. Backport the bounds
# check from Mbed-TLS/mbedtls e8fffa214525393ce37c236fcc3f7093014764bc
# (CVE-2026-90469) until the SDK includes it. Only the S3 links this code.
get_target_property(tls_library_dir mbedtls SOURCE_DIR)
set(tls_original "${tls_library_dir}/ssl_tls.c")
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${tls_original}")
file(READ "${tls_original}" tls_source)
string(REPLACE "\r\n" "\n" tls_source "${tls_source}")
string(SHA256 tls_original_hash "${tls_source}")
if(NOT tls_original_hash STREQUAL "3d1f6ef8d757a279f2c78f44046371530af57fa80740437cd60b5210b14ba633")
    message(FATAL_ERROR "ESP-IDF ssl_tls.c changed. Review the CVE-2026-90469 backport for this SDK.")
endif()

set(tls_call "            status = psa_pake_output(pake_ctx, step,")
set(tls_guard [=[            if (output_offset + 1 > len) {
                return MBEDTLS_ERR_SSL_BUFFER_TOO_SMALL;
            }

]=])
string(REPLACE "${tls_call}" "${tls_guard}${tls_call}" tls_source "${tls_source}")
set(tls_patched "${CMAKE_CURRENT_BINARY_DIR}/mbedtls-backport/ssl_tls.c")
# file(CONFIGURE) supplies the final newline and preserves the timestamp
# when the generated contents are unchanged.
string(REGEX REPLACE "\n$" "" tls_source "${tls_source}")
file(CONFIGURE OUTPUT "${tls_patched}" CONTENT "@tls_source@" @ONLY NEWLINE_STYLE UNIX)
file(SHA256 "${tls_patched}" tls_patched_hash)
if(NOT tls_patched_hash STREQUAL "8508e5922125f8b9d13b46f1976cb52aee78da452ecc7484af66a967dc184064")
    message(FATAL_ERROR "Staged ssl_tls.c does not match the upstream CVE-2026-90469 fix.")
endif()

get_target_property(tls_sources mbedtls SOURCES)
if(NOT "ssl_tls.c" IN_LIST tls_sources)
    message(FATAL_ERROR "ESP-IDF mbedtls target does not contain the expected ssl_tls.c.")
endif()
list(REMOVE_ITEM tls_sources ssl_tls.c)
set_property(TARGET mbedtls PROPERTY SOURCES ${tls_sources} "${tls_patched}")

# libairgap_pq for the Android APK (android/app/build.gradle.kts builds it for
# every ABI in the APK). build.sh builds the same sources for the desktop tests.
cmake_minimum_required(VERSION 3.18)
project(airgap_pq C)

set(CMAKE_C_STANDARD 99)
set(CMAKE_C_VISIBILITY_PRESET hidden)

add_library(airgap_pq SHARED
    airgap_pq.c
    vendor/mldsa/mldsa_native.c
    vendor/mlkem/mlkem_native.c
)
target_compile_definitions(airgap_pq PRIVATE
    MLD_CONFIG_PARAMETER_SET=65
    MLK_CONFIG_PARAMETER_SET=768
    MLD_CONFIG_NAMESPACE_PREFIX=agdsa
    MLK_CONFIG_NAMESPACE_PREFIX=agkem
)
# Each library's single-file build sees only its own headers.
set_source_files_properties(vendor/mldsa/mldsa_native.c PROPERTIES
    INCLUDE_DIRECTORIES ${CMAKE_CURRENT_SOURCE_DIR}/vendor/mldsa)
set_source_files_properties(vendor/mlkem/mlkem_native.c PROPERTIES
    INCLUDE_DIRECTORIES ${CMAKE_CURRENT_SOURCE_DIR}/vendor/mlkem)
set_source_files_properties(airgap_pq.c PROPERTIES
    INCLUDE_DIRECTORIES "${CMAKE_CURRENT_SOURCE_DIR}/vendor/mldsa;${CMAKE_CURRENT_SOURCE_DIR}/vendor/mlkem"
    COMPILE_DEFINITIONS _DEFAULT_SOURCE)
target_compile_options(airgap_pq PRIVATE -O2 -Wall -Wextra)
# 16 KB pages (Android 15+ devices).
target_link_options(airgap_pq PRIVATE "-Wl,-z,max-page-size=16384")

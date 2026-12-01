cmake_minimum_required(VERSION 3.13)

set(CMAKE_EXPORT_COMPILE_COMMANDS ON)

include(pico_sdk_import.cmake)

if(PICO_SDK_VERSION_STRING VERSION_LESS "1.3.0")
    message(FATAL_ERROR "Raspberry Pi Pico SDK version 1.3.0 (or later) required. Your version is ${PICO_SDK_VERSION_STRING}")
endif()

project(capture_firmware C CXX ASM)
set(CMAKE_C_STANDARD 11)
set(CMAKE_CXX_STANDARD 17)

pico_sdk_init()

include_directories(include)
include_directories(${PICO_SDK_PATH}/src/rp2_common/pico_lwip/include)
include_directories(${PICO_SDK_PATH}/lib/lwip/contrib/ports/freertos/include)
include_directories(${PICO_SDK_PATH}/lib/lwip/src/include)
include_directories(${PICO_SDK_PATH}/src/rp2_common/pico_async_context/include)

add_library(wifi_uploader STATIC
    src/wifi_uploader.c
)

target_include_directories(wifi_uploader PUBLIC
    ${CMAKE_CURRENT_LIST_DIR}/include
)

target_link_libraries(wifi_uploader PUBLIC
    pico_stdlib
    pico_cyw43_arch_lwip_threadsafe_background
)

add_executable(capture
    src/main.c
)

pico_generate_pio_header(capture ${CMAKE_CURRENT_LIST_DIR}/src/i2s_mic.pio)

target_link_libraries(capture
    wifi_uploader
    pico_stdlib
    pico_rand
    hardware_pio
    hardware_dma
    hardware_clocks
)

pico_enable_stdio_usb(capture 1)
pico_enable_stdio_uart(capture 0)

pico_add_extra_outputs(capture)

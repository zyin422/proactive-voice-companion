#include <stdio.h>
#include <stdint.h>
#include <stdbool.h>
#include "pico/stdlib.h"
#include "hardware/pio.h"
#include "hardware/dma.h"
#include "hardware/clocks.h"
#include "pico/stdio_usb.h"
#include "pico/unique_id.h"
#include "pico/cyw43_arch.h"
#include "i2s_mic.pio.h"
#include "wifi_uploader.h"
#include "wifi_config.h"

// --- Pinout Configuration ---
// INMP441 Pin      Pico 2 W Pin
// ---------------------------------
// SCK (BCLK)   ->  GPIO 10 (Pin 14)
// WS  (LRCLK)  ->  GPIO 11 (Pin 15)
// SD  (Data)   ->  GPIO 12 (Pin 16)
// L/R          ->  GND (Pin 38 or Pin 3)
// VDD          ->  3V3(OUT) (Pin 36)
// GND          ->  GND (Pin 38 or Pin 3)
#define I2S_PIN_SCK     10
#define I2S_PIN_WS      11
#define I2S_PIN_SD      12

#define SAMPLE_RATE     16000
#define SAMPLES_PER_MS  (SAMPLE_RATE / 1000)
#define FRAME_MS        20
#define FRAME_SAMPLES   (SAMPLES_PER_MS * FRAME_MS) // 320 samples per 20ms frame
#define VAD_THRESHOLD   600000ULL                  // Energy threshold for speech

#define USB_RECORD_SECONDS  6
#define USB_RECORD_SAMPLES  (USB_RECORD_SECONDS * SAMPLE_RATE)

#define WIFI_RECORD_SECONDS 5
#define WIFI_BUFFER_SAMPLES (WIFI_RECORD_SECONDS * SAMPLE_RATE) // 80,000 samples = 160 KB

// Ping-Pong DMA Buffers (32-bit words from PIO)
static int32_t dma_buf_0[FRAME_SAMPLES];
static int32_t dma_buf_1[FRAME_SAMPLES];

static int dma_chan_0;
static int dma_chan_1;

static volatile bool buf_0_ready = false;
static volatile bool buf_1_ready = false;

// USB Recording state
static volatile bool usb_recording_active = false;
static uint32_t usb_samples_recorded = 0;

// Wi-Fi Autonomous Recording state
static int16_t wifi_audio_buf[WIFI_BUFFER_SAMPLES];
static uint32_t wifi_samples_recorded = 0;
static bool wifi_recording_active = false;
static bool wifi_upload_pending = false;
static uint32_t speech_streak = 0;
static bool wifi_ready = false;
static uint32_t warmup_frames = 15; // Discard first ~300ms INMP441 power-on transient
static uint32_t meter_tick = 0;

// DMA Interrupt Handler
static void dma_handler(void) {
    if (dma_channel_get_irq0_status(dma_chan_0)) {
        dma_channel_acknowledge_irq0(dma_chan_0);
        buf_0_ready = true;
    }
    if (dma_channel_get_irq0_status(dma_chan_1)) {
        dma_channel_acknowledge_irq0(dma_chan_1);
        buf_1_ready = true;
    }
}

// Process 32-bit raw words into 16-bit PCM and evaluate VAD energy or stream PCM
static void process_frame(const int32_t *raw_buf) {
    static int16_t pcm_samples[FRAME_SAMPLES];
    uint64_t energy = 0;
    int16_t max_amp = 0;

    for (int i = 0; i < FRAME_SAMPLES; i++) {
        int32_t val = raw_buf[i] >> 16;
        if (val > 32767) val = 32767;
        if (val < -32768) val = -32768;
        int16_t sample = (int16_t)val;
        pcm_samples[i] = sample;

        if (sample > max_amp) max_amp = sample;
        if (-sample > max_amp) max_amp = -sample;

        energy += (uint64_t)sample * (uint64_t)sample;
    }

    if (warmup_frames > 0) {
        warmup_frames--;
        return;
    }

    bool is_speech = (energy > VAD_THRESHOLD);

    // --- Mode 1: USB Stream Trigger ---
    if (usb_recording_active) {
        fwrite(pcm_samples, sizeof(int16_t), FRAME_SAMPLES, stdout);
        usb_samples_recorded += FRAME_SAMPLES;

        if (usb_samples_recorded >= USB_RECORD_SAMPLES) {
            usb_recording_active = false;
            fflush(stdout);
            printf("\n===END_PCM_STREAM===\n");
        }
        return;
    }

    // --- Mode 2: Autonomous Wi-Fi VAD Streaming ---
    if (wifi_ready && !wifi_recording_active) {
        if (is_speech) {
            speech_streak++;
            // Require 3 consecutive speech frames (~60ms) to trigger a Wi-Fi capture session
            if (speech_streak >= 3) {
                printf("\n[*] Speech detected! Recording %d seconds for Wi-Fi upload...\n", WIFI_RECORD_SECONDS);
                wifi_recording_active = true;
                wifi_samples_recorded = 0;
                speech_streak = 0;
                cyw43_arch_gpio_put(CYW43_WL_GPIO_LED_PIN, 1); // Solid LED during recording
            }
        } else {
            speech_streak = 0;
        }
    }

    if (wifi_recording_active) {
        // Append frame to Wi-Fi buffer
        for (int i = 0; i < FRAME_SAMPLES && wifi_samples_recorded < WIFI_BUFFER_SAMPLES; i++) {
            wifi_audio_buf[wifi_samples_recorded++] = pcm_samples[i];
        }

        if (wifi_samples_recorded >= WIFI_BUFFER_SAMPLES) {
            wifi_recording_active = false;
            wifi_upload_pending = true;
            cyw43_arch_gpio_put(CYW43_WL_GPIO_LED_PIN, 0);
        }
        return;
    }

    // Visual Meter for Serial Console during Idle (throttled to ~5 Hz)
    meter_tick++;
    if (meter_tick < 10) {
        return;
    }
    meter_tick = 0;

    int bars = (int)(energy / 100000ULL);
    if (bars > 30) bars = 30;

    char meter[32];
    for (int b = 0; b < bars; b++) meter[b] = '=';
    meter[bars] = '\0';

    if (is_speech) {
        printf("[SPEECH]  Energy: %10llu | MaxAmp: %5d |%s>\n", energy, max_amp, meter);
    } else {
        printf("[SILENCE] Energy: %10llu | MaxAmp: %5d |%s\n", energy, max_amp, meter);
    }
}

int main(void) {
    stdio_init_all();
    stdio_set_translate_crlf(&stdio_usb, false);

    // Compute and display hardware Wi-Fi MAC Address immediately
    uint8_t mac[6];
    pico_unique_board_id_t board_id;
    pico_get_unique_board_id(&board_id);
    memcpy(mac, &board_id.id[2], 6);
    mac[0] &= (uint8_t)~0x1; // unicast
    mac[0] |= 0x2;           // locally administered (standard LAA MAC for CYW43439)

    sleep_ms(1500);
    printf("\n**************************************************\n");
    printf("   PICO 2 W MAC ADDRESS: %02X:%02X:%02X:%02X:%02X:%02X\n",
           mac[0], mac[1], mac[2], mac[3], mac[4], mac[5]);
    printf("**************************************************\n\n");
    printf("\n==================================================\n");
    printf("   Capture-Condense: Pico 2 W Wire-Free System    \n");
    printf("==================================================\n");
    printf("Sample Rate : %d Hz\n", SAMPLE_RATE);
    printf("I2S Pins    : SCK=GP%d, WS=GP%d, SD=GP%d\n", I2S_PIN_SCK, I2S_PIN_WS, I2S_PIN_SD);

    // 1. Connect to Wi-Fi first
    printf("[*] Connecting to Wi-Fi SSID '%s'...\n", WIFI_SSID);
    if (wifi_uploader_init(WIFI_SSID, WIFI_PASSWORD, 15000)) {
        printf("[OK] Wi-Fi connected! Autonomous upload ready.\n");
        wifi_ready = true;
        // Blink LED twice to confirm Wi-Fi is ready
        cyw43_arch_gpio_put(CYW43_WL_GPIO_LED_PIN, 1);
        sleep_ms(300);
        cyw43_arch_gpio_put(CYW43_WL_GPIO_LED_PIN, 0);
        sleep_ms(200);
        cyw43_arch_gpio_put(CYW43_WL_GPIO_LED_PIN, 1);
        sleep_ms(300);
        cyw43_arch_gpio_put(CYW43_WL_GPIO_LED_PIN, 0);
    } else {
        printf("[!] Wi-Fi not connected (check credentials in wifi_config.h). USB fallback active.\n");
    }

    // 2. Initialize PIO for I2S Input on pio1 (leaving pio0 for cyw43 wireless)
    PIO pio = pio1;
    int sm = pio_claim_unused_sm(pio, true);
    uint offset = pio_add_program(pio, &i2s_mic_program);
    i2s_mic_program_init(pio, (uint)sm, offset, I2S_PIN_SD, I2S_PIN_SCK, (float)SAMPLE_RATE);
    printf("[OK] PIO1 I2S sampling initialized (SM %d).\n", sm);

    // 3. Configure Dual-Channel Ping-Pong DMA
    dma_chan_0 = dma_claim_unused_channel(true);
    dma_chan_1 = dma_claim_unused_channel(true);

    dma_channel_config c0 = dma_channel_get_default_config(dma_chan_0);
    channel_config_set_read_increment(&c0, false);
    channel_config_set_write_increment(&c0, true);
    channel_config_set_dreq(&c0, pio_get_dreq(pio, (uint)sm, false));
    channel_config_set_transfer_data_size(&c0, DMA_SIZE_32);
    channel_config_set_chain_to(&c0, dma_chan_1);

    dma_channel_configure(
        dma_chan_0,
        &c0,
        dma_buf_0,
        &pio->rxf[sm],
        FRAME_SAMPLES,
        false
    );

    dma_channel_config c1 = dma_channel_get_default_config(dma_chan_1);
    channel_config_set_read_increment(&c1, false);
    channel_config_set_write_increment(&c1, true);
    channel_config_set_dreq(&c1, pio_get_dreq(pio, (uint)sm, false));
    channel_config_set_transfer_data_size(&c1, DMA_SIZE_32);
    channel_config_set_chain_to(&c1, dma_chan_0);

    dma_channel_configure(
        dma_chan_1,
        &c1,
        dma_buf_1,
        &pio->rxf[sm],
        FRAME_SAMPLES,
        false
    );

    dma_set_irq0_channel_mask_enabled((1u << dma_chan_0) | (1u << dma_chan_1), true);
    irq_set_exclusive_handler(DMA_IRQ_0, dma_handler);
    irq_set_enabled(DMA_IRQ_0, true);

    dma_channel_start(dma_chan_0);
    printf("[OK] DMA acquisition running.\n");

    // 4. Main Event Loop
    while (true) {
        int ch = getchar_timeout_us(0);
        if (ch == 'm' || ch == 'M') {
            printf("\n>>> PICO MAC: %02X:%02X:%02X:%02X:%02X:%02X <<<\n\n",
                   mac[0], mac[1], mac[2], mac[3], mac[4], mac[5]);
        }
        if (ch == 'r' || ch == 'R') {
            if (!usb_recording_active && !wifi_recording_active) {
                usb_samples_recorded = 0;
                usb_recording_active = true;
                printf("\n===START_PCM_STREAM===\n");
            }
        }

        if (buf_0_ready) {
            buf_0_ready = false;
            process_frame(dma_buf_0);
            dma_channel_set_write_addr(dma_chan_0, dma_buf_0, false);
        }
        if (buf_1_ready) {
            buf_1_ready = false;
            process_frame(dma_buf_1);
            dma_channel_set_write_addr(dma_chan_1, dma_buf_1, false);
        }
        if (wifi_upload_pending) {
            wifi_upload_pending = false;
            printf("[*] Captured %u samples. Uploading to %s:%d%s over Wi-Fi...\n",
                   wifi_samples_recorded, SERVER_HOST, SERVER_PORT, SERVER_PATH);

            bool ok = wifi_uploader_post_wav(
                SERVER_HOST,
                SERVER_PORT,
                SERVER_PATH,
                wifi_audio_buf,
                wifi_samples_recorded,
                DEVICE_TOKEN
            );

            if (ok) {
                printf("[OK] Upload successful! Server acknowledged.\n");
            } else {
                printf("[ERROR] Wi-Fi upload failed.\n");
            }

            cyw43_arch_gpio_put(CYW43_WL_GPIO_LED_PIN, 0);
            speech_streak = 0;
            printf("[*] Resuming listening for speech...\n\n");
        }
        tight_loop_contents();
    }

    return 0;
}

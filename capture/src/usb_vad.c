#include <stdio.h>
#include <stdint.h>
#include <stdbool.h>
#include "pico/stdlib.h"
#include "hardware/pio.h"
#include "hardware/dma.h"
#include "i2s_mic.pio.h"

#define I2S_PIN_SCK         10
#define I2S_PIN_WS          11
#define I2S_PIN_SD          12

#define SAMPLE_RATE         16000
#define SAMPLES_PER_MS      (SAMPLE_RATE / 1000)
#define FRAME_MS            20
#define FRAME_SAMPLES       (SAMPLES_PER_MS * FRAME_MS) // 320 samples per 20ms frame
#define VAD_THRESHOLD       3000000ULL

#define SPEECH_START_FRAMES 3    // ~60ms speech triggers capture
#define MIN_STREAM_FRAMES   50   // at least 1.0s per utterance
#define MAX_STREAM_FRAMES   300  // at most 6.0s per utterance
#define SILENCE_HANG_FRAMES 40   // 0.8s trailing silence closes utterance
#define WARMUP_FRAMES       20   // discard first 400ms power-on transient

static int32_t dma_buf_0[FRAME_SAMPLES];
static int32_t dma_buf_1[FRAME_SAMPLES];
static volatile bool buf_0_ready = false;
static volatile bool buf_1_ready = false;
static int dma_chan_0;
static int dma_chan_1;

static bool streaming_active = false;
static uint32_t stream_frames = 0;
static uint32_t silence_frames = 0;
static uint32_t speech_streak = 0;
static uint32_t warmup_left = WARMUP_FRAMES;
static uint32_t print_div = 0;

static void __isr dma_handler(void) {
    uint32_t ints = dma_hw->ints0;
    if (ints & (1u << dma_chan_0)) {
        dma_hw->ints0 = (1u << dma_chan_0);
        buf_0_ready = true;
    }
    if (ints & (1u << dma_chan_1)) {
        dma_hw->ints0 = (1u << dma_chan_1);
        buf_1_ready = true;
    }
}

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

        int16_t abs_s = sample < 0 ? (int16_t)-sample : sample;
        if (abs_s > max_amp) max_amp = abs_s;
        energy += (uint64_t)sample * (uint64_t)sample;
    }

    if (warmup_left > 0) {
        warmup_left--;
        return;
    }

    bool is_speech = (energy > VAD_THRESHOLD);

    if (streaming_active) {
        fwrite(pcm_samples, sizeof(int16_t), FRAME_SAMPLES, stdout);
        stream_frames++;

        if (is_speech) {
            silence_frames = 0;
        } else {
            silence_frames++;
        }

        bool done = (stream_frames >= MAX_STREAM_FRAMES) ||
                    (stream_frames >= MIN_STREAM_FRAMES && silence_frames >= SILENCE_HANG_FRAMES);
        if (done) {
            streaming_active = false;
            stream_frames = 0;
            silence_frames = 0;
            speech_streak = 0;
            fflush(stdout);
            printf("\n===END_PCM_STREAM===\n");
            fflush(stdout);
        }
        return;
    }

    if (is_speech) {
        speech_streak++;
        if (speech_streak >= SPEECH_START_FRAMES) {
            streaming_active = true;
            stream_frames = 0;
            silence_frames = 0;
            speech_streak = 0;
            printf("\n===START_PCM_STREAM===\n");
            fflush(stdout);
            fwrite(pcm_samples, sizeof(int16_t), FRAME_SAMPLES, stdout);
            stream_frames = 1;
            return;
        }
    } else {
        speech_streak = 0;
    }

    if (++print_div >= 10) {
        print_div = 0;
        printf("[VAD:%s] Energy: %10llu | MaxAmp: %5d\n",
               is_speech ? "SPEECH " : "SILENCE",
               (unsigned long long)energy, max_amp);
        fflush(stdout);
    }
}

int main(void) {
    stdio_init_all();
    stdio_set_translate_crlf(&stdio_usb, false);
    sleep_ms(1000);

    printf("\n=== PICO 2 W ALWAYS-ON USB VAD ===\n");
    printf("Sample Rate: %d Hz | SCK=GP%d, WS=GP%d, SD=GP%d\n",
           SAMPLE_RATE, I2S_PIN_SCK, I2S_PIN_WS, I2S_PIN_SD);
    fflush(stdout);

    PIO pio = pio1;
    int sm = pio_claim_unused_sm(pio, true);
    uint offset = pio_add_program(pio, &i2s_mic_program);
    i2s_mic_program_init(pio, (uint)sm, offset, I2S_PIN_SD, I2S_PIN_SCK, (float)SAMPLE_RATE);

    dma_chan_0 = dma_claim_unused_channel(true);
    dma_chan_1 = dma_claim_unused_channel(true);

    dma_channel_config c0 = dma_channel_get_default_config(dma_chan_0);
    channel_config_set_read_increment(&c0, false);
    channel_config_set_write_increment(&c0, true);
    channel_config_set_dreq(&c0, pio_get_dreq(pio, (uint)sm, false));
    channel_config_set_transfer_data_size(&c0, DMA_SIZE_32);
    channel_config_set_chain_to(&c0, dma_chan_1);
    dma_channel_configure(dma_chan_0, &c0, dma_buf_0, &pio->rxf[sm], FRAME_SAMPLES, false);

    dma_channel_config c1 = dma_channel_get_default_config(dma_chan_1);
    channel_config_set_read_increment(&c1, false);
    channel_config_set_write_increment(&c1, true);
    channel_config_set_dreq(&c1, pio_get_dreq(pio, (uint)sm, false));
    channel_config_set_transfer_data_size(&c1, DMA_SIZE_32);
    channel_config_set_chain_to(&c1, dma_chan_0);
    dma_channel_configure(dma_chan_1, &c1, dma_buf_1, &pio->rxf[sm], FRAME_SAMPLES, false);

    dma_set_irq0_channel_mask_enabled((1u << dma_chan_0) | (1u << dma_chan_1), true);
    irq_set_exclusive_handler(DMA_IRQ_0, dma_handler);
    irq_set_enabled(DMA_IRQ_0, true);
    dma_channel_start(dma_chan_0);

    while (true) {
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
        tight_loop_contents();
    }
    return 0;
}

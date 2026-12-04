#include "wifi_uploader.h"

#include <stdio.h>
#include <string.h>
#include <stdlib.h>

#include "pico/stdlib.h"
#include "pico/cyw43_arch.h"

#include "lwip/pbuf.h"
#include "lwip/tcp.h"
#include "lwip/dns.h"
#include "lwip/ip_addr.h"

#define MULTIPART_BOUNDARY "----Pico2WAudioBoundary9876543210"

// Standard 44-byte RIFF/WAV header structure (Little Endian)
#pragma pack(push, 1)
typedef struct {
    char     riff_tag[4];      // "RIFF"
    uint32_t riff_size;        // 36 + data_size
    char     wave_tag[4];      // "WAVE"
    char     fmt_tag[4];       // "fmt "
    uint32_t fmt_size;         // 16 for standard PCM
    uint16_t audio_format;     // 1 for PCM
    uint16_t num_channels;     // 1 for Mono
    uint32_t sample_rate;      // 16000 Hz
    uint32_t byte_rate;        // sample_rate * num_channels * (bits_per_sample / 8) = 32000
    uint16_t block_align;      // num_channels * (bits_per_sample / 8) = 2
    uint16_t bits_per_sample;  // 16 bits
    char     data_tag[4];      // "data"
    uint32_t data_size;        // num_samples * sizeof(int16_t)
} wav_header_t;
#pragma pack(pop)

typedef enum {
    STAGE_HEADERS = 0,
    STAGE_WAV_HEADER,
    STAGE_PCM_DATA,
    STAGE_SUFFIX,
    STAGE_DONE_SENDING
} upload_stage_t;

typedef struct {
    struct tcp_pcb *pcb;
    upload_stage_t stage;

    // Buffer for HTTP request headers + initial multipart boundary header
    char header_buf[768];
    size_t header_len;
    size_t header_sent;

    wav_header_t wav_hdr;
    size_t wav_hdr_sent;

    const int16_t *pcm_samples;
    size_t pcm_total_bytes;
    size_t pcm_bytes_sent;

    const char *suffix;
    size_t suffix_len;
    size_t suffix_sent;

    volatile bool complete;
    volatile bool success;
    int http_status;
    err_t last_err;
} upload_ctx_t;

typedef struct {
    ip_addr_t addr;
    volatile bool done;
    volatile bool success;
} dns_ctx_t;

static bool s_cyw43_initialized = false;

// ----------------------------------------------------------------------
// Wi-Fi Connection & State Management
// ----------------------------------------------------------------------

bool wifi_uploader_init(const char *ssid, const char *password, uint32_t timeout_ms) {
    if (!s_cyw43_initialized) {
        printf("[WIFI] Initializing CYW43 architecture...\n");
        int res = cyw43_arch_init_with_country(CYW43_COUNTRY_USA);
        if (res != 0) {
            printf("[WIFI] cyw43_arch_init_with_country failed (%d), falling back to default...\n", res);
            res = cyw43_arch_init();
            if (res != 0) {
                printf("[WIFI] Error: cyw43_arch_init failed: %d\n", res);
                return false;
            }
        }
        s_cyw43_initialized = true;
        printf("[WIFI] CYW43 initialized successfully.\n");
    }

    cyw43_arch_enable_sta_mode();

    if (ssid != NULL && ssid[0] != '\0') {
        printf("[WIFI] Connecting to SSID '%s'...\n", ssid);
        uint32_t auth = (password && password[0] != '\0') ? CYW43_AUTH_WPA2_AES_PSK : CYW43_AUTH_OPEN;
        const char *pw = (password && password[0] != '\0') ? password : NULL;
        uint32_t timeout = (timeout_ms > 0) ? timeout_ms : 30000;

        int res = cyw43_arch_wifi_connect_timeout_ms(ssid, pw, auth, timeout);
        if (res != 0) {
            printf("[WIFI] Connect failed with code %d\n", res);
            return false;
        }

        printf("[WIFI] Connected! Assigned IP: %s\n",
               ip4addr_ntoa(netif_ip4_addr(netif_default)));
    }

    return true;
}

bool wifi_is_connected(void) {
    if (!s_cyw43_initialized) {
        return false;
    }
    int status = cyw43_tcpip_link_status(&cyw43_state, CYW43_ITF_STA);
    return (status == CYW43_LINK_UP);
}

// ----------------------------------------------------------------------
// DNS Resolution
// ----------------------------------------------------------------------

#if LWIP_DNS
static void on_dns_found(const char *name, const ip_addr_t *ipaddr, void *callback_arg) {
    (void)name;
    dns_ctx_t *dctx = (dns_ctx_t *)callback_arg;
    if (dctx) {
        if (ipaddr) {
            dctx->addr = *ipaddr;
            dctx->success = true;
        } else {
            dctx->success = false;
        }
        dctx->done = true;
    }
}
#endif

static bool resolve_destination(const char *hostname, ip_addr_t *out_addr) {
    if (!hostname || !out_addr) return false;

    // Direct IPv4 numeric string conversion
    if (ip4addr_aton(hostname, ip_2_ip4(out_addr))) {
        return true;
    }

#if LWIP_DNS
    dns_ctx_t dctx = {
        .done = false,
        .success = false
    };

    cyw43_arch_lwip_begin();
    err_t err = dns_gethostbyname(hostname, &dctx.addr, on_dns_found, &dctx);
    if (err == ERR_OK) {
        *out_addr = dctx.addr;
        cyw43_arch_lwip_end();
        return true;
    } else if (err == ERR_INPROGRESS) {
        cyw43_arch_lwip_end();
        absolute_time_t deadline = make_timeout_time_ms(5000);
        while (!dctx.done && !time_reached(deadline)) {
#if PICO_CYW43_ARCH_POLL
            cyw43_arch_poll();
#endif
            sleep_ms(10);
        }
        if (dctx.done && dctx.success) {
            *out_addr = dctx.addr;
            return true;
        }
    } else {
        cyw43_arch_lwip_end();
    }
#endif

    printf("[WIFI_UPLOADER] Failed to resolve hostname: %s\n", hostname);
    return false;
}

// ----------------------------------------------------------------------
// TCP Transmission & Protocol Handling
// ----------------------------------------------------------------------

static void send_next_segment(upload_ctx_t *ctx) {
    if (!ctx || !ctx->pcb || ctx->complete) return;

    while (ctx->stage != STAGE_DONE_SENDING) {
        uint16_t snd_buf = tcp_sndbuf(ctx->pcb);
        if (snd_buf == 0) {
            break;
        }

        switch (ctx->stage) {
            case STAGE_HEADERS: {
                size_t remaining = ctx->header_len - ctx->header_sent;
                uint16_t to_write = (remaining < snd_buf) ? (uint16_t)remaining : snd_buf;
                err_t err = tcp_write(ctx->pcb, ctx->header_buf + ctx->header_sent, to_write, TCP_WRITE_FLAG_COPY);
                if (err == ERR_OK) {
                    ctx->header_sent += to_write;
                    if (ctx->header_sent >= ctx->header_len) {
                        ctx->stage = STAGE_WAV_HEADER;
                    }
                } else {
                    return;
                }
                break;
            }
            case STAGE_WAV_HEADER: {
                size_t remaining = sizeof(wav_header_t) - ctx->wav_hdr_sent;
                uint16_t to_write = (remaining < snd_buf) ? (uint16_t)remaining : snd_buf;
                err_t err = tcp_write(ctx->pcb, ((const uint8_t *)&ctx->wav_hdr) + ctx->wav_hdr_sent, to_write, TCP_WRITE_FLAG_COPY);
                if (err == ERR_OK) {
                    ctx->wav_hdr_sent += to_write;
                    if (ctx->wav_hdr_sent >= sizeof(wav_header_t)) {
                        ctx->stage = STAGE_PCM_DATA;
                    }
                } else {
                    return;
                }
                break;
            }
            case STAGE_PCM_DATA: {
                size_t remaining = ctx->pcm_total_bytes - ctx->pcm_bytes_sent;
                uint16_t to_write = (remaining < snd_buf) ? (uint16_t)remaining : snd_buf;
                // Cap chunk size to avoid depleting internal TCP pbuf pools
                if (to_write > (2 * TCP_MSS)) {
                    to_write = 2 * TCP_MSS;
                }
                err_t err = tcp_write(ctx->pcb, ((const uint8_t *)ctx->pcm_samples) + ctx->pcm_bytes_sent, to_write, TCP_WRITE_FLAG_COPY);
                if (err == ERR_OK) {
                    ctx->pcm_bytes_sent += to_write;
                    if (ctx->pcm_bytes_sent >= ctx->pcm_total_bytes) {
                        ctx->stage = STAGE_SUFFIX;
                    }
                } else {
                    return;
                }
                break;
            }
            case STAGE_SUFFIX: {
                size_t remaining = ctx->suffix_len - ctx->suffix_sent;
                uint16_t to_write = (remaining < snd_buf) ? (uint16_t)remaining : snd_buf;
                err_t err = tcp_write(ctx->pcb, ctx->suffix + ctx->suffix_sent, to_write, TCP_WRITE_FLAG_COPY);
                if (err == ERR_OK) {
                    ctx->suffix_sent += to_write;
                    if (ctx->suffix_sent >= ctx->suffix_len) {
                        ctx->stage = STAGE_DONE_SENDING;
                    }
                } else {
                    return;
                }
                break;
            }
            default:
                break;
        }
    }

    tcp_output(ctx->pcb);
}

static err_t on_tcp_connected(void *arg, struct tcp_pcb *tpcb, err_t err) {
    upload_ctx_t *ctx = (upload_ctx_t *)arg;
    if (!ctx) return ERR_VAL;

    if (err != ERR_OK) {
        printf("[WIFI_UPLOADER] Connection callback error: %d\n", err);
        ctx->last_err = err;
        ctx->complete = true;
        ctx->success = false;
        return err;
    }

    send_next_segment(ctx);
    return ERR_OK;
}

static err_t on_tcp_sent(void *arg, struct tcp_pcb *tpcb, u16_t len) {
    (void)len;
    (void)tpcb;
    upload_ctx_t *ctx = (upload_ctx_t *)arg;
    if (ctx) {
        send_next_segment(ctx);
    }
    return ERR_OK;
}

static err_t on_tcp_recv(void *arg, struct tcp_pcb *tpcb, struct pbuf *p, err_t err) {
    (void)err;
    upload_ctx_t *ctx = (upload_ctx_t *)arg;
    if (!ctx) return ERR_VAL;

    if (p == NULL) {
        // Server closed connection (FIN received)
        if (ctx->http_status >= 200 && ctx->http_status < 300) {
            ctx->success = true;
        }
        ctx->complete = true;
        ctx->pcb = NULL;
        tcp_close(tpcb);
        return ERR_OK;
    }

    // Inspect server response for HTTP status code (e.g. "HTTP/1.1 200 OK")
    if (p->len >= 12 && memcmp(p->payload, "HTTP/", 5) == 0) {
        const char *payload = (const char *)p->payload;
        const char *space = memchr(payload, ' ', p->len);
        if (space && (space + 4 <= payload + p->len)) {
            int code = (space[1] - '0') * 100 + (space[2] - '0') * 10 + (space[3] - '0');
            ctx->http_status = code;
            if (code >= 200 && code < 300) {
                ctx->success = true;
            } else {
                printf("[WIFI_UPLOADER] Server responded with HTTP %d\n", code);
            }
        }
    }

    tcp_recved(tpcb, p->tot_len);
    pbuf_free(p);

    // If a valid HTTP status has been parsed, detach callbacks and close cleanly
    if (ctx->http_status > 0) {
        ctx->complete = true;
        ctx->pcb = NULL;
        tcp_arg(tpcb, NULL);
        tcp_err(tpcb, NULL);
        tcp_recv(tpcb, NULL);
        tcp_sent(tpcb, NULL);
        tcp_close(tpcb);
    }

    return ERR_OK;
}

static void on_tcp_err(void *arg, err_t err) {
    upload_ctx_t *ctx = (upload_ctx_t *)arg;
    if (ctx) {
        printf("[WIFI_UPLOADER] TCP error callback invoked: %d\n", err);
        ctx->pcb = NULL; // lwIP automatically frees PCB on error
        ctx->last_err = err;
        ctx->complete = true;
        ctx->success = false;
    }
}

// ----------------------------------------------------------------------
// Public Audio Uploader Interface
// ----------------------------------------------------------------------

bool wifi_uploader_post_wav(const char *server_ip,
                            uint16_t port,
                            const char *path,
                            const int16_t *pcm_samples,
                            size_t num_samples,
                            const char *device_token) {
    if (!server_ip || !pcm_samples || num_samples == 0) {
        printf("[WIFI_UPLOADER] Error: Invalid parameters for post_wav.\n");
        return false;
    }

    if (!wifi_is_connected()) {
        printf("[WIFI_UPLOADER] Error: Wi-Fi is not connected with valid IP.\n");
        return false;
    }

    const char *target_path = (path && path[0] != '\0') ? path : "/v1/audio/upload";

    ip_addr_t remote_addr;
    if (!resolve_destination(server_ip, &remote_addr)) {
        return false;
    }

    // 1. Construct 44-byte standard RIFF/WAV header (16 kHz, 16-bit, mono)
    uint32_t data_bytes = (uint32_t)(num_samples * sizeof(int16_t));
    static wav_header_t wav_hdr;
    memcpy(wav_hdr.riff_tag, "RIFF", 4);
    wav_hdr.riff_size = 36 + data_bytes;
    memcpy(wav_hdr.wave_tag, "WAVE", 4);
    memcpy(wav_hdr.fmt_tag, "fmt ", 4);
    wav_hdr.fmt_size = 16;
    wav_hdr.audio_format = 1;      // PCM
    wav_hdr.num_channels = 1;      // Mono
    wav_hdr.sample_rate = 16000;   // 16 kHz
    wav_hdr.byte_rate = 16000 * 1 * sizeof(int16_t); // 32000 B/s
    wav_hdr.block_align = 1 * sizeof(int16_t);       // 2 bytes
    wav_hdr.bits_per_sample = 16;
    memcpy(wav_hdr.data_tag, "data", 4);
    wav_hdr.data_size = data_bytes;

    // 2. Format multipart/form-data delimiters
    static const char part_prefix[] =
        "--" MULTIPART_BOUNDARY "\r\n"
        "Content-Disposition: form-data; name=\"file\"; filename=\"recording.wav\"\r\n"
        "Content-Type: audio/wav\r\n"
        "\r\n";

    static const char part_suffix[] =
        "\r\n--" MULTIPART_BOUNDARY "--\r\n";

    size_t body_content_length = strlen(part_prefix) + sizeof(wav_header_t) + data_bytes + strlen(part_suffix);

    static upload_ctx_t ctx;
    memset(&ctx, 0, sizeof(ctx));

    // 3. Format HTTP request headers + initial multipart prefix into header_buf
    static char host_hdr[128];
    if (port == 80 || port == 0) {
        snprintf(host_hdr, sizeof(host_hdr), "Host: %s\r\n", server_ip);
    } else {
        snprintf(host_hdr, sizeof(host_hdr), "Host: %s:%u\r\n", server_ip, port);
    }

    int header_len = snprintf(
        ctx.header_buf,
        sizeof(ctx.header_buf),
        "POST %s HTTP/1.1\r\n"
        "%s"
        "User-Agent: Pico2W-AudioUploader/1.0\r\n"
        "%s%s%s"
        "Content-Type: multipart/form-data; boundary=" MULTIPART_BOUNDARY "\r\n"
        "Content-Length: %u\r\n"
        "Connection: close\r\n"
        "\r\n"
        "%s",
        target_path,
        host_hdr,
        (device_token && device_token[0] != '\0') ? "X-Device-Token: " : "",
        (device_token && device_token[0] != '\0') ? device_token : "",
        (device_token && device_token[0] != '\0') ? "\r\n" : "",
        (unsigned int)body_content_length,
        part_prefix
    );

    if (header_len < 0 || (size_t)header_len >= sizeof(ctx.header_buf)) {
        printf("[WIFI_UPLOADER] Error: Header buffer overflow.\n");
        return false;
    }

    ctx.stage = STAGE_HEADERS;
    ctx.header_len = (size_t)header_len;
    ctx.header_sent = 0;
    ctx.wav_hdr = wav_hdr;
    ctx.wav_hdr_sent = 0;
    ctx.pcm_samples = pcm_samples;
    ctx.pcm_total_bytes = data_bytes;
    ctx.pcm_bytes_sent = 0;
    ctx.suffix = part_suffix;
    ctx.suffix_len = strlen(part_suffix);
    ctx.suffix_sent = 0;
    ctx.complete = false;
    ctx.success = false;
    ctx.http_status = 0;
    ctx.last_err = ERR_OK;

    // 4. Create and start TCP connection
    cyw43_arch_lwip_begin();
    struct tcp_pcb *pcb = tcp_new();
    if (!pcb) {
        cyw43_arch_lwip_end();
        printf("[WIFI_UPLOADER] Error: Failed to allocate lwIP TCP PCB.\n");
        return false;
    }

    ctx.pcb = pcb;
    tcp_arg(pcb, &ctx);
    tcp_err(pcb, on_tcp_err);
    tcp_recv(pcb, on_tcp_recv);
    tcp_sent(pcb, on_tcp_sent);

    printf("[WIFI_UPLOADER] Connecting to %s:%u...\n", server_ip, port);
    err_t conn_err = tcp_connect(pcb, &remote_addr, port, on_tcp_connected);
    if (conn_err != ERR_OK) {
        printf("[WIFI_UPLOADER] tcp_connect initiation failed: %d\n", conn_err);
        tcp_abort(pcb);
        ctx.pcb = NULL;
        cyw43_arch_lwip_end();
        return false;
    }
    cyw43_arch_lwip_end();

    // 5. Wait for transmission and server response (30s timeout)
    absolute_time_t deadline = make_timeout_time_ms(30000);
    while (!ctx.complete && !time_reached(deadline)) {
#if PICO_CYW43_ARCH_POLL
        cyw43_arch_poll();
#endif
        sleep_ms(10);
    }

    // 6. Handle timeout or cleanup
    if (!ctx.complete) {
        printf("[WIFI_UPLOADER] Error: POST request timed out after 30 seconds.\n");
        cyw43_arch_lwip_begin();
        if (ctx.pcb) {
            tcp_abort(ctx.pcb);
            ctx.pcb = NULL;
        }
        cyw43_arch_lwip_end();
        ctx.complete = true;
        ctx.success = false;
    }

    if (ctx.success) {
        printf("[WIFI_UPLOADER] Successfully uploaded %u bytes WAV audio (HTTP %d).\n",
               (unsigned int)(sizeof(wav_header_t) + data_bytes), ctx.http_status);
    } else {
        printf("[WIFI_UPLOADER] Upload failed. HTTP status: %d, lwIP err: %d\n",
               ctx.http_status, ctx.last_err);
    }

    return ctx.success;
}

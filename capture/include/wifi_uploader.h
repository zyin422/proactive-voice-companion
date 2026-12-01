#ifndef WIFI_UPLOADER_H
#define WIFI_UPLOADER_H

#include <stdbool.h>
#include <stdint.h>
#include <stddef.h>

#ifdef __cplusplus
extern "C" {
#endif

/**
 * @brief Initialize the CYW43439 Wi-Fi subsystem and connect to a Wi-Fi network.
 *
 * @param ssid        SSID of the target Wi-Fi access point.
 * @param password    Passphrase for WPA2/PSK (NULL or empty string for open networks).
 * @param timeout_ms  Connection timeout in milliseconds (e.g. 30000 for 30s).
 * @return true if initialized and connected with a valid IP, false on error or timeout.
 */
bool wifi_uploader_init(const char *ssid, const char *password, uint32_t timeout_ms);

/**
 * @brief Construct a 44-byte WAV header around raw 16 kHz 16-bit mono PCM audio
 *        and transmit it via HTTP multipart/form-data POST to the FastAPI ingestion service.
 *
 * @param server_ip     Destination IPv4 address (e.g. "192.168.1.100") or hostname.
 * @param port          Destination TCP port (e.g. 8000).
 * @param path          Destination HTTP path (e.g. "/v1/audio/upload"). Defaults to "/v1/audio/upload" if NULL.
 * @param pcm_samples   Pointer to the buffer of 16-bit signed PCM samples.
 * @param num_samples   Number of samples in the pcm_samples buffer.
 * @param device_token  Authentication secret sent in 'X-Device-Token' header (NULL to omit).
 * @return true if upload succeeded (server returned 2xx status), false otherwise.
 */
bool wifi_uploader_post_wav(const char *server_ip,
                            uint16_t port,
                            const char *path,
                            const int16_t *pcm_samples,
                            size_t num_samples,
                            const char *device_token);

/**
 * @brief Check if Wi-Fi interface is currently connected and has an assigned IP address.
 *
 * @return true if link status is CYW43_LINK_UP, false otherwise.
 */
bool wifi_is_connected(void);

#ifdef __cplusplus
}
#endif

#endif // WIFI_UPLOADER_H

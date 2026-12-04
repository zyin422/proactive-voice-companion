import glob
import io
import os
import time
import wave
from pathlib import Path

import httpx
import serial
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR.parent / ".env")
load_dotenv(BASE_DIR / ".env")

SERVER_URL = os.getenv("INGEST_SERVER_URL", "http://127.0.0.1:8000/v1/audio/upload")
AUTH_TOKEN = os.getenv("INGEST_AUTH_TOKEN", "super_secret_pico_token_123")
SAMPLE_RATE = 16000

START_MARKER = b"===START_PCM_STREAM==="
END_MARKER = b"===END_PCM_STREAM==="


def find_pico_port() -> str | None:
    ports = sorted(glob.glob("/dev/cu.usbmodem*"))
    return ports[0] if ports else None


def pcm_to_wav_bytes(pcm: bytes) -> bytes:
    # Ensure even byte count for 16-bit PCM frames
    usable = len(pcm) - (len(pcm) % 2)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(pcm[:usable])
    return buf.getvalue()


def upload_wav(client: httpx.Client, wav_bytes: bytes) -> None:
    files = {"file": ("pico_vad.wav", wav_bytes, "audio/wav")}
    headers = {"x-device-token": AUTH_TOKEN}
    resp = client.post(SERVER_URL, files=files, headers=headers, timeout=15.0)
    print(f"[USB_BRIDGE] Uploaded {len(wav_bytes)} B -> HTTP {resp.status_code}: {resp.text}", flush=True)


def run_bridge() -> None:
    print(f"[USB_BRIDGE] Bridging Pico USB VAD -> {SERVER_URL}", flush=True)
    with httpx.Client() as client:
        while True:
            port = find_pico_port()
            if not port:
                time.sleep(1.0)
                continue

            print(f"[USB_BRIDGE] Connecting to {port}...", flush=True)
            try:
                with serial.Serial(port, 115200, timeout=0.2) as ser:
                    buf = bytearray()
                    in_stream = False
                    pcm_buf = bytearray()
                    print(f"[USB_BRIDGE] Listening on {port} (always-on VAD)...", flush=True)

                    while True:
                        chunk = ser.read(2048)
                        if not chunk:
                            continue
                        buf.extend(chunk)

                        while True:
                            if not in_stream:
                                idx = buf.find(START_MARKER)
                                if idx == -1:
                                    # Keep tail in case marker spans reads, print any VAD status lines
                                    if len(buf) > 128:
                                        del buf[:-64]
                                    break
                                after = idx + len(START_MARKER)
                                # Skip single trailing newline after START_MARKER
                                if after < len(buf) and buf[after:after + 1] == b"\n":
                                    after += 1
                                del buf[:after]
                                in_stream = True
                                pcm_buf.clear()
                                print("[USB_BRIDGE] Speech stream started...", flush=True)
                            else:
                                idx = buf.find(END_MARKER)
                                if idx == -1:
                                    # Flush all but last len(END_MARKER) bytes into pcm_buf
                                    safe_len = len(buf) - len(END_MARKER)
                                    if safe_len > 0:
                                        pcm_buf.extend(buf[:safe_len])
                                        del buf[:safe_len]
                                    break
                                pcm_buf.extend(buf[:idx])
                                del buf[: idx + len(END_MARKER)]
                                in_stream = False
                                print(f"[USB_BRIDGE] Speech stream ended ({len(pcm_buf)} PCM bytes).", flush=True)
                                if len(pcm_buf) >= 3200:
                                    wav_bytes = pcm_to_wav_bytes(bytes(pcm_buf))
                                    try:
                                        upload_wav(client, wav_bytes)
                                    except Exception as exc:
                                        print(f"[USB_BRIDGE] Upload error: {exc}", flush=True)
                                pcm_buf.clear()
            except Exception as exc:
                print(f"[USB_BRIDGE] Serial disconnected ({exc}); retrying...", flush=True)
                time.sleep(1.0)


if __name__ == "__main__":
    run_bridge()

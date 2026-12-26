"""Read accepted audio reports from the test firmware without changing settings."""
from pathlib import Path
import struct
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "DS5Light"))
from device_diagnostics import SettingsClient, tagged_command, decode_status
from studio_slots import devices


def counters(reply):
    if len(reply) != 63 or reply[:5] != bytes((0x66, 0x1e, 0, 1, 7)) or reply[54] != 0xa1:
        raise RuntimeError("Packet counters unavailable. Requires DS5_AUDIO_PACKET_DIAGNOSTICS or v60 gate-1 test firmware")
    return struct.unpack_from("<II", reply, 55)


def monitor(seconds=30):
    import hid
    row, = devices()
    device = hid.device()
    try:
        device.open_path(row["path"])
        client = SettingsClient(device)
        previous = None
        start = time.monotonic()
        print("seconds,ready,stream,front,rear,sent_142,sent_398,delta_142,delta_398")
        while time.monotonic() - start < seconds:
            status = decode_status(tagged_command(client, 0x1e, 0))
            counts = counters(tagged_command(client, 0x1e, 7))
            uptime = status["uptime_ms"]
            delta = ("", "")
            if previous and uptime >= previous[0]:
                delta = tuple((a - b) & 0xffffffff for a, b in zip(counts, previous[1]))
            previous = uptime, counts
            print(round(time.monotonic() - start, 3), int(status["ready"]),
                  int(status["audio_stream"]), status["front_peak"], status["rear_peak"],
                  *counts, *delta, sep=",", flush=True)
            time.sleep(.12)
    finally:
        device.close()


if __name__ == "__main__":
    monitor()

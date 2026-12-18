"""One USB recovery attempt after desktop startup has timed out."""
import time

from serial.tools.list_ports import comports
from tools.verify_firmware_input import diagnostics, open_port


def recover(ports, connect=open_port, read=diagnostics):
    candidates = [p.device for p in ports if (p.vid, p.pid) == (0x303A, 0x1001)]
    if len(candidates) != 1:
        return False
    with connect(candidates[0]) as board:
        for _ in range(2):
            snapshot, _, _ = read(board)
            if not (snapshot.get("build") == "input-fix-20261024a"
                    and snapshot.get("host") == 0 and snapshot.get("rssi") == 0
                    and snapshot.get("uplink_queue") == 0
                    and snapshot.get("presses") is not None
                    and snapshot["presses"] == snapshot.get("releases")):
                return False
        board.rts = True
        try:
            time.sleep(0.2)
        finally:
            board.rts = False
        return True


if __name__ == "__main__":
    try:
        print("reset" if recover(comports()) else "skip")
    except (OSError, RuntimeError):
        print("unavailable")

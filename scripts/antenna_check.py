"""
antenna_check.py — Bench tool: print live reads from one configured reader, per antenna.

Use it while commissioning hardware: wave a tag at each antenna and confirm the
antenna names and RSSI look right (this also verifies the byte layout in
backend/services/parser.py for Turck readers).

    python scripts/antenna_check.py                  # first enabled reader
    python scripts/antenna_check.py reader-01        # a specific reader id
    python scripts/antenna_check.py reader-01 --plot # live RSSI chart (needs matplotlib)

Works with simulated readers too. Ctrl+C prints per-antenna totals.
"""
import sys
import time
from collections import Counter, defaultdict, deque
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))

from config import enabled, find  # noqa: E402
from services.readers import get_client  # noqa: E402


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    plot = "--plot" in sys.argv
    reader = find("readers", args[0]) if args else (enabled("readers") or [None])[0]
    if not reader:
        sys.exit("No such reader. Check facility_config.json.")
    client = get_client(reader)
    print(f"Reader {reader['name']} ({reader['id']}, {reader['type']}). Ctrl+C to stop.\n")
    print(f"{'time':<9} {'EPC (last 8)':<13} {'antenna':<12} RSSI")

    if plot:
        import matplotlib.pyplot as plt
        plt.ion()
        fig, ax = plt.subplots()
        history = defaultdict(lambda: deque(maxlen=100))

    per_antenna = Counter()
    try:
        while True:
            try:
                tags = client.read_tags()
            except Exception as e:
                print(f"{time.strftime('%H:%M:%S')} read failed: {e}")
                time.sleep(2)
                continue
            for t in tags:
                per_antenna[t["antenna"]] += 1
                print(f"{time.strftime('%H:%M:%S'):<9} {t['epc'][-8:]:<13} {t['antenna']:<12} {t['rssi_dbm']:.1f} dBm")
                if plot:
                    history[t["epc"][-8:]].append(t["rssi_dbm"])
            if plot:
                ax.clear()
                for epc, values in history.items():
                    ax.plot(list(values), label=epc)
                ax.set_xlabel("sample")
                ax.set_ylabel("RSSI (dBm)")
                if history:
                    ax.legend(loc="lower left")
                plt.pause(0.01)
            time.sleep(reader.get("poll_interval", 0.5))
    except KeyboardInterrupt:
        print("\nReads per antenna:")
        for ant, n in per_antenna.most_common():
            print(f"  {ant}: {n}")


if __name__ == "__main__":
    main()

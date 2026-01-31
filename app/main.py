from __future__ import annotations

import os
import time
import signal
import sys

RUNNING = True

def shutdown(signum, frame):
    global RUNNING
    RUNNING = False
    print("[red] shutdown signal received")

signal.signal(signal.SIGINT, shutdown)
signal.signal(signal.SIGTERM, shutdown)

def main():
    print("[red] booting Red core")
    print("[red] pid:", os.getpid() if hasattr(os, "getpid") else "unknown")

    while RUNNING:
        # Heartbeat loop (placeholder)
        print("[red] heartbeat")
        time.sleep(5)

    print("[red] clean shutdown")

if __name__ == "__main__":
    main()

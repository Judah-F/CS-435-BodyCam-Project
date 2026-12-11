#!/usr/bin/env python3
"""Starts at boot (systemd). Waits for a 3 s button hold, then runs bodycam.py.
When bodycam.py exits for any reason, this takes the button back and waits again.

The button wait runs in a short-lived child process (launcher.py --wait). When that
process exits the kernel frees every GPIO line, so bodycam.py can always claim them.
"""
import os
import subprocess
import sys
import time

import config as cfg

HERE = os.path.dirname(os.path.abspath(__file__))
BODYCAM = os.path.join(HERE, "bodycam.py")
THIS = os.path.abspath(__file__)


def wait_for_hold():
    from gpiozero import LED, Button, Device
    btn = Button(cfg.BUTTON_PIN, pull_up=True, bounce_time=0.03)
    led = None
    if cfg.LED_ENABLE:
        try:
            led = LED(cfg.LED_PIN)
        except Exception:
            led = None
    try:
        while btn.is_pressed:          # ignore a button still held from last time
            time.sleep(0.05)
        time.sleep(0.5)
        down = None
        while True:
            if btn.is_pressed:
                if down is None:
                    down = time.monotonic()
                elif time.monotonic() - down >= cfg.HOLD_SECONDS:
                    if led:
                        led.on()
                        time.sleep(0.4)
                    return
            else:
                down = None
            time.sleep(0.02)
    finally:
        if led:
            led.close()
        btn.close()
        try:                           # also close the lgpio chip handle itself
            Device.pin_factory.close()
            Device.pin_factory = None
        except Exception:
            pass


def main():
    if "--wait" in sys.argv:           # child mode: wait for the hold, then exit
        wait_for_hold()
        return 0

    print("Launcher ready. Hold the button for %.0f s to start." % cfg.HOLD_SECONDS, flush=True)
    while True:
        rc = subprocess.run([sys.executable, "-u", THIS, "--wait"], cwd=HERE).returncode
        if rc != 0:
            print("Launcher GPIO error (exit code %d), retrying." % rc, flush=True)
            time.sleep(2)
            continue
        time.sleep(0.3)                # let the kernel finish releasing the pins
        print("Starting bodycam.py", flush=True)
        rc = subprocess.run([sys.executable, "-u", BODYCAM], cwd=HERE).returncode
        print("bodycam.py exited with code", rc, flush=True)
        time.sleep(1)


if __name__ == "__main__":
    sys.exit(main())

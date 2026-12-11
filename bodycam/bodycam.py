#!/usr/bin/env python3
"""Body cam main script.

Records audio + video continuously into 15 s segments in RAM, wiping old ones.
When an event happens, the segment it happened in and everything until the event
ends is kept and joined into one MP4 in EVENT_DIR.

Button (in this script):   single tap  = start / end event
                           triple tap  = end events, stop recording, start download server
                           3 s hold    = save any event, exit back to the launcher

Test modes:  python3 bodycam.py --selftest      (30 s run with one automatic test event)
             python3 bodycam.py --accel-tune    (live accelerometer / running readout)
"""
import argparse
import glob
import math
import os
import queue
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from collections import deque
from datetime import datetime

import config as cfg

SEG_RE = re.compile(r"^seg_(\d+)\.ts$")


def log(*args):
    print(time.strftime("%H:%M:%S"), *args, flush=True)


# --------------------------------------------------------------------------
# Segment helpers
# --------------------------------------------------------------------------
def seg_ram_path(i):
    return os.path.join(cfg.BUFFER_DIR, f"seg_{i:06d}.ts")


def ram_indices():
    try:
        names = os.listdir(cfg.BUFFER_DIR)
    except FileNotFoundError:
        return []
    out = []
    for n in names:
        m = SEG_RE.match(n)
        if m:
            out.append(int(m.group(1)))
    return sorted(out)


def unique_path(path):
    base, ext = os.path.splitext(path)
    p, n = path, 1
    while os.path.exists(p):
        p = f"{base}_{n}{ext}"
        n += 1
    return p


def concat_to_mp4(files, out_path):
    """Join .ts segments into one MP4 without re-encoding."""
    if not files:
        return False
    list_path, part = out_path + ".txt", out_path + ".part"
    with open(list_path, "w") as f:
        for p in files:
            f.write("file '%s'\n" % p.replace("'", "'\\''"))
    r = subprocess.run([
        "ffmpeg", "-y", "-loglevel", "error",
        "-f", "concat", "-safe", "0", "-i", list_path,
        "-c", "copy", "-bsf:a", "aac_adtstoasc",
        "-movflags", "+faststart", "-f", "mp4", part,
    ])
    try:
        os.remove(list_path)
    except OSError:
        pass
    if r.returncode == 0 and os.path.exists(part):
        os.replace(part, out_path)
        return True
    try:
        os.remove(part)
    except OSError:
        pass
    return False


def recover_orphans():
    """If power was lost mid-event, turn leftover work folders into clips."""
    try:
        names = os.listdir(cfg.EVENT_DIR)
    except FileNotFoundError:
        return
    for n in names:
        d = os.path.join(cfg.EVENT_DIR, n)
        if not (n.startswith(".work_") and os.path.isdir(d)):
            continue
        files = sorted(glob.glob(os.path.join(d, "seg_*.ts")))
        if not files:
            shutil.rmtree(d, ignore_errors=True)
            continue
        out = unique_path(os.path.join(cfg.EVENT_DIR, f"recovered_{n[6:]}.mp4"))
        if concat_to_mp4(files, out):
            shutil.rmtree(d, ignore_errors=True)
            log("Recovered", out)
        else:
            log("Could not recover", d)


# --------------------------------------------------------------------------
# LED
# --------------------------------------------------------------------------
class Led:
    def __init__(self):
        self.led = None
        if cfg.LED_ENABLE:
            try:
                from gpiozero import LED
                self.led = LED(cfg.LED_PIN)
            except Exception as e:
                log("LED unavailable:", e)

    def idle(self):      # short flash every 2 s: recording, armed
        if self.led:
            self.led.blink(on_time=0.1, off_time=1.9)

    def event(self):     # solid: event in progress
        if self.led:
            self.led.on()

    def server(self):    # fast blink: download server running
        if self.led:
            self.led.blink(on_time=0.2, off_time=0.2)

    def close(self):
        if self.led:
            self.led.off()
            self.led.close()


# --------------------------------------------------------------------------
# Button gestures (runs in its own thread so presses are never missed)
# --------------------------------------------------------------------------
class ButtonThread(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True)
        from gpiozero import Button
        self.btn = Button(cfg.BUTTON_PIN, pull_up=True, bounce_time=0.03)
        self.q = queue.Queue()
        self._halt = threading.Event()
        self.was_pressed = self.btn.is_pressed
        self.hold_fired = self.was_pressed    # a button still held at startup is ignored
        self.t_down = time.monotonic()
        self.taps = 0
        self.t_last_tap = 0.0

    def _poll(self):
        now = time.monotonic()
        pressed = self.btn.is_pressed
        result = None
        if pressed and not self.was_pressed:
            self.t_down, self.hold_fired = now, False
        if pressed and not self.hold_fired and now - self.t_down >= cfg.HOLD_SECONDS:
            self.hold_fired, self.taps = True, 0
            self.was_pressed = pressed
            return "hold"
        if not pressed and self.was_pressed:
            if not self.hold_fired and now - self.t_down <= cfg.MAX_TAP_S:
                self.taps += 1
                self.t_last_tap = now
                if self.taps >= 3:
                    self.taps = 0
                    result = "triple"
            else:
                self.taps = 0
        self.was_pressed = pressed
        if result:
            return result
        if not pressed and self.taps and now - self.t_last_tap > cfg.TAP_WINDOW_S:
            n, self.taps = self.taps, 0
            if n == 1:
                return "single"      # two taps = ignored
        return None

    def run(self):
        while not self._halt.is_set():
            g = self._poll()
            if g:
                self.q.put(g)
            time.sleep(0.01)

    def get(self, timeout):
        try:
            return self.q.get(timeout=timeout)
        except queue.Empty:
            return None

    def close(self):
        self._halt.set()
        self.join(timeout=1)
        self.btn.close()


# --------------------------------------------------------------------------
# Accelerometer: detects running from footstep impacts
# --------------------------------------------------------------------------
class Accel(threading.Thread):
    RANGES = {2: (0x00, 1), 4: (0x10, 2), 8: (0x20, 4), 16: (0x30, 12)}

    def __init__(self):
        super().__init__(daemon=True)
        self._halt = threading.Event()
        self.bus = None
        self.addr = None
        self.peaks = deque()
        self.recent = deque(maxlen=100)
        self.last_peak = 0.0
        self.last_running = 0.0
        self.run_since = None        # monotonic time the current running streak began
        self.running_now = False
        self.errors = 0

    def setup(self):
        try:
            from smbus2 import SMBus
            self.bus = SMBus(cfg.ACCEL_BUS)
            for a in cfg.ACCEL_ADDRESSES:
                try:
                    if self.bus.read_byte_data(a, 0x0F) == 0x33:
                        self.addr = a
                        break
                except OSError:
                    pass
            if self.addr is None:
                log("LIS3DH not found; running trigger disabled.")
                return False
            fs_bits, self.mg = self.RANGES[cfg.ACCEL_RANGE_G]
            self.bus.write_byte_data(self.addr, 0x20, 0x57)               # 100 Hz, XYZ on
            self.bus.write_byte_data(self.addr, 0x23, 0x80 | 0x08 | fs_bits)
            time.sleep(0.1)
            log(f"LIS3DH at 0x{self.addr:02X}, +/-{cfg.ACCEL_RANGE_G} g")
            return True
        except Exception as e:
            log("Accelerometer setup failed; running trigger disabled:", e)
            return False

    def _read_g(self):
        d = self.bus.read_i2c_block_data(self.addr, 0x28 | 0x80, 6)
        out = []
        for i in range(3):
            raw = d[2 * i] | (d[2 * i + 1] << 8)
            if raw & 0x8000:
                raw -= 65536
            out.append((raw >> 4) * self.mg / 1000.0)
        return out

    def run(self):
        nxt = time.monotonic()
        while not self._halt.is_set():
            try:
                x, y, z = self._read_g()
            except OSError:
                self.errors += 1
                time.sleep(0.05)
                continue
            t = time.monotonic()
            # Total acceleration vs 1 g: works whatever way the board is mounted.
            dev = abs(math.sqrt(x * x + y * y + z * z) - 1.0)
            self.recent.append(dev)
            if dev >= cfg.RUN_PEAK_G and t - self.last_peak >= cfg.RUN_MIN_PEAK_GAP_S:
                self.last_peak = t
                self.peaks.append(t)
            while self.peaks and t - self.peaks[0] > cfg.RUN_WINDOW_S:
                self.peaks.popleft()
            now_running = len(self.peaks) >= cfg.RUN_MIN_PEAKS
            if now_running:
                self.last_running = t
                if self.run_since is None:
                    self.run_since = self.peaks[0]
            elif self.run_since is not None and t - self.last_running > cfg.RUN_GAP_S:
                self.run_since = None
            self.running_now = now_running
            nxt += 0.01
            time.sleep(max(0.0, nxt - time.monotonic()))

    def running_for(self):
        s = self.run_since
        return 0.0 if s is None else time.monotonic() - s

    def stop(self):
        self._halt.set()
        if self.is_alive():
            self.join(timeout=1)
        if self.bus:
            try:
                self.bus.write_byte_data(self.addr, 0x20, 0x00)   # power down
                self.bus.close()
            except Exception:
                pass


# --------------------------------------------------------------------------
# Magnet sensor (disabled until ENABLE_MAGNET = True in config.py)
# --------------------------------------------------------------------------
class Magnet:
    def __init__(self):
        from gpiozero import Button
        self.pin = Button(cfg.MAGNET_PIN, pull_up=True, bounce_time=0.05)

    def present(self):
        low = self.pin.is_pressed
        return low if cfg.MAGNET_ACTIVE_LOW else not low

    def close(self):
        self.pin.close()


# --------------------------------------------------------------------------
# Recorder: camera + mic -> ffmpeg -> 15 s .ts segments in RAM
# --------------------------------------------------------------------------
class Recorder:
    def __init__(self):
        self.picam2 = None
        self.ffmpeg = None
        self.arecord = None

    def _ffmpeg_cmd(self, audio_fd):
        cmd = ["ffmpeg", "-loglevel", "warning", "-y"]
        # input 0: raw audio from arecord (same format as av_record.py)
        if cfg.AUDIO_SYNC_OFFSET_S:
            cmd += ["-itsoffset", str(cfg.AUDIO_SYNC_OFFSET_S)]
        cmd += ["-probesize", "32", "-thread_queue_size", "512",
                "-use_wallclock_as_timestamps", "1",
                "-f", "s32le", "-ar", str(cfg.AUDIO_RATE), "-ac", "2",
                "-i", f"pipe:{audio_fd}"]
        # input 1: H.264 from the camera on stdin
        cmd += ["-probesize", "32", "-thread_queue_size", "64",
                "-use_wallclock_as_timestamps", "1",
                "-f", "h264", "-i", "pipe:0"]
        cmd += ["-map", "1:v", "-map", "0:a",
                "-c:v", "copy",
                "-af", f"pan=mono|c0=c0,volume={cfg.GAIN_DB}dB",
                "-c:a", "aac", "-b:a", "128k",
                "-f", "segment", "-segment_time", str(cfg.SEGMENT_SECONDS),
                "-segment_format", "mpegts", "-reset_timestamps", "1",
                "-segment_start_number", "0",
                os.path.join(cfg.BUFFER_DIR, "seg_%06d.ts")]
        return cmd

    def start(self):
        from libcamera import controls
        from picamera2 import Picamera2
        from picamera2.encoders import H264Encoder
        from picamera2.outputs import FileOutput

        shutil.rmtree(cfg.BUFFER_DIR, ignore_errors=True)
        os.makedirs(cfg.BUFFER_DIR)

        rfd, wfd = os.pipe()
        self.ffmpeg = subprocess.Popen(self._ffmpeg_cmd(rfd), stdin=subprocess.PIPE,
                                       pass_fds=(rfd,))
        os.close(rfd)

        self.picam2 = Picamera2()
        self.picam2.configure(self.picam2.create_video_configuration(
            main={"size": cfg.VIDEO_SIZE}, controls={"FrameRate": cfg.FPS}))
        try:  # Camera Module 3: continuous autofocus
            self.picam2.set_controls({"AfMode": controls.AfModeEnum.Continuous})
        except Exception:
            pass
        encoder = H264Encoder(bitrate=cfg.BITRATE, repeat=True, iperiod=cfg.FPS)
        self.picam2.start_recording(encoder, FileOutput(self.ffmpeg.stdin))

        self.arecord = subprocess.Popen([
            "arecord", "-D", cfg.AUDIO_DEVICE, "-c", "2", "-r", str(cfg.AUDIO_RATE),
            "-f", "S32_LE", "-t", "raw"], stdout=wfd)
        os.close(wfd)

        time.sleep(1.0)
        if self.arecord.poll() is not None:
            raise RuntimeError("Audio failed to start. Check wiring, config.txt and AUDIO_DEVICE (arecord -l).")
        if self.ffmpeg.poll() is not None:
            raise RuntimeError("ffmpeg exited at startup.")

    def alive(self):
        return (self.ffmpeg is not None and self.ffmpeg.poll() is None
                and self.arecord is not None and self.arecord.poll() is None)

    def stop(self):
        if self.picam2:
            for fn in (self.picam2.stop_recording, self.picam2.close):
                try:
                    fn()
                except Exception:
                    pass
        if self.ffmpeg and self.ffmpeg.stdin:
            try:
                self.ffmpeg.stdin.close()
            except Exception:
                pass
        if self.arecord and self.arecord.poll() is None:
            self.arecord.send_signal(signal.SIGINT)
            try:
                self.arecord.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.arecord.kill()
        if self.ffmpeg:
            try:
                self.ffmpeg.wait(timeout=30)
            except subprocess.TimeoutExpired:
                self.ffmpeg.kill()
        self.picam2 = None


# --------------------------------------------------------------------------
# Events
# --------------------------------------------------------------------------
class Event:
    def __init__(self, source, start_idx):
        self.source = source
        self.start_idx = start_idx
        self.end_idx = None
        self.saved = set()
        self.finalizing = False
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        self.id = f"{stamp}_{source}"
        self.workdir = unique_path(os.path.join(cfg.EVENT_DIR, f".work_{self.id}"))
        os.makedirs(self.workdir, exist_ok=True)


class EventManager:
    def __init__(self):
        self.lock = threading.RLock()
        self.events = []
        self.active = None

    def start(self, source):
        with self.lock:
            if self.active:
                return False
            idxs = ram_indices()
            ev = Event(source, idxs[-1] if idxs else 0)
            self.events.append(ev)
            self.active = ev
        log(f"EVENT STARTED ({source}), keeping from segment {ev.start_idx}")
        return True

    def end(self, reason):
        with self.lock:
            ev = self.active
            if not ev:
                return
            idxs = ram_indices()
            ev.end_idx = max(idxs[-1] if idxs else 0, ev.start_idx)
            self.active = None
        log(f"EVENT ENDED ({reason}); saving through segment {ev.end_idx}")

    def tick(self, final=False):
        """Copy closed event segments to disk, finish ended events, wipe old RAM segments."""
        idxs = ram_indices()
        if not idxs:
            if final:
                with self.lock:
                    self.events, self.active = [], None
            return
        latest = idxs[-1]
        bound = latest + 1 if final else latest      # segments below this are closed

        jobs = []
        with self.lock:
            for ev in self.events:
                hi = ev.end_idx if ev.end_idx is not None else bound - 1
                for i in range(ev.start_idx, hi + 1):
                    if i < bound and i not in ev.saved:
                        jobs.append((ev, i))
        for ev, i in jobs:                           # slow SD copies happen outside the lock
            src = seg_ram_path(i)
            try:
                if os.path.exists(src):
                    shutil.copy2(src, os.path.join(ev.workdir, f"seg_{i:06d}.ts"))
                else:
                    log(f"segment {i} missing from RAM")
                ev.saved.add(i)
            except OSError as e:
                log("copy to storage failed:", e)

        with self.lock:
            for ev in self.events:
                if (ev.end_idx is not None and not ev.finalizing
                        and all(i in ev.saved for i in range(ev.start_idx, ev.end_idx + 1))):
                    ev.finalizing = True
                    threading.Thread(target=self._finalize, args=(ev,), daemon=True).start()
            if not final:
                for i in idxs:
                    if i > latest - 2:
                        continue
                    needed = any(ev.start_idx <= i and (ev.end_idx is None or i <= ev.end_idx)
                                 and i not in ev.saved for ev in self.events)
                    if not needed:
                        try:
                            os.remove(seg_ram_path(i))
                        except OSError:
                            pass

    def _finalize(self, ev):
        files = [os.path.join(ev.workdir, f"seg_{i:06d}.ts")
                 for i in range(ev.start_idx, ev.end_idx + 1)]
        files = [f for f in files if os.path.exists(f)]
        out = unique_path(os.path.join(cfg.EVENT_DIR, f"event_{ev.id}.mp4"))
        if concat_to_mp4(files, out):
            shutil.rmtree(ev.workdir, ignore_errors=True)
            log("Saved", out)
        else:
            log("Joining failed; raw segments kept in", ev.workdir)
        with self.lock:
            if ev in self.events:
                self.events.remove(ev)

    def wait_done(self, timeout=90):
        end = time.monotonic() + timeout
        while self.events and time.monotonic() < end:
            time.sleep(0.5)


class Housekeeper(threading.Thread):
    def __init__(self, events):
        super().__init__(daemon=True)
        self.events = events
        self._halt = threading.Event()

    def run(self):
        while not self._halt.wait(1.0):
            try:
                self.events.tick()
            except Exception as e:
                log("housekeeping error:", e)

    def stop(self):
        self._halt.set()
        self.join(timeout=15)


# --------------------------------------------------------------------------
# Modes
# --------------------------------------------------------------------------
def accel_tune():
    a = Accel()
    if not a.setup():
        return 1
    a.start()
    print("Move / walk / run. Ctrl+C to stop. Peak = biggest deviation from 1 g in the last second.")
    print(f"A footstep counts at >= {cfg.RUN_PEAK_G} g; running needs {cfg.RUN_MIN_PEAKS} steps in {cfg.RUN_WINDOW_S} s.\n")
    try:
        while True:
            time.sleep(0.2)
            peak = max(a.recent) if a.recent else 0.0
            print(f"\rpeak {peak:5.2f} g | steps in window {len(a.peaks)} | "
                  f"running {'YES' if a.running_now else 'no '} | streak {a.running_for():4.1f} s "
                  f"(event at {cfg.RUN_TRIGGER_S} s) | i2c errors {a.errors}   ", end="", flush=True)
    except KeyboardInterrupt:
        pass
    a.stop()
    print()
    return 0


def server_mode(buttons, led, stop_flag):
    from server import DownloadServer
    srv = DownloadServer(cfg.EVENT_DIR, cfg.SERVER_PORT, cfg.SERVER_USER, cfg.SERVER_PASSWORD)
    srv.start()
    led.server()
    log(f"Download server running on port {cfg.SERVER_PORT} "
        f"(user '{cfg.SERVER_USER}'). Triple tap or hold 3 s to stop.")
    while not stop_flag.is_set():
        if buttons.get(0.2) in ("triple", "hold"):
            break
    srv.stop()
    log("Download server stopped.")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--accel-tune", action="store_true")
    args = ap.parse_args()
    if args.accel_tune:
        return accel_tune()

    stop_flag = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop_flag.set())
    signal.signal(signal.SIGINT, lambda *_: stop_flag.set())

    os.makedirs(cfg.EVENT_DIR, exist_ok=True)
    recover_orphans()

    led = Led()
    buttons = ButtonThread()
    buttons.start()

    accel = None
    if cfg.ENABLE_ACCEL:
        a = Accel()
        if a.setup():
            a.start()
            accel = a
    magnet = None
    if cfg.ENABLE_MAGNET:
        try:
            magnet = Magnet()
        except Exception as e:
            log("Magnet sensor unavailable:", e)

    recorder = Recorder()
    events = EventManager()
    hk = Housekeeper(events)

    def cleanup():
        if accel:
            accel.stop()
        if magnet:
            magnet.close()
        buttons.close()
        led.close()

    try:
        recorder.start()
    except Exception as e:
        log("Could not start recording:", e)
        recorder.stop()
        cleanup()
        return 1
    hk.start()
    led.idle()
    log("Recording. Single tap = event, triple tap = download server, hold 3 s = exit.")

    action = "launcher"
    led_state = "idle"
    t0 = time.monotonic()
    run_latched = magnet_latched = False
    absent_since = present_since = None
    selftest_started = selftest_ended = False

    while not stop_flag.is_set():
        g = buttons.get(0.05)
        now = time.monotonic()

        if g == "single":
            if events.active:
                events.end("button")
            else:
                events.start("button")
        elif g == "hold":
            action = "launcher"
            break
        elif g == "triple":
            action = "server"
            break

        # --- running trigger ---
        if accel:
            if accel.run_since is None:
                run_latched = False
            if events.active:
                run_latched = True          # a run during an event never re-triggers it afterwards
            elif not run_latched and accel.running_for() >= cfg.RUN_TRIGGER_S:
                events.start("running")
                run_latched = True
            ev = events.active
            if (ev and ev.source == "running" and accel.run_since is None
                    and now - accel.last_running > cfg.RUN_END_QUIET_S):
                events.end("stopped running")

        # --- magnet trigger ---
        if magnet:
            if magnet.present():
                absent_since = None
                present_since = present_since or now
                magnet_latched = False
            else:
                present_since = None
                absent_since = absent_since or now
            if events.active:
                magnet_latched = True
            elif (not magnet_latched and absent_since
                  and now - absent_since >= cfg.MAGNET_ABSENT_S):
                events.start("magnet")
                magnet_latched = True
            ev = events.active
            if (ev and ev.source == "magnet" and present_since
                    and now - present_since >= cfg.MAGNET_RETURN_S):
                events.end("magnet returned")

        # --- self test ---
        if args.selftest:
            t = now - t0
            if t >= 5 and not selftest_started:
                selftest_started = True
                events.start("selftest")
            if t >= 20 and selftest_started and not selftest_ended:
                selftest_ended = True
                events.end("selftest")
            if t >= 40:
                break

        if not recorder.alive():
            log("Recorder stopped unexpectedly.")
            action = "error"
            break

        want = "event" if events.active else "idle"
        if want != led_state:
            led_state = want
            led.event() if want == "event" else led.idle()

    # --- stop recording, save any event in progress ---
    log("Stopping recording...")
    events.end("shutdown")
    hk.stop()
    recorder.stop()
    events.tick(final=True)
    events.wait_done()
    shutil.rmtree(cfg.BUFFER_DIR, ignore_errors=True)

    if action == "server" and not stop_flag.is_set():
        server_mode(buttons, led, stop_flag)

    cleanup()
    log("Exiting to launcher.")
    return 0 if action != "error" else 1


if __name__ == "__main__":
    sys.exit(main())

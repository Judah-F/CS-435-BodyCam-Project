"""Settings for the body cam. Edit this file; the other scripts read it."""

HOME = "/home/chad_thunder"
EVENT_DIR = f"{HOME}/bodycam_events"      # saved event clips (SD card or USB drive)
BUFFER_DIR = "/dev/shm/bodycam"           # rolling 15 s segments live in RAM

# ---- Button (2 wires: one to GPIO26 / pin 37, one to Ground / pin 39) ----
BUTTON_PIN = 26
HOLD_SECONDS = 3.0        # hold this long: start (launcher) / exit to launcher (main)
TAP_WINDOW_S = 0.4        # wait this long after a tap to see if more taps follow
MAX_TAP_S = 0.6           # presses longer than this (but shorter than a hold) are ignored

# ---- Status LED (optional, GPIO13 / pin 33 through a ~330 ohm resistor to ground) ----
LED_ENABLE = True
LED_PIN = 13

# ---- Audio (same settings as av_record.py) ----
AUDIO_DEVICE = "plughw:CARD=sndrpigooglevoi,DEV=0"
AUDIO_RATE = 48000
GAIN_DB = 10
# Audio/video sync trim in seconds. Positive delays audio, negative advances it.
AUDIO_SYNC_OFFSET_S = 0.0

# ---- Video ----
VIDEO_SIZE = (1280, 720)
FPS = 30
BITRATE = 5_000_000
SEGMENT_SECONDS = 15

# ---- Accelerometer (LIS3DH) ----
ENABLE_ACCEL = False
ACCEL_BUS = 1
ACCEL_ADDRESSES = (0x18, 0x19)
ACCEL_RANGE_G = 8            # 2, 4, 8 or 16. 8 leaves headroom for running impacts.
RUN_PEAK_G = 0.8             # a footstep = total acceleration differs from 1 g by this much
RUN_MIN_PEAK_GAP_S = 0.25    # ignore peaks closer together than this (one footstep = one peak)
RUN_WINDOW_S = 1.2           # look at footsteps in this much recent time
RUN_MIN_PEAKS = 3            # this many footsteps in the window = running
RUN_GAP_S = 0.6              # running may pause this long without resetting the streak
RUN_TRIGGER_S = 1.5          # running for this long starts an event
RUN_END_QUIET_S = 5.0        # not running for this long ends a running-triggered event

# ---- Magnet sensor (not installed yet) ----
ENABLE_MAGNET = False
MAGNET_PIN = 5               # GPIO5 / pin 29 (ground on pin 30 right beside it)
MAGNET_ACTIVE_LOW = True     # True: pin reads LOW while a magnet is present
MAGNET_ABSENT_S = 1.0        # magnet missing this long starts an event
MAGNET_RETURN_S = 1.0        # magnet back this long ends a magnet-triggered event

# ---- Download server (triple tap) ----
SERVER_PORT = 8000
SERVER_USER = "bodycam"
SERVER_PASSWORD = "12345"

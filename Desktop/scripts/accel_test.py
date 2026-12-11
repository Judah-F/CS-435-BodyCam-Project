import math
import sys
import threading
import time
from smbus2 import SMBus

BUS_NUMBER = 1
ADDRESSES = (0x18, 0x19)
RANGE_G = 4          # choose 2, 4, 8 or 16
G = 9.80665          # m/s^2 per g

REG_WHO_AM_I = 0x0F
REG_CTRL1 = 0x20
REG_CTRL4 = 0x23
REG_OUT_X_L = 0x28

# range -> (CTRL_REG4 full-scale bits, mg per digit in high-resolution mode)
RANGES = {2: (0x00, 1), 4: (0x10, 2), 8: (0x20, 4), 16: (0x30, 12)}
fs_bits, mg_per_digit = RANGES[RANGE_G]

bus = SMBus(BUS_NUMBER)

# Find the sensor
addr = None
for a in ADDRESSES:
    try:
        if bus.read_byte_data(a, REG_WHO_AM_I) == 0x33:
            addr = a
            break
    except OSError:
        pass

if addr is None:
    print("LIS3DH not found. Check wiring, that I2C is enabled, and run: sudo i2cdetect -y 1")
    sys.exit(1)

print(f"LIS3DH found at address 0x{addr:02X}, range +/-{RANGE_G} g")

# 100 Hz, all axes enabled; block data update + high resolution + chosen range
bus.write_byte_data(addr, REG_CTRL1, 0x57)
bus.write_byte_data(addr, REG_CTRL4, 0x80 | 0x08 | fs_bits)
time.sleep(0.1)


def read_g():
    d = bus.read_i2c_block_data(addr, REG_OUT_X_L | 0x80, 6)
    out = []
    for i in range(3):
        raw = d[2 * i] | (d[2 * i + 1] << 8)
        if raw & 0x8000:
            raw -= 65536
        raw >>= 4  # 12-bit data in high-resolution mode
        out.append(raw * mg_per_digit / 1000.0)
    return out


# Stop when EXIT is typed (Ctrl+C also works)
stop = threading.Event()


def watch_input():
    while not stop.is_set():
        try:
            if input().strip().upper() == "EXIT":
                stop.set()
        except EOFError:
            stop.set()


threading.Thread(target=watch_input, daemon=True).start()

# Calibrate: keep the board still and level for one second
print("Calibrating... keep the sensor still for 1 second.")
samples = []
for _ in range(100):
    samples.append(read_g())
    time.sleep(0.01)
gravity = [sum(s[i] for s in samples) / len(samples) for i in range(3)]

print("Reading. Type EXIT and press Enter to stop.")
print("Acceleration in g and m/s^2; velocity is an estimate and drifts.\n")

vel = [0.0, 0.0, 0.0]
still_time = 0.0
last = time.monotonic()
last_print = 0.0

try:
    while not stop.is_set():
        now = time.monotonic()
        dt = now - last
        last = now

        ax, ay, az = read_g()

        # Linear acceleration = reading minus the gravity measured at rest
        lin = [(ax - gravity[0]) * G, (ay - gravity[1]) * G, (az - gravity[2]) * G]
        lin_mag = math.sqrt(sum(v * v for v in lin))

        # Integrate to get velocity; reset when the board has been still
        if lin_mag < 0.3:
            still_time += dt
            if still_time > 0.5:
                vel = [0.0, 0.0, 0.0]
        else:
            still_time = 0.0
            for i in range(3):
                vel[i] += lin[i] * dt

        if now - last_print >= 0.1:
            last_print = now
            line = (
                f"Accel g: X={ax:+6.2f} Y={ay:+6.2f} Z={az:+6.2f} | "
                f"Accel m/s2: X={ax*G:+7.2f} Y={ay*G:+7.2f} Z={az*G:+7.2f} | "
                f"Vel m/s: X={vel[0]:+6.2f} Y={vel[1]:+6.2f} Z={vel[2]:+6.2f}"
            )
            print("\r" + line, end="", flush=True)

        time.sleep(0.01)
except KeyboardInterrupt:
    pass
finally:
    bus.write_byte_data(addr, REG_CTRL1, 0x00)  # power down the sensor
    bus.close()
    print("\nStopped.")

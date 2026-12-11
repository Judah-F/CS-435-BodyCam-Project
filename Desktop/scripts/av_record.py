import os
import re
import signal
import subprocess
import time
from datetime import datetime
from picamera2 import Picamera2
from picamera2.encoders import H264Encoder
from picamera2.outputs import FfmpegOutput

SAVE_DIR = "/home/chad_thunder"
DEVICE = "plughw:CARD=sndrpigooglevoi,DEV=0"  # change if arecord -l shows a different card
GAIN_DB = 10  # mic volume boost in dB; raise if too quiet, lower if distorted

# Ask for the file name before recording
try:
    name = input("What do you want to name the file? (Enter for default): ").strip()
except (KeyboardInterrupt, EOFError):
    name = ""

name = re.sub(r'[^A-Za-z0-9 _.-]', "", name)
if name.lower().endswith(".mp4"):
    name = name[:-4]
name = name.strip().replace(" ", "_")
if not name:
    name = datetime.now().strftime("av_%Y%m%d_%H%M%S")

# Don't overwrite an existing file
final_path = os.path.join(SAVE_DIR, name + ".mp4")
counter = 1
while os.path.exists(final_path):
    final_path = os.path.join(SAVE_DIR, f"{name}_{counter}.mp4")
    counter += 1

video_tmp = os.path.join(SAVE_DIR, f".{name}_video_tmp.mp4")
audio_tmp = os.path.join(SAVE_DIR, f".{name}_audio_tmp.wav")

# Set up the camera first so it can start quickly
picam2 = Picamera2()
config = picam2.create_video_configuration(main={"size": (1280, 720)})
picam2.configure(config)
encoder = H264Encoder(bitrate=5_000_000)
output = FfmpegOutput(video_tmp)

# Start audio
audio_proc = subprocess.Popen([
    "arecord", "-D", DEVICE, "-c", "2", "-r", "48000",
    "-f", "S32_LE", "-t", "wav", audio_tmp,
])
t_audio = time.time()
time.sleep(0.3)

if audio_proc.poll() is not None:
    print("Audio failed to start. Check wiring, config.txt, and the DEVICE name (arecord -l).")
    picam2.close()
    raise SystemExit(1)

# Start video
picam2.start_recording(encoder, output)
t_video = time.time()

# How much audio was recorded before the video began (trimmed off later for sync)
offset = max(0.0, t_video - t_audio)

print("Recording audio + video...")
print("Type 'EXIT' and press Enter to finish.")

try:
    while True:
        command = input("> ").strip().upper()
        if command == "EXIT":
            break
        print("Unknown command. Type 'EXIT' to end the recording.")
except (KeyboardInterrupt, EOFError):
    print("\nInterrupted, stopping the recording...")
finally:
    picam2.stop_recording()
    picam2.close()
    if audio_proc.poll() is None:
        audio_proc.send_signal(signal.SIGINT)  # lets arecord finalize the WAV header
        audio_proc.wait()

# Combine into one MP4
print("Combining audio and video...")
result = subprocess.run([
    "ffmpeg", "-y", "-loglevel", "error",
    "-i", video_tmp,
    "-ss", f"{offset:.3f}", "-i", audio_tmp,
    "-map", "0:v", "-map", "1:a",
    "-c:v", "copy",
    "-af", f"pan=mono|c0=c0,volume={GAIN_DB}dB",
    "-c:a", "aac", "-b:a", "128k",
    "-shortest",
    final_path,
])

if result.returncode == 0:
    os.remove(video_tmp)
    os.remove(audio_tmp)
    print("Saved to", final_path)
else:
    print("Combining failed. Your raw files were kept:")
    print(" ", video_tmp)
    print(" ", audio_tmp)

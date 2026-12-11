from datetime import datetime
from picamera2 import Picamera2
from picamera2.encoders import H264Encoder
from picamera2.outputs import FfmpegOutput
import time

filename = datetime.now().strftime("/home/chad_thunder/video_%Y%m%d_%H%M%S.mp4")

picam2 = Picamera2()
config = picam2.create_video_configuration(main={"size": (1280, 720)})
picam2.configure(config)

encoder = H264Encoder(bitrate=5_000_000)
output = FfmpegOutput(filename)

picam2.start_recording(encoder, output)
time.sleep(5)
picam2.stop_recording()

print("Saved to", filename)
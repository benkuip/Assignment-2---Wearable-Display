# Pulse sensor for the Circuit Playground Express, shown as a beating heart
# on a 16x16 NeoPixel matrix. Based on Adafruit's "Make It Pulse" guide:
# https://learn.adafruit.com/make-it-pulse/circuitpython
#
# Rest a fingertip lightly but firmly over the green LED and the light sensor
# (next to the eye symbol), parallel to the USB cable, and keep still. A big
# heart shrinks for a split second on every beat; onboard LED #9 blinks too, and
# your BPM prints to the serial console. A fun project, not a medical device.
#
# Wiring: power bank USB -> matrix power lead (red 5V, other GND).
#         CPX A4 -> input connector green wire (DIN); CPX GND -> white wire.
#         The input connector's red wire is not connected.
#
# Comments are used instead of docstrings: the CPX has only 32 KB of memory.

import gc
import time

import analogio
import board
import neopixel
import supervisor

# ---- Settings ---------------------------------------------------------------
MATRIX_PIN = board.A4
SIZE = 16  # the matrix is SIZE x SIZE
WIRED_IN_COLUMNS = True  # matches your panel
ZIGZAG = True  # matches your panel
UPSIDE_DOWN = False  # set True if the heart shows upside down
COLOR = (255, 0, 0)  # red, green, blue (0-255)
MATRIX_BRIGHTNESS = 0.3  # 0.0-1.0

NUM_OVERSAMPLE = 10  # light readings averaged into each sample
NUM_SAMPLES = 20  # samples in the rolling average (the signal's centre line)
SAMPLE_DELAY = 0.025  # seconds between samples

MIN_SWING = 400  # smallest rise-and-fall that counts as a beat, not noise
MIN_BPM = 40  # beats closer together or further apart than this are ignored
MAX_BPM = 180
BEATS_TO_AVERAGE = 4  # BPM is the average of this many beat-to-beat times
BEAT_MS = 150  # how long the heart stays small on each beat
RESET_MS = 3000  # forget the BPM if no beat is seen for this long
REFRESH_MS = 1000  # resend the picture this often, so a matrix plugged in late lights up

# The hearts, one number per row, top to bottom. Each 1 bit is a lit LED:
#   small               big
#   ................    ................
#   ................    ................
#   ................    ..####....####..
#   ................    .######..######.
#   ....##....##....    .##############.
#   ...####..####...    .##############.
#   ...##########...    .##############.
#   ...##########...    ..############..
#   ....########....    ...##########...
#   .....######.....    ....########....
#   ......####......    .....######.....
#   .......##.......    ......####......
#   ................    .......##.......
SMALL_HEART = (0, 0, 0, 0, 0x0C30, 0x1E78, 0x1FF8, 0x1FF8,
               0x0FF0, 0x07E0, 0x03C0, 0x0180, 0, 0, 0, 0)
BIG_HEART = (0, 0, 0x3C3C, 0x7E7E, 0x7FFE, 0x7FFE, 0x7FFE, 0x3FFC,
             0x1FF8, 0x0FF0, 0x07E0, 0x03C0, 0x0180, 0, 0, 0)
# -----------------------------------------------------------------------------

MIN_GAP_MS = 60000 // MAX_BPM
MAX_GAP_MS = 60000 // MIN_BPM
TICKS_MASK = (1 << 29) - 1  # supervisor.ticks_ms() wraps around at 2**29
OFF = (0, 0, 0)


# Position in the LED chain of the LED at column x, row y.
def pixel_index(x, y):
    if UPSIDE_DOWN:
        y = SIZE - 1 - y
    if WIRED_IN_COLUMNS:
        if ZIGZAG and x % 2:
            y = SIZE - 1 - y
        return x * SIZE + y
    if ZIGZAG and y % 2:
        x = SIZE - 1 - x
    return y * SIZE + x


# Chain positions of every lit LED in a heart.
def lit_pixels(rows):
    found = []
    for y in range(SIZE):
        for x in range(SIZE):
            if rows[y] & (1 << (SIZE - 1 - x)):
                found.append(pixel_index(x, y))
    return found


SMALL_PIXELS = lit_pixels(SMALL_HEART)
BIG_PIXELS = lit_pixels(BIG_HEART)

gc.collect()
onboard = neopixel.NeoPixel(board.NEOPIXEL, 10, brightness=1.0, auto_write=False)
matrix = neopixel.NeoPixel(
    MATRIX_PIN, SIZE * SIZE, brightness=MATRIX_BRIGHTNESS, auto_write=False
)
light = analogio.AnalogIn(board.LIGHT)


# Milliseconds from older to newer, allowing for the counter wrapping.
def ticks_diff(newer, older):
    return (newer - older) & TICKS_MASK


# Average several quick light readings to cut down noise.
def read_light():
    total = 0
    for _ in range(NUM_OVERSAMPLE):
        total += light.value
    return total / NUM_OVERSAMPLE


# A real heart squeezes to pump, so the heart shrinks during a beat.
def show_heart(beating):
    matrix.fill(OFF)
    for i in SMALL_PIXELS if beating else BIG_PIXELS:
        matrix[i] = COLOR
    matrix.show()


# The green LED lights the fingertip; the sensor sees it brighten and dim with
# each pulse of blood.
onboard.fill(OFF)
onboard[1] = (0, 255, 0)
onboard.show()

samples = [read_light()] * NUM_SAMPLES
index = 0
was_above = False
high = low = 0  # highest and lowest signal since the last crossing
last_beat = None  # time of the last counted beat
gaps = []  # recent beat-to-beat times in milliseconds
bpm = 0
beat_until = supervisor.ticks_ms() - BEAT_MS - 1  # start with the big heart
drawn = None  # which heart is showing, to skip needless redraws
drawn_at = supervisor.ticks_ms()  # when the picture was last sent

while True:
    samples[index] = read_light()
    signal = samples[index] - sum(samples) / NUM_SAMPLES
    index = (index + 1) % NUM_SAMPLES
    now = supervisor.ticks_ms()

    # A beat is when the signal drops from above its centre line to below it,
    # after swinging far enough that it isn't just noise.
    high = max(high, signal)
    low = min(low, signal)
    above = signal > 0
    if was_above and not above:
        swing = high - low
        high = low = 0
        if swing < MIN_SWING:
            pass  # too small to be a heartbeat
        elif last_beat is None:
            last_beat = now
            beat_until = now + BEAT_MS
        else:
            gap = ticks_diff(now, last_beat)
            if gap >= MIN_GAP_MS:  # closer than that is noise, not a beat
                last_beat = now
                beat_until = now + BEAT_MS
                if gap <= MAX_GAP_MS:
                    gaps.append(gap)
                    if len(gaps) > BEATS_TO_AVERAGE:
                        gaps.pop(0)
                    bpm = round(60000 * len(gaps) / sum(gaps))
    was_above = above

    if last_beat is not None and ticks_diff(now, last_beat) > RESET_MS:
        last_beat = None
        gaps = []
        bpm = 0

    beating = ticks_diff(beat_until, now) <= BEAT_MS
    if beating != drawn or ticks_diff(now, drawn_at) >= REFRESH_MS:
        drawn = beating
        drawn_at = now
        onboard[9] = (200, 0, 0) if beating else OFF
        onboard.show()
        show_heart(beating)

    # A tuple is what the Mu Plotter graphs: the waveform and the BPM.
    print((round(signal), bpm))
    time.sleep(SAMPLE_DELAY)

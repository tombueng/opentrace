#!/bin/sh
# High resolution screenshots of the workbench in the simulator with headless Chrome (real time, 1600 x 1000):
#   sh web/tests/shots.sh [port]   (needs the page served: python3 web/tests/serve_nocache.py PORT)
# Output: docs/hero/web_*.png. The Chrome profile folder lives in tools/work (ignored by git).
PORT=${1:-8766}
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
shot() {   # name query seconds
  node "$ROOT/web/tests/cdpshot.mjs" "$ROOT/docs/hero/web_$1.png" "http://localhost:$PORT/?sim=1&$2" "${3:-8}" || echo "failed: $1"
}
shot scope "preset=scope&cursors=1" 6
shot analysis "preset=analysis&source=sine&interval=100&cursors=1" 25
shot analysis2 "preset=signal&source=uarttext&interval=100" 25
shot bus "preset=bus&source=canbus&interval=100" 10
shot vertical "wide=vertical&vdemo=1&relays=6&source=square" 14
shot frontpanel "wide=frontpanel&source=sine" 8
shot compact "preset=compact&source=square" 6
shot bus_decoder "preset=bus&source=canbus&interval=100" 10
shot history "preset=history&source=glitch&interval=100" 25
shot trend "preset=trend&source=sine&interval=100" 40
# media widgets: ?mshot= puts the widgets of the picture on a larger area, the v / d / a prefixed parameters set widget settings (Video, Demodulator, Audio)
shot audio "preset=media&mshot=audio&source=speechAM&interval=200&aplay=1&dfwd=1&asrc=demod&dmode=am" 9
shot demod "preset=media&mshot=demod&source=fm&interval=200&dmode=fm" 7
shot video_line "preset=media&mshot=video_line&source=pal_scan&interval=60&vassign=trigger&vpick=field&vline=60" 14
shot video_scan "preset=media&mshot=video_scan&source=pal_scan&interval=40&vview=scan&vassign=trigger" 18
# one picture per bus type: the bus decoder across the whole width under the scope view, in the view that fits the bus
bus() {    # type source view
  shot "bus_$1" "preset=bus&wide=busdec&busview=$3&source=$2&interval=100" 10
}
bus uart uarttext terminal
bus can canbus ids
bus canfd canfd timeline
bus lin lin timeline
bus modbus modbus packets
bus i2c i2c txn
bus spi spi txn
bus onewire onewire txn
bus dmx dmx dmx
bus ws2812 ws2812 leds

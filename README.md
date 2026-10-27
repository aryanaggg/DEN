# Gesture Home

Control smart home devices by pointing at them. A webcam, OpenCV and MediaPipe track your hand; Home Assistant runs the actions.

## Features

- Real-time hand tracking (21 landmarks, MediaPipe Hand Landmarker)
- Aim-based control: point at a device to select it
- Two gestures: **point + hold** and **point + tap (push)**, plus **slide** (hold a pinch
  or point, move the hand to steer brightness/volume/color in real time)
- Draggable zone calibration, saved to `config.json` (`devices[].zone`)
- Any device Home Assistant supports (lights, TV, fans, plugs)
- Device capabilities (`capabilities` in config.json): power, brightness, color,
  color_temp, volume, mute, play_pause, next/prev, source/app, channel — discovered
  per backend and cached in config.json. Devices that can't be queried keep "power"
  only, shown plainly in the UI.

## How it works

```
Webcam -> OpenCV frame -> MediaPipe landmarks -> pose check -> aim ray -> zone hit -> gesture -> Home Assistant API
```

1. **Capture**: OpenCV reads and mirrors each frame.
2. **Track**: MediaPipe returns 21 hand landmarks.
3. **Pose check**: only an index-finger point triggers anything (index extended, other three fingers curled).
4. **Aim**: a ray is cast from the index knuckle through the fingertip. If it crosses a device's zone, that device is "aimed".
5. **Gesture**:
   - `point`: aim held for 1 second.
   - `tap`: hand size grows by about 22% within 0.4 seconds (finger pushed toward the camera).
   - `slide`: pinch or point held over a zone; hand position within the zone sets a
     continuous value (brightness, volume or color hue) in real time. Commands are
     smoothed (sent only on ~3% change or every 300 ms) so the device isn't flooded.
6. **Action**: a REST call to Home Assistant (`/api/services/<domain>/<service>`) runs in a background thread.
   The **Test** button in the web UI sends the command and confirms it by reading the
   device state back — success is never reported unless the device confirmed it.
7. **Safety**: 2.5 second cooldown per device, and the device must be un-aimed before it can fire again.

## Setup

```powershell
pip install -r requirements.txt
$env:HA_TOKEN="your_long_lived_token"      # only if using Home Assistant
python server.py                 # then open http://127.0.0.1:9000
python server.py --host 0.0.0.0  # reachable on your LAN (no auth: trusted networks only)
python gesture_home.py --source "rtsp://user:pw@192.168.1.20:554/stream1"
# tests
.venv\Scripts\python.exe -m pytest tests/
```

The hand model (`hand_landmarker.task`) downloads automatically on first run.

## Web interface

Open `http://127.0.0.1:9000`: live annotated feed, camera source with presets, tuning, add/edit/delete/test devices, and zone drawing by dragging on the video. Changes apply on **Save** (zones save immediately). `gesture_home.py` remains as the desktop-window version.

## Usage (desktop window)

| Key | Action |
|-----|--------|
| `1`, `2`, ... | Calibrate the Nth device in `config.json`: drag a box over it in the video |
| `q` | Quit |

Green box = currently aimed.

## Camera sources

Set `camera.source` in `config.json`, or pass `--source`.

| Source | Value |
|--------|-------|
| Local webcam / USB | `0`, `1`, ... |
| RTSP / CCTV (Tapo, Reolink, Hikvision, Dahua) | `rtsp://user:pw@ip:554/stream1` |
| MJPEG (ESP32-CAM, DroidCam, IP Webcam app, MotionEye) | `http://ip:81/stream` |
| Snapshot-only cameras / HA `camera_proxy` | `snapshot:http://ip/shot.jpg` (auth via `camera.headers`) |
| HLS / RTMP / UDP | `http://.../x.m3u8`, `rtmp://...`, `udp://@:5000` |
| Video file (loops) | `demo.mp4` |
| Screen capture | `screen` or `screen:2` (needs `mss`) |
| Raspberry Pi camera | `picam` (needs `picamera2`) |
| GStreamer pipeline (Jetson, libcamera, NDI) | `gst:<pipeline ending in appsink>` |

Frames are read in a background thread (always newest frame, auto-reconnect). Set `"mirror": false` for ceiling or wall cameras. Zones are written to `devices[].zone` in `config.json`; the legacy `zones_file` is read once at startup for migration only and never written. Use a different `zones_file` per camera only if you have a legacy file to migrate.

## Device backends

Each device in `config.json` has a `gesture` (`point` or `tap`) and a `backend`.

| Backend | Fields |
|---------|--------|
| `ha` | `service`, `entity` |
| `tuya` (local LAN) | `id`, `ip` (or `"Auto"`), `key`, `version` (3.3/3.4/3.5), `dp` (1 for plugs, 20 for older bulbs), `op` |
| `tuya_cloud` | `id`, `region`, `code` (`switch_1` / `switch_led`), `op`; env `TUYA_KEY_ID`, `TUYA_SECRET` |
| `http` | `url`, `method`, `json`, `headers` |
| `cmd` | `command` (shell command, runs via subprocess) |
| `ntfy` | `topic`, `title`, `message`, `priority` |
| `pushover` | `token`, `user`, `message`, `title` (env: `PUSHOVER_TOKEN`, `PUSHOVER_USER`) |
| `slack` | `url` (incoming webhook), `text` |
| `discord` | `url` (webhook), `content` |
| `telegram` | `token` (or env `TELEGRAM_TOKEN`), `chat_id`, `text` |
| `log` | `message` (testing/demo only) |

`op` is `toggle` (default), `on` or `off`.

### Adding a Tuya device

1. `python -m tinytuya wizard`: logs in with your Tuya IoT project and writes `devices.json` (IDs and local keys).
2. `python -m tinytuya scan`: finds each device's LAN IP and version.
3. Add the device to `config.json`:

```json
"bulb": {"gesture": "point", "backend": "tuya", "id": "", "ip": "", "key": "", "version": 3.4, "dp": 20}
```

4. Restart, press its number key, and drag its zone.

## Notes

- The camera must see the devices, or you must map each zone to where the device sits in the frame.
- TV power needs a Home Assistant integration that supports `turn_on` (HDMI-CEC, Wake-on-LAN, Samsung, LG, Android TV).
- Pointing is 2D, so devices on the same line of sight from the camera can be ambiguous.
- If taps misfire, raise `PUSH_RATIO`. If they don't register, lower it.
- Good lighting improves tracking.

## Files

| File | Purpose |
|------|---------|
| `server.py` | Web UI + API |
| `engine.py` | Detection engine (background thread) |
| `index.html` | Web UI |
| `gesture_home.py` | Desktop-window version |
| `sources.py` | Camera source readers |
| `actions.py` | Device backends (HA, Tuya, HTTP, cmd) |
| `config.json` | Camera and device config |
| `zones.json` | Legacy zone file. Read once at startup to migrate `devices[].zone`; never written. Zones are saved to `config.json` (`devices[].zone`). |
| `gesture.py` | Shared detection logic (pointing, aim ray, push, zone drawing) |
| `config.py` | Config load/save/validate + legacy zone migration |
| `requirements.txt` | Runtime dependencies |
| `tests/` | Unit + integration tests (pytest) |

## Related projects

- [Axfff/GestureControlHome](https://github.com/Axfff/GestureControlHome)
- [kinivi/hand-gesture-recognition-mediapipe](https://github.com/kinivi/hand-gesture-recognition-mediapipe)
- [vendotha/gestura](https://github.com/vendotha/gestura)

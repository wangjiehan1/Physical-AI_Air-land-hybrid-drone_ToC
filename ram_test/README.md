# RAM test — live YOLO detection

Live YOLO detection in Python. This is a measurement script, not production code;
the real thing gets rewritten in C++ later.

## Purpose

How much RAM it takes to run the YOLO object detection.

See sections 7 (verification requirements) and 14 (fallback plan) of
[the technical route](../docs/MaixCAM2_1GB_4K_WiFi_Dual_Encoding_Technical_Route_ENGLISH.md).
This script is what decides which of those two we end up building.

## Setup

Do this once, on the board:

1. Download the YOLO11n model package for MaixCAM2 from <https://maixhub.com/model/zoo/453>
2. Put all three files together in `/root/models/`:

```text
yolo11n.mud              <- the only one referenced in code
yolo11n_*_npu.axmodel    <- MaixPy finds these two itself
yolo11n_*_vnpu.axmodel
```

## Run

```bash
python yolo_worker.py
```

It prints a stats line every 2 seconds. Let it run a few minutes, then send back
the output.

## Expected output

Three lines on startup:

```text
model  : /root/models/yolo11n.mud
input  : 640x480
classes: 80
```

These are a load check, not decoration. `input` is read from the `.mud` file rather
than written in code, and `classes: 80` confirms the stock COCO model. If `input`
reports a different resolution, the frame rates below are measuring a different model
and are not comparable.

Then a stats line every 2 seconds:

```text
fps= 18.4  objs= 3  ram=412.31 MB/1.00 GB  cmm=180.25 MB/256.00 MB  npu=64%  temp=52.3C
```

**Those figures illustrate the output format only — nothing has been measured yet.
Getting the real ones is the entire point of running this.**

## Reading the output

| Field  | Meaning |
|--------|---------|
| `fps`  | Frames processed per second over the last interval |
| `objs` | Objects detected in the most recent frame |
| `ram`  | Ordinary Linux memory, used / total |
| `cmm`  | Contiguous media memory, used / total — the separate pool the camera, the H.264/H.265 encoders and the NPU all draw from |
| `npu`  | NPU usage, worst core |
| `temp` | CPU temperature, worst core |

**`cmm` is the number that matters here.** It decides whether dual encoding will
fit alongside YOLO, so it counts for more than the `ram` figure. Watch whether it
keeps climbing — that would mean a memory leak — or holds steady.

## If it fails

The three startup lines double as a progress checkpoint:

| What you see | Where it broke |
|--------------|-----------------|
| Nothing at all | Model failed to load — check the path, and that both `.axmodel` files sit beside the `.mud` |
| Three lines, then a crash | Model loaded fine; the camera or display failed to initialise |
| Three lines, then stats | Running normally |

If it crashes, paste the traceback rather than assuming the whole thing is broken.
This script has never been run on hardware, so a failure is as likely to be in the
stats calls as in the setup.

## Notes

- Boxes are drawn to the board's own LCD, so over a headless SSH session you won't
  see them. The printed stats still work fine.
- Ctrl-C to stop.

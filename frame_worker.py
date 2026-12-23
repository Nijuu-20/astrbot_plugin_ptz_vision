"""Isolated single-shot RTSP decoder. No URLs, passwords, or images in process arguments."""

from __future__ import annotations

import json
import os
import sys
import time
from urllib.parse import quote


def main() -> int:
    # Configure the isolated decoder, never the shared AstrBot environment.
    os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = "rtsp_transport;tcp"
    os.environ["OPENCV_LOG_LEVEL"] = "SILENT"
    os.environ["OPENCV_FFMPEG_LOGLEVEL"] = "-8"
    import cv2

    cv2.setNumThreads(2)
    req = json.loads(sys.stdin.buffer.read(8192))
    host = req["host"]
    user = quote(req["username"], safe="")
    password = quote(req["password"], safe="")
    quality = req["quality"]
    path = "stream2" if quality in ("standard", "motion") else "stream1"
    cap = cv2.VideoCapture()
    try:
        if not cap.open(
            f"rtsp://{user}:{password}@{host}:554/{path}",
            cv2.CAP_FFMPEG,
            [
                cv2.CAP_PROP_OPEN_TIMEOUT_MSEC,
                5500,
                cv2.CAP_PROP_READ_TIMEOUT_MSEC,
                4500,
            ],
        ):
            return 2
        ok, frame = cap.read()
        if not ok or frame is None or not frame.size:
            return 3
        frames = [frame]
        if quality == "motion":
            first = time.monotonic()
            pts = cap.get(cv2.CAP_PROP_POS_MSEC)
            while len(frames) < 3:
                ok, frame = cap.read()
                if not ok or frame is None or not frame.size:
                    return 3
                elapsed = time.monotonic() - first
                # Use presentation timestamps where available, not sleeps on a buffered stream.
                span = (cap.get(cv2.CAP_PROP_POS_MSEC) - pts) / 1000
                if elapsed > 6:
                    return 3
                if (span if 0 < span < 10 else elapsed) >= len(frames):
                    frames.append(frame)
    finally:
        cap.release()
    for frame in frames:
        h, w = frame.shape[:2]
        if not (160 <= w <= 4096 and 90 <= h <= 2304):
            return 4
        if quality == "center":
            frame = frame[h // 4 : (h * 3) // 4, w // 4 : (w * 3) // 4]
            h, w = frame.shape[:2]
        if w > 1600:
            frame = cv2.resize(
                frame, (1600, round(h * 1600 / w)), interpolation=cv2.INTER_AREA
            )
        if cv2.meanStdDev(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY))[1].item() < 1.0:
            return 5
        ok, image = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 88])
        if not ok or len(image) > 2_000_000:
            return 6
        sys.stdout.buffer.write(len(image).to_bytes(4, "big"))
        sys.stdout.buffer.write(image.tobytes())
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        sys.exit(7)

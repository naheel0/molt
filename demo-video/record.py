"""Record the Molt demo scene with Playwright at the desktop screen size.

Usage: python record.py [--width 1536] [--height 864] [--shots]
Produces: molt-demo-<width>x<height>.webm and .mp4 (via ffmpeg)
"""
from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

HERE = Path(__file__).resolve().parent


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--width", type=int, default=1536)
    ap.add_argument("--height", type=int, default=864)
    ap.add_argument("--shots", action="store_true")
    ap.add_argument("--name", default=None)
    args = ap.parse_args()
    width, height = args.width, args.height
    name = args.name or f"molt-demo-{width}x{height}"
    video_dir = HERE / "_video"
    if video_dir.exists():
        shutil.rmtree(video_dir)
    video_dir.mkdir(parents=True)
    shots_dir = HERE / "shots"
    shots_dir.mkdir(exist_ok=True)
    shot_times = [7, 12, 20, 29, 40, 52, 61] if args.shots else []

    html_uri = (HERE / "scene.html").resolve().as_uri()
    errors: list[str] = []
    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            args=["--force-device-scale-factor=1", "--hide-scrollbars", "--disable-lcd-text"],
        )
        ctx = browser.new_context(
            viewport={"width": width, "height": height},
            screen={"width": width, "height": height},
            device_scale_factor=1,
            record_video_dir=str(video_dir),
            record_video_size={"width": width, "height": height},
        )
        page = ctx.new_page()
        page.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))
        page.on("console", lambda m: errors.append(f"console.{m.type}: {m.text}") if m.type == "error" else None)
        page.goto(html_uri)
        start = time.time()
        for shot_at in shot_times:
            remain = shot_at - (time.time() - start)
            if remain > 0:
                page.wait_for_timeout(int(remain * 1000))
            page.screenshot(path=str(shots_dir / f"scene-{shot_at:02d}s.png"))
        page.wait_for_function("window.__done === true", timeout=180000)
        page.wait_for_timeout(500)
        video = page.video
        raw_webm = Path(video.path())
        elapsed = time.time() - start
        page.close()
        ctx.close()
        browser.close()

    webm_out = HERE / f"{name}.webm"
    shutil.copy2(raw_webm, webm_out)
    mp4_out = HERE / f"{name}.mp4"
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg:
        subprocess.run(
            [ffmpeg, "-y", "-loglevel", "error", "-i", str(webm_out),
             "-c:v", "libx264", "-preset", "slow", "-crf", "18", "-pix_fmt", "yuv420p",
             "-r", "30", "-movflags", "+faststart", "-an", str(mp4_out)],
            check=True,
        )
    print(f"elapsed={elapsed:.1f}s errors={errors}")
    print(f"webm={webm_out} ({webm_out.stat().st_size if webm_out.exists() else 0} bytes)")
    if mp4_out.exists():
        print(f"mp4={mp4_out} ({mp4_out.stat().st_size} bytes)")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())

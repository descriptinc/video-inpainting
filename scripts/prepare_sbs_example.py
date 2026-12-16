#!/usr/bin/env python3
"""Pack a side-by-side inpainting render into a gallery example.

    scripts/prepare_sbs_example.py <id> <render.mp4> [<id> <render.mp4> ...]

The render shows the source on the left, with the masked object outlined in
green, and the inpainted output on the right. This writes media/<id>.mp4, the
[source | output | mask] packed video the example player expects (see
prepare_example.sh), and media/posters/<id>.jpg:

- mask: each green outline filled in, plus wherever the output differs from the
  source inside that outline's convex hull (so outlines that run off the frame
  still fill), merged with the previous frame's mask to keep it from flickering
- source: the left panel with the outline painted out using the right panel,
  which matches the source outside the edit

Panels are 960px on the long side, retimed to 30fps; audio comes from the render.
"""

import os
import subprocess
import sys

import cv2
import numpy as np

FPS = 30
PANEL_LONG = 960


def disk(r):
    return cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (r, r))


def fill_holes(m):
    h, w = m.shape
    reach = m.copy()
    cv2.floodFill(reach, np.zeros((h + 2, w + 2), np.uint8), (0, 0), 255)
    return cv2.bitwise_or(m, cv2.bitwise_not(reach))


def outline(src):
    hsv = cv2.cvtColor(src, cv2.COLOR_BGR2HSV)
    return cv2.morphologyEx(cv2.inRange(hsv, (45, 120, 120), (80, 255, 255)), cv2.MORPH_CLOSE, disk(7))


def mask_for(src, out, green):
    hull = np.zeros_like(green)
    n, lab, stats, _ = cv2.connectedComponentsWithStats(cv2.dilate(green, disk(9)))
    for i in range(1, n):
        if stats[i, cv2.CC_STAT_AREA] < 150:
            continue
        pts = np.column_stack(np.where(lab == i))[:, ::-1].astype(np.int32)
        cv2.fillConvexPoly(hull, cv2.convexHull(pts), 255)
    diff = cv2.absdiff(cv2.GaussianBlur(src, (7, 7), 0), cv2.GaussianBlur(out, (7, 7), 0)).max(axis=2)
    changed = cv2.bitwise_and(((diff > 40) * 255).astype(np.uint8), hull)
    m = cv2.bitwise_or(cv2.bitwise_or(fill_holes(green), changed), green)
    m = fill_holes(cv2.morphologyEx(m, cv2.MORPH_CLOSE, disk(15)))
    m = cv2.morphologyEx(m, cv2.MORPH_OPEN, disk(5))
    return cv2.dilate(m, disk(5))


def probe_size(path):
    out = subprocess.check_output([
        'ffprobe', '-v', 'error', '-select_streams', 'v:0',
        '-show_entries', 'stream=width,height', '-of', 'csv=p=0:s=x', path,
    ], text=True)
    w, h = out.strip().split('x')
    return int(w), int(h)


def pack(id_, render, root):
    w, h = probe_size(render)
    pw, ph = w // 2, h
    if pw >= ph:
        ow, oh = PANEL_LONG, round(PANEL_LONG * ph / pw / 2) * 2
    else:
        oh, ow = PANEL_LONG, round(PANEL_LONG * pw / ph / 2) * 2
    dest = os.path.join(root, 'media', f'{id_}.mp4')

    reader = subprocess.Popen([
        'ffmpeg', '-v', 'error', '-i', render, '-vf', f'fps={FPS}',
        '-f', 'rawvideo', '-pix_fmt', 'bgr24', '-',
    ], stdout=subprocess.PIPE)
    writer = subprocess.Popen([
        'ffmpeg', '-v', 'error', '-y',
        '-f', 'rawvideo', '-pix_fmt', 'bgr24', '-s', f'{ow * 3}x{oh}', '-r', str(FPS), '-i', '-',
        '-i', render, '-map', '0:v', '-map', '1:a?', '-shortest',
        '-c:v', 'libx264', '-preset', 'medium', '-crf', '22', '-profile:v', 'high', '-pix_fmt', 'yuv420p',
        '-c:a', 'aac', '-b:a', '128k', '-movflags', '+faststart', dest,
    ], stdin=subprocess.PIPE)

    frame_bytes = w * h * 3
    prev = None
    frames = 0
    while True:
        buf = reader.stdout.read(frame_bytes)
        if len(buf) < frame_bytes:
            break
        frame = np.frombuffer(buf, np.uint8).reshape(h, w, 3)
        src, out = frame[:, :pw], frame[:, pw:pw * 2]
        green = outline(src)
        m = mask_for(src, out, green)
        mask = m if prev is None else cv2.bitwise_or(m, prev)
        prev = m
        clean = src.copy()
        line = cv2.dilate(green, disk(5)) > 0
        clean[line] = out[line]
        panels = [cv2.resize(p, (ow, oh), interpolation=cv2.INTER_AREA) for p in (clean, out)]
        panels.append(cv2.cvtColor(cv2.resize(mask, (ow, oh), interpolation=cv2.INTER_AREA), cv2.COLOR_GRAY2BGR))
        writer.stdin.write(np.hstack(panels).tobytes())
        frames += 1
    writer.stdin.close()
    if reader.wait() != 0 or writer.wait() != 0:
        raise RuntimeError(f'ffmpeg failed packing {render}')

    poster = os.path.join(root, 'media', 'posters', f'{id_}.jpg')
    subprocess.check_call([
        'ffmpeg', '-v', 'error', '-y', '-ss', f'{frames / FPS / 3:.2f}', '-i', dest,
        '-frames:v', '1', '-q:v', '4', poster,
    ])
    print(f'packed {dest} ({frames} frames, panel {ow}x{oh})')


def main(args):
    if not args or len(args) % 2:
        sys.exit(__doc__)
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    os.makedirs(os.path.join(root, 'media', 'posters'), exist_ok=True)
    for id_, render in zip(args[::2], args[1::2]):
        pack(id_, os.path.abspath(render), root)


if __name__ == '__main__':
    main(sys.argv[1:])

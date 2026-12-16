#!/usr/bin/env python3
"""Pack an inpainting example for the gallery from a source and its renders.

    scripts/prepare_sbs_example.py <id> <source.mp4> <render.mp4> [<render.mp4> ...]

Each render shows the source on the left, with the selected subject outlined in
green, and the inpainted output on the right. Several renders of the same source
(say, an erase and a replace of one subject) pack into one example. This writes
media/<id>.mp4, the video the example player expects, with panels
[source | output 1 | ... | output N | mask], and media/posters/<id>.jpg:

- source: the clean source video, untouched
- outputs: the right half of each render, in the order given
- mask: each render's green outline filled in, plus wherever its output differs
  from the source inside that outline's convex hull (so outlines that run off
  the frame still fill), unioned across renders and merged with the previous
  frame's mask to keep it from flickering

Panels are 960px on the long side, retimed to 30fps. The result has no audio.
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


def outline(outlined):
    hsv = cv2.cvtColor(outlined, cv2.COLOR_BGR2HSV)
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


def reader(path, vf):
    return subprocess.Popen([
        'ffmpeg', '-v', 'error', '-i', path, '-vf', vf, '-f', 'rawvideo', '-pix_fmt', 'bgr24', '-',
    ], stdout=subprocess.PIPE)


def read_frame(proc, w, h):
    buf = proc.stdout.read(w * h * 3)
    if len(buf) < w * h * 3:
        return None
    return np.frombuffer(buf, np.uint8).reshape(h, w, 3)


def pack(id_, source, renders, root):
    rw, rh = probe_size(renders[0])
    pw, ph = rw // 2, rh
    if pw >= ph:
        ow, oh = PANEL_LONG, round(PANEL_LONG * ph / pw / 2) * 2
    else:
        oh, ow = PANEL_LONG, round(PANEL_LONG * pw / ph / 2) * 2
    panels = len(renders) + 2
    dest = os.path.join(root, 'media', f'{id_}.mp4')

    src_proc = reader(source, f'fps={FPS},scale={pw}:{ph}')
    render_procs = [reader(r, f'fps={FPS}') for r in renders]
    writer = subprocess.Popen([
        'ffmpeg', '-v', 'error', '-y',
        '-f', 'rawvideo', '-pix_fmt', 'bgr24', '-s', f'{ow * panels}x{oh}', '-r', str(FPS), '-i', '-',
        '-c:v', 'libx264', '-preset', 'medium', '-crf', '22', '-profile:v', 'high', '-pix_fmt', 'yuv420p',
        '-an', '-movflags', '+faststart', dest,
    ], stdin=subprocess.PIPE)

    def shrink(img):
        return cv2.resize(img, (ow, oh), interpolation=cv2.INTER_AREA)

    prev = None
    frames = 0
    while True:
        src = read_frame(src_proc, pw, ph)
        rendered = [read_frame(p, rw, rh) for p in render_procs]
        if src is None or any(r is None for r in rendered):
            break
        outs = [r[:, pw:pw * 2] for r in rendered]
        m = np.zeros((ph, pw), np.uint8)
        for r, out in zip(rendered, outs):
            m = cv2.bitwise_or(m, mask_for(src, out, outline(r[:, :pw])))
        mask = m if prev is None else cv2.bitwise_or(m, prev)
        prev = m
        row = [shrink(src)] + [shrink(o) for o in outs] + [cv2.cvtColor(shrink(mask), cv2.COLOR_GRAY2BGR)]
        writer.stdin.write(np.hstack(row).tobytes())
        frames += 1
    writer.stdin.close()
    for p in [src_proc] + render_procs:
        p.stdout.close()
        p.wait()
    if writer.wait() != 0:
        raise RuntimeError(f'ffmpeg failed packing {id_}')

    poster = os.path.join(root, 'media', 'posters', f'{id_}.jpg')
    subprocess.check_call([
        'ffmpeg', '-v', 'error', '-y', '-ss', f'{frames / FPS / 3:.2f}', '-i', dest,
        '-frames:v', '1', '-q:v', '4', poster,
    ])
    print(f'packed {dest} ({frames} frames, {panels} panels of {ow}x{oh})')


def main(args):
    if len(args) < 3:
        sys.exit(__doc__)
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    os.makedirs(os.path.join(root, 'media', 'posters'), exist_ok=True)
    pack(args[0], os.path.abspath(args[1]), [os.path.abspath(r) for r in args[2:]], root)


if __name__ == '__main__':
    main(sys.argv[1:])

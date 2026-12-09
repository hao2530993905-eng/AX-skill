#!/usr/bin/env python3
"""Screenshot measurement and B baseline/replay visual diagnostics, adapted from the original Skill."""

import argparse
from collections import Counter
import json
import math
import re
import struct
import subprocess
import sys
import tempfile
import zlib
from pathlib import Path

from common import evidence_path, now, read_json, write_json

PNG_SIG = b"\x89PNG\r\n\x1a\n"


class ImageError(ValueError):
    pass


# ------------------------------------------------------------------ PNG 解码/编码


def _paeth(a, b, c):
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


def _unfilter(raw, height, stride, bpp):
    rows = []
    prev = bytearray(stride)
    pos = 0
    for _ in range(height):
        if pos + 1 + stride > len(raw):
            raise ImageError("PNG 图像数据截断")
        ftype = raw[pos]
        line = bytearray(raw[pos + 1:pos + 1 + stride])
        pos += 1 + stride
        if ftype == 1:
            for i in range(bpp, stride):
                line[i] = (line[i] + line[i - bpp]) & 0xFF
        elif ftype == 2:
            for i in range(stride):
                line[i] = (line[i] + prev[i]) & 0xFF
        elif ftype == 3:
            for i in range(stride):
                left = line[i - bpp] if i >= bpp else 0
                line[i] = (line[i] + ((left + prev[i]) >> 1)) & 0xFF
        elif ftype == 4:
            for i in range(stride):
                left = line[i - bpp] if i >= bpp else 0
                upleft = prev[i - bpp] if i >= bpp else 0
                line[i] = (line[i] + _paeth(left, prev[i], upleft)) & 0xFF
        elif ftype != 0:
            raise ImageError(f"不支持的 PNG 过滤类型：{ftype}")
        rows.append(line)
        prev = line
    return rows


def _samples(line, width, channels, depth):
    n = width * channels
    if depth == 8:
        return list(line[:n])
    if depth == 16:
        return [line[2 * i] for i in range(n)]
    out = []
    per_byte = 8 // depth
    mask = (1 << depth) - 1
    for byte in line:
        for k in range(per_byte):
            shift = 8 - depth * (k + 1)
            out.append((byte >> shift) & mask)
            if len(out) == n:
                return out
    return out


def _over_white(r, g, b, a):
    if a == 255:
        return (r, g, b)
    inv = 255 - a
    return ((r * a + 255 * inv) // 255, (g * a + 255 * inv) // 255, (b * a + 255 * inv) // 255)


def _decode_png_bytes(data, label):
    if data[:8] != PNG_SIG:
        raise ImageError(f"不是有效的 PNG 文件：{label}")
    pos = 8
    ihdr = None
    plte = None
    trns = None
    idat = []
    while pos + 8 <= len(data):
        length = struct.unpack(">I", data[pos:pos + 4])[0]
        ctype = data[pos + 4:pos + 8]
        chunk = data[pos + 8:pos + 8 + length]
        pos += 12 + length
        if ctype == b"IHDR":
            ihdr = struct.unpack(">IIBBBBB", chunk)
        elif ctype == b"PLTE":
            plte = [tuple(chunk[i:i + 3]) for i in range(0, len(chunk), 3)]
        elif ctype == b"tRNS":
            trns = chunk
        elif ctype == b"IDAT":
            idat.append(chunk)
        elif ctype == b"IEND":
            break
    if ihdr is None:
        raise ImageError(f"PNG 缺少 IHDR：{label}")
    width, height, depth, color, _comp, _filt, interlace = ihdr
    if interlace:
        raise ImageError(f"不支持隔行扫描 PNG：{label}（可用 sips -s format png 重新导出）")
    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}.get(color)
    if channels is None or depth not in (1, 2, 4, 8, 16):
        raise ImageError(f"不支持的 PNG 颜色/位深：{color}/{depth}")
    if color == 3 and plte is None:
        raise ImageError("索引色 PNG 缺少调色板")
    bits = depth * channels
    bpp = max(1, bits // 8)
    stride = (width * bits + 7) // 8
    raw = zlib.decompress(b"".join(idat))
    lines = _unfilter(raw, height, stride, bpp)
    scale = 255 // ((1 << depth) - 1) if depth < 8 else 1
    alpha_pal = list(trns) if (color == 3 and trns) else []
    rows = []
    for line in lines:
        s = _samples(line, width, channels, depth)
        row = []
        if color == 0:
            for v in s:
                g = v * scale
                row.append((g, g, g))
        elif color == 2:
            for i in range(0, len(s), 3):
                row.append((s[i], s[i + 1], s[i + 2]))
        elif color == 3:
            for idx in s:
                r, g, b = plte[idx] if idx < len(plte) else (0, 0, 0)
                a = alpha_pal[idx] if idx < len(alpha_pal) else 255
                row.append(_over_white(r, g, b, a))
        elif color == 4:
            for i in range(0, len(s), 2):
                g = s[i]
                row.append(_over_white(g, g, g, s[i + 1]))
        else:
            for i in range(0, len(s), 4):
                row.append(_over_white(s[i], s[i + 1], s[i + 2], s[i + 3]))
        rows.append(row)
    return width, height, rows


def read_image(path):
    """读取 PNG 或通过 macOS sips 透明解码 JPEG/HEIC/WebP。返回 (width, height, rows)。"""
    file_path = Path(path).expanduser().resolve()
    if not file_path.is_file():
        raise ImageError(f"截图文件不存在：{file_path}")
    data = file_path.read_bytes()
    if data[:8] == PNG_SIG:
        try:
            return _decode_png_bytes(data, str(file_path))
        except ImageError:
            if sys.platform != "darwin":
                raise
    if sys.platform != "darwin":
        raise ImageError(f"当前平台仅原生支持非隔行 PNG：{file_path}")
    with tempfile.TemporaryDirectory(prefix="visual-diff-sips-") as tmp:
        converted = Path(tmp) / "converted.png"
        result = subprocess.run(
            ["sips", "-s", "format", "png", str(file_path), "--out", str(converted)],
            capture_output=True, text=True, check=False,
        )
        if result.returncode != 0 or not converted.is_file():
            raise ImageError(f"sips 无法转换图片 {file_path}：{result.stderr.strip() or result.stdout.strip()}")
        return _decode_png_bytes(converted.read_bytes(), str(file_path))


def write_png(path, width, height, rows, *, dpi=None):
    raw = bytearray()
    for row in rows:
        raw.append(0)
        for r, g, b in row:
            raw.extend((r, g, b))

    def chunk(kind, body):
        crc = zlib.crc32(kind + body) & 0xFFFFFFFF
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    phys = b""
    if dpi is not None and dpi > 0:
        ppu = max(1, int(round(float(dpi) / 0.0254)))
        phys = chunk(b"pHYs", struct.pack(">IIB", ppu, ppu, 1))
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(PNG_SIG + chunk(b"IHDR", ihdr) + phys + chunk(b"IDAT", zlib.compress(bytes(raw), 6)) + chunk(b"IEND", b""))


# ------------------------------------------------------------------ 截图缩放倍数自动推断


def _snap_scale(raw_scale):
    if not (isinstance(raw_scale, (int, float)) and not isinstance(raw_scale, bool)):
        return None
    val = float(raw_scale)
    if not math.isfinite(val) or val <= 0:
        return None
    nearest = round(val)
    if nearest >= 1 and abs(val - nearest) <= 0.03:
        return float(nearest)
    return round(val, 6)


def _png_phys_scale(data):
    """Infer scale factor from PNG pHYs chunk (144 DPI -> 2.0, 72 DPI -> 1.0)."""
    if data[:8] != PNG_SIG:
        return None
    pos = 8
    while pos + 8 <= len(data):
        length = struct.unpack(">I", data[pos:pos + 4])[0]
        ctype = data[pos + 4:pos + 8]
        chunk = data[pos + 8:pos + 8 + length]
        pos += 12 + length
        if ctype == b"pHYs" and length == 9:
            ppu_x, _ppu_y, unit = struct.unpack(">IIB", chunk)
            if unit == 1 and ppu_x > 0:
                return _snap_scale((ppu_x * 0.0254) / 72.0)
            return None
        if ctype in (b"IDAT", b"IEND"):
            break
    return None


def _jpeg_jfif_scale(data):
    """Infer scale factor from JPEG JFIF APP0 density header (units 1=DPI, 2=DPCM)."""
    if data[:2] != b"\xff\xd8":
        return None
    pos = 2
    n = len(data)
    while pos + 4 <= n:
        if data[pos] != 0xFF:
            break
        while pos < n and data[pos] == 0xFF:
            pos += 1
        if pos >= n:
            break
        marker = data[pos]
        pos += 1
        if marker in (0xD8, 0xD9) or (0xD0 <= marker <= 0xD7) or marker == 0x01:
            continue
        if marker == 0xDA:  # Start of Scan
            break
        if pos + 2 > n:
            break
        seg_len = struct.unpack(">H", data[pos:pos + 2])[0]
        if seg_len < 2 or pos + seg_len > n:
            break
        seg = data[pos + 2:pos + seg_len]
        pos += seg_len
        if marker == 0xE0 and len(seg) >= 12 and seg[:5] == b"JFIF\x00":
            units = seg[7]
            xdensity = struct.unpack(">H", seg[8:10])[0]
            if units == 1 and xdensity >= 36:
                return _snap_scale(xdensity / 72.0)
            if units == 2 and xdensity >= 14:
                return _snap_scale((xdensity * 2.54) / 72.0)
    return None


def _sips_dpi_scale(file_path):
    """Fallback DPI inspection via macOS sips for non-PNG formats lacking JFIF headers."""
    if sys.platform != "darwin":
        return None
    try:
        result = subprocess.run(
            ["sips", "-g", "dpiWidth", str(file_path)],
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0 or not result.stdout:
        return None
    match = re.search(r"dpiWidth:\s*([0-9]+(?:\.[0-9]+)?)", result.stdout)
    if not match:
        return None
    try:
        dpi = float(match.group(1))
    except ValueError:
        return None
    if dpi < 18.0:
        return None
    return _snap_scale(dpi / 72.0)


def _extract_scale_from_ax_doc(doc, file_path, *, width_px=None, height_px=None, screenshot_index=None):
    """Extract capture_scale (or window bounds ratio) for `file_path` from an AX dump JSON object."""
    if not isinstance(doc, dict):
        return None, None
    win_match = re.fullmatch(r"window-(\d+)\.(?:png|jpe?g|webp|heic)", file_path.name, re.I)
    win_id = int(win_match.group(1)) if win_match else None

    def pick_entry(entries):
        if not isinstance(entries, list) or not entries:
            return None
        dict_entries = [e for e in entries if isinstance(e, dict)]
        if not dict_entries:
            return None
        for entry in dict_entries:
            cap_path = entry.get("capture_path")
            if isinstance(cap_path, str) and cap_path.strip():
                try:
                    if Path(cap_path).expanduser().resolve() == file_path:
                        return entry
                except OSError:
                    pass
                if Path(cap_path).name == file_path.name:
                    return entry
        if win_id is not None:
            for entry in dict_entries:
                if entry.get("id") == win_id:
                    return entry
        if screenshot_index is not None and 0 <= screenshot_index < len(dict_entries):
            return dict_entries[screenshot_index]
        if len(dict_entries) == 1:
            return dict_entries[0]
        return None

    matched = pick_entry(doc.get("captured_windows")) or pick_entry(doc.get("windows"))
    if matched is not None:
        cap_scale = _snap_scale(matched.get("capture_scale"))
        if cap_scale is not None:
            return cap_scale, "ax_metadata"
        bounds = matched.get("bounds")
        if isinstance(bounds, dict) and width_px and height_px:
            bw = bounds.get("Width")
            bh = bounds.get("Height")
            if isinstance(bw, (int, float)) and isinstance(bh, (int, float)) and bw > 0 and bh > 0:
                sx = float(width_px) / float(bw)
                sy = float(height_px) / float(bh)
                if sx > 0 and sy > 0 and abs(sx - sy) / max(sx, sy) <= 0.05:
                    inferred = _snap_scale((sx + sy) / 2.0)
                    if inferred is not None:
                        return inferred, "ax_window_bounds"

    top_scale = _snap_scale(doc.get("capture_scale"))
    if top_scale is not None:
        return top_scale, "ax_metadata"
    return None, None


def _infer_ax_capture_scale(file_path, *, width_px=None, height_px=None, project=None):
    """Look up AX capture metadata from sibling JSON files or project exploration records."""
    candidates = [
        file_path.with_suffix(".json"),
        file_path.parent / f"{file_path.stem}.ax.json",
        file_path.parent / "ax.json",
    ]
    ax_globs = sorted(file_path.parent.glob("*.ax.json"))
    if len(ax_globs) == 1:
        candidates.append(ax_globs[0])

    seen = set()
    for cand in candidates:
        if cand in seen or not cand.is_file():
            continue
        seen.add(cand)
        try:
            doc = read_json(cand)
        except (OSError, ValueError):
            continue
        scale, source = _extract_scale_from_ax_doc(doc, file_path, width_px=width_px, height_px=height_px)
        if scale is not None:
            return scale, source

    project_root = Path(project).expanduser().resolve() if project else None
    if project_root is None:
        for parent in file_path.parents:
            if parent.name == "replica" and (parent / "exploration.json").is_file():
                project_root = parent.parent
                break
    if project_root is not None:
        exp_file = project_root / "replica" / "exploration.json"
        ev_file = project_root / "replica" / "evidence.json"
        if exp_file.is_file() and ev_file.is_file():
            try:
                exp = read_json(exp_file)
                ev_items = read_json(ev_file).get("items") or {}
            except (OSError, ValueError):
                exp, ev_items = {}, {}
            matched_ev_id = None
            for ev_id, item in ev_items.items():
                if not isinstance(item, dict) or not item.get("path"):
                    continue
                try:
                    if evidence_path(project_root, item["path"]).resolve() == file_path:
                        matched_ev_id = ev_id
                        break
                except (OSError, ValueError):
                    continue
            if matched_ev_id:
                for cap in (exp.get("captures") or {}).values():
                    if not isinstance(cap, dict):
                        continue
                    shots = cap.get("screenshots") or []
                    if matched_ev_id not in shots or not cap.get("ax"):
                        continue
                    shot_idx = shots.index(matched_ev_id)
                    ax_item = ev_items.get(cap["ax"]) or (exp.get("materials") or {}).get(cap["ax"])
                    if not isinstance(ax_item, dict) or not ax_item.get("path"):
                        continue
                    try:
                        ax_path = evidence_path(project_root, ax_item["path"]).resolve()
                        if ax_path.is_file():
                            ax_doc = read_json(ax_path)
                            scale, source = _extract_scale_from_ax_doc(
                                ax_doc,
                                file_path,
                                width_px=width_px,
                                height_px=height_px,
                                screenshot_index=shot_idx,
                            )
                            if scale is not None:
                                return scale, source
                    except (OSError, ValueError):
                        continue
    return None, None


def infer_image_scale(path, *, width_px=None, height_px=None, project=None):
    """Infer true pixel-to-point capture scale for an image file.

    Resolution order:
      1. Sibling or project AX capture JSON metadata (`capture_scale`, fallback window bounds).
      2. PNG `pHYs` DPI metadata (144 DPI = 2.0x Retina, 72 DPI = 1.0x) or JPEG JFIF DPI.
      3. macOS `sips` DPI for non-PNG images lacking JFIF headers.
      4. Safe default `1.0` (`default_1x`) so 1x `ax.swift` captures are never halved.
    """
    file_path = Path(path).expanduser().resolve()
    ax_scale, ax_source = _infer_ax_capture_scale(
        file_path, width_px=width_px, height_px=height_px, project=project
    )
    if ax_scale is not None:
        return ax_scale, ax_source

    try:
        data = file_path.read_bytes()
    except OSError:
        return 1.0, "default_1x"

    if data[:8] == PNG_SIG:
        phys_scale = _png_phys_scale(data)
        if phys_scale is not None:
            return phys_scale, "png_phys"
        return 1.0, "default_1x"

    if data[:2] == b"\xff\xd8":
        jfif_scale = _jpeg_jfif_scale(data)
        if jfif_scale is not None:
            return jfif_scale, "jpeg_jfif"

    sips_scale = _sips_dpi_scale(file_path)
    if sips_scale is not None:
        return sips_scale, "image_dpi"

    return 1.0, "default_1x"


# ------------------------------------------------------------------ 图像分析与对比


def crop_image(img, region, scale=1.0):
    w, h, rows = img
    x0 = max(0, min(w - 1, int(round(region[0] * scale))))
    y0 = max(0, min(h - 1, int(round(region[1] * scale))))
    x1 = max(x0 + 1, min(w, int(round((region[0] + region[2]) * scale))))
    y1 = max(y0 + 1, min(h, int(round((region[1] + region[3]) * scale))))
    return x1 - x0, y1 - y0, [row[x0:x1] for row in rows[y0:y1]]


def resize_rows(rows, width, height, new_w, new_h):
    xs = [min(width - 1, int(x * width / new_w)) for x in range(new_w)]
    ys = [min(height - 1, int(y * height / new_h)) for y in range(new_h)]
    return [[rows[y][x] for x in xs] for y in ys]


def scale_to_width(img, target_width):
    w, h, rows = img
    if target_width <= 0 or w == target_width:
        return w, h, rows
    new_h = max(1, int(round(h * target_width / float(w))))
    return target_width, new_h, resize_rows(rows, w, h, target_width, new_h)


def is_blank_image(img, tolerance=4):
    """检测截图是否为单色白屏/黑屏（无有效内容渲染）。"""
    w, h, rows = img
    if w == 0 or h == 0:
        return True
    first = rows[0][0]
    step_y = max(1, h // 64)
    step_x = max(1, w // 64)
    for y in range(0, h, step_y):
        row = rows[y]
        for x in range(0, w, step_x):
            p = row[x]
            if max(abs(p[0] - first[0]), abs(p[1] - first[1]), abs(p[2] - first[2])) > tolerance:
                return False
    return True


def _to_gray(rows):
    return [[(299 * r + 587 * g + 114 * b) // 1000 for r, g, b in row] for row in rows]


def _edge_map(gray_rows, threshold):
    h = len(gray_rows)
    w = len(gray_rows[0]) if h else 0
    out = []
    for y in range(h):
        row = gray_rows[y]
        below = gray_rows[y + 1] if y + 1 < h else row
        line = []
        for x in range(w):
            right = row[x + 1] if x + 1 < w else row[x]
            line.append(1 if abs(right - row[x]) + abs(below[x] - row[x]) > threshold else 0)
        out.append(line)
    return out


def _group_regions(flags, n_rows, n_cols):
    seen = set()
    regions = []
    for r in range(n_rows):
        for c in range(n_cols):
            if not flags[r][c] or (r, c) in seen:
                continue
            stack = [(r, c)]
            seen.add((r, c))
            cells = []
            while stack:
                cr, cc = stack.pop()
                cells.append((cr, cc))
                for nr, nc in ((cr + 1, cc), (cr - 1, cc), (cr, cc + 1), (cr, cc - 1)):
                    if 0 <= nr < n_rows and 0 <= nc < n_cols and flags[nr][nc] and (nr, nc) not in seen:
                        seen.add((nr, nc))
                        stack.append((nr, nc))
            rs = [x[0] for x in cells]
            cs = [x[1] for x in cells]
            regions.append((min(rs), min(cs), max(rs), max(cs), len(cells)))
    regions.sort(key=lambda item: -item[4])
    return regions


def _where(r0, c0, r1, c1, n_rows, n_cols):
    mid_r = (r0 + r1) / 2.0 / max(1, n_rows - 1) if n_rows > 1 else 0.5
    mid_c = (c0 + c1) / 2.0 / max(1, n_cols - 1) if n_cols > 1 else 0.5
    v = "top" if mid_r < 0.34 else ("bottom" if mid_r > 0.66 else "middle")
    hz = "left" if mid_c < 0.34 else ("right" if mid_c > 0.66 else "center")
    return f"{v} {hz}"


def verdict_for(score, height_delta_pct=0.0):
    if score >= 90.0:
        base = "matches"
    elif score >= 75.0:
        base = "close"
    elif score >= 50.0:
        base = "partly"
    else:
        base = "different"
    abs_delta = abs(float(height_delta_pct))
    if abs_delta >= 50.0:
        cap = "different"
    elif abs_delta >= 25.0:
        cap = "partly"
    elif abs_delta > 10.0:
        cap = "close"
    else:
        return base
    order = ("different", "partly", "close", "matches")
    return order[min(order.index(base), order.index(cap))]


def compare_images(img_a, img_b, mode="both", width=480, cols=12, tolerance=24, edge_threshold=40):
    """对比两张图。返回 (report_dict, diff_rows, side_by_side_rows, overlay_rows)。"""
    wa, ha, _ = img_a
    wb, hb, _ = img_b
    blank_a = is_blank_image(img_a)
    blank_b = is_blank_image(img_b)
    target = min(width, wa, wb) if width > 0 else min(wa, wb)
    a = scale_to_width(img_a, target)
    b = scale_to_width(img_b, target)
    w = target
    h = min(a[1], b[1])
    max_h = max(a[1], b[1])
    height_overlap_ratio = h / float(max_h) if max_h > 0 else 1.0
    ra = a[2][:h]
    rb = b[2][:h]
    height_delta = (b[1] - a[1]) / float(a[1]) * 100.0 if a[1] else 0.0
    to_orig = wa / float(w) if w else 1.0

    ga = _to_gray(ra)
    gb = _to_gray(rb)

    # 1) 像素对比 + 50% 叠图 + 并排图
    pixel_changed = 0
    pixel_flags = []
    pixel_diff_img = [[(200 + v // 5,) * 3 for v in row] for row in ga]
    overlay_img = []
    side_img = []
    for y in range(h):
        fr = []
        ov_row = []
        row_a, row_b = ra[y], rb[y]
        side_img.append(list(row_a) + list(row_b))
        for x in range(w):
            pa, pb = row_a[x], row_b[x]
            ov_row.append(((pa[0] + pb[0]) // 2, (pa[1] + pb[1]) // 2, (pa[2] + pb[2]) // 2))
            delta = max(abs(pa[0] - pb[0]), abs(pa[1] - pb[1]), abs(pa[2] - pb[2]))
            hit = delta > tolerance
            fr.append(hit)
            if hit:
                pixel_changed += 1
                pixel_diff_img[y][x] = (230, 40, 40)
        pixel_flags.append(fr)
        overlay_img.append(ov_row)
    uncompared_px = w * max(0, max_h - h)
    total_union_px = max(1, w * max_h)
    pixel_diff_pct = round((pixel_changed + uncompared_px) / float(total_union_px) * 100.0, 2)
    overlap_total_px = max(1, w * h)
    overlap_pixel_score = 100.0 - (pixel_changed / float(overlap_total_px) * 100.0)
    pixel_score = round(overlap_pixel_score * height_overlap_ratio, 1)

    # 2) Edge-Map 结构布局对比（忽略品牌/暗黑模式换色）
    ea = _edge_map(ga, edge_threshold)
    eb = _edge_map(gb, edge_threshold)
    cell = max(1, w // cols)
    n_rows = int(math.ceil(h / float(cell)))
    layout_flags = [[False] * cols for _ in range(n_rows)]
    layout_diff_img = [[(200 + v // 5,) * 3 for v in row] for row in ga]
    sims = []
    for r in range(n_rows):
        for c in range(cols):
            y0, y1 = r * cell, min(h, (r + 1) * cell)
            x0, x1 = c * cell, min(w, (c + 1) * cell)
            area = (y1 - y0) * (x1 - x0)
            if area <= 0:
                continue
            da = sum(sum(ea[y][x0:x1]) for y in range(y0, y1)) / float(area)
            db = sum(sum(eb[y][x0:x1]) for y in range(y0, y1)) / float(area)
            top = max(da, db)
            if top < 0.01:
                continue
            sim = 1.0 - abs(da - db) / top
            sims.append(sim)
            if sim < 0.6:
                layout_flags[r][c] = True
                for y in range(y0, y1):
                    for x in range(x0, x1):
                        g0 = layout_diff_img[y][x][0]
                        layout_diff_img[y][x] = (min(255, g0 + 30), g0 // 3, g0 // 3)
    overlap_layout_score = (100.0 * sum(sims) / len(sims)) if sims else 100.0
    layout_score = round(overlap_layout_score * height_overlap_ratio, 1)

    # 选择主评分与主 diff 图
    if mode == "pixel":
        primary_score = pixel_score
        diff_img = pixel_diff_img
        region_flags = [[False] * cols for _ in range(n_rows)]
        for r in range(n_rows):
            for c in range(cols):
                y0, y1 = r * cell, min(h, (r + 1) * cell)
                x0, x1 = c * cell, min(w, (c + 1) * cell)
                area = (y1 - y0) * (x1 - x0)
                hits = sum(sum(pixel_flags[y][x0:x1]) for y in range(y0, y1))
                region_flags[r][c] = area > 0 and hits / float(area) > 0.02
    else:
        primary_score = layout_score
        diff_img = layout_diff_img if mode == "layout" else pixel_diff_img
        region_flags = layout_flags

    regions = []
    for r0, c0, r1, c1, count in _group_regions(region_flags, len(region_flags), cols):
        rx = int(c0 * cell * to_orig)
        ry = int(r0 * cell * to_orig)
        regions.append({
            "x": rx,
            "y": ry,
            "w": min(wa - rx, int((c1 - c0 + 1) * cell * to_orig)),
            "h": min(ha - ry, int((r1 - r0 + 1) * cell * to_orig)),
            "cells": count,
            "where": _where(r0, c0, r1, c1, len(region_flags), cols),
        })
    if max_h > h and abs(height_delta) > 5.0:
        ry = int(h * to_orig)
        extra_rows = max(1, int(math.ceil((max_h - h) / float(cell))))
        if a[1] > h:
            regions.append({
                "x": 0,
                "y": ry,
                "w": wa,
                "h": max(1, ha - ry),
                "cells": extra_rows * cols,
                "where": "bottom truncated",
            })
        else:
            regions.append({
                "x": 0,
                "y": ry,
                "w": wa,
                "h": max(1, int(round((b[1] - h) * to_orig))),
                "cells": extra_rows * cols,
                "where": "bottom overflow",
            })

    report = {
        "schema_version": 1,
        "mode": mode,
        "original": {"width": wa, "height": ha, "blank": blank_a},
        "clone": {"width": wb, "height": hb, "blank": blank_b},
        "compared_at": {"width": w, "height": h},
        "height_delta_pct": round(height_delta, 1),
        "height_overlap_ratio": round(height_overlap_ratio, 4),
        "score": primary_score,
        "layout_score": layout_score,
        "pixel_score": pixel_score,
        "pixel_diff_pct": pixel_diff_pct,
        "changed_pixels": pixel_changed + uncompared_px,
        "verdict": "blank" if blank_b else verdict_for(primary_score, height_delta_pct=height_delta),
        "regions": regions,
    }
    return report, diff_img, side_img, overlay_img


# ------------------------------------------------------------------ 纯 Python 截图数值测量


def _measure_hex(color):
    return f"#{color[0]:02X}{color[1]:02X}{color[2]:02X}"


def _measure_dist(a, b):
    return max(abs(a[0] - b[0]), abs(a[1] - b[1]), abs(a[2] - b[2]))


def _measure_px(text_val, scale):
    try:
        value = float(text_val)
    except ValueError as err:
        raise ValueError(f"无效数值参数：{text_val}") from err
    return int(math.floor(value * scale + 0.5))


def _measure_pt(pixels, scale):
    return round(pixels / scale, 2)


def _measure_pt_text(pixels, scale):
    return f"{pixels / scale:g}"


def _measure_pixel(rows, w, h, x, y):
    cx = min(max(x, 0), max(0, w - 1))
    cy = min(max(y, 0), max(0, h - 1))
    return rows[cy][cx]


def _collect_runs(samples, scale, tolerance):
    if not samples:
        return []
    start = samples[0]
    last = start
    items = []
    for sample in samples[1:]:
        if _measure_dist(sample[1], start[1]) > tolerance:
            items.append({
                "start_pt": _measure_pt(start[0], scale),
                "end_pt": _measure_pt(last[0], scale),
                "length_pt": _measure_pt(last[0] - start[0] + 1, scale),
                "color": _measure_hex(start[1]),
            })
            start = sample
        last = sample
    items.append({
        "start_pt": _measure_pt(start[0], scale),
        "end_pt": _measure_pt(last[0], scale),
        "length_pt": _measure_pt(last[0] - start[0] + 1, scale),
        "color": _measure_hex(start[1]),
    })
    return items


def _collect_bands(count, origin, scale, is_content):
    start = None
    bands = []
    for i in range(max(0, count)):
        if is_content(i):
            if start is None:
                start = i
        elif start is not None:
            bands.append({
                "start_pt": _measure_pt(start + origin, scale),
                "end_pt": _measure_pt(i + origin, scale),
                "size_pt": _measure_pt(i - start, scale),
            })
            start = None
    if start is not None:
        bands.append({
            "start_pt": _measure_pt(start + origin, scale),
            "end_pt": _measure_pt(count + origin, scale),
            "size_pt": _measure_pt(count - start, scale),
        })
    return bands


def _emit_measure(payload, text_lines, as_json):
    if as_json:
        return json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    return "\n".join(text_lines) + "\n"


def run_measure(measure_args, project=None):
    args = list(measure_args)

    def take_flag(name):
        if name in args:
            args.remove(name)
            return True
        return False

    def take_option(name):
        for idx, token in enumerate(args):
            if token == name:
                if idx + 1 >= len(args):
                    raise ValueError(f"{name} 缺少数值参数")
                try:
                    val = float(args[idx + 1])
                except ValueError as err:
                    raise ValueError(f"{name} 参数无效：{args[idx + 1]}") from err
                del args[idx:idx + 2]
                return True, val
            if token.startswith(name + "="):
                raw_val = token.split("=", 1)[1]
                try:
                    val = float(raw_val)
                except ValueError as err:
                    raise ValueError(f"{name} 参数无效：{raw_val}") from err
                del args[idx]
                return True, val
        return False, None

    if take_flag("--help") or take_flag("-h"):
        return (
            "usage: visual_diff.py measure <info|color|hline|vline|rows|cols|palette|ink|crop> "
            "<image> [args...] [--scale <factor>] [--tolerance 12] [--json]\n"
        )

    as_json = take_flag("--json")
    has_scale, explicit_scale = take_option("--scale")
    if has_scale:
        if not math.isfinite(explicit_scale) or explicit_scale <= 0:
            raise ValueError(f"--scale 必须大于 0：{explicit_scale}")
    has_tol, explicit_tol = take_option("--tolerance")
    tolerance = max(0.0, explicit_tol) if has_tol else 12.0

    if len(args) < 2:
        raise ValueError("用法：measure <info|color|hline|vline|rows|cols|palette|ink|crop> <image> [...]")

    cmd, image_path, rest = args[0], args[1], args[2:]
    w, h, rows = read_image(image_path)
    if has_scale:
        scale = explicit_scale
        scale_source = "explicit"
    else:
        scale, scale_source = infer_image_scale(image_path, width_px=w, height_px=h, project=project)

    def px(val):
        return _measure_px(val, scale)

    if cmd == "info":
        payload = {
            "command": "info", "path": image_path,
            "width_px": w, "height_px": h,
            "width_pt": _measure_pt(w, scale), "height_pt": _measure_pt(h, scale),
            "scale": scale,
            "scale_source": scale_source,
        }
        line = f"{w} x {h} px = {_measure_pt_text(w, scale)} x {_measure_pt_text(h, scale)} pt (scale {scale:g}, {scale_source})"
        return _emit_measure(payload, [line], as_json)

    if cmd == "color":
        if len(rest) < 2 or len(rest) % 2 != 0:
            raise ValueError("color 需要成对的 x y 坐标")
        samples = []
        for i in range(0, len(rest), 2):
            c = _measure_pixel(rows, w, h, px(rest[i]), px(rest[i + 1]))
            samples.append({"x_pt": float(rest[i]), "y_pt": float(rest[i + 1]), "color": _measure_hex(c)})
        lines = [f"{item['x_pt']},{item['y_pt']}  {item['color']}" for item in samples]
        return _emit_measure(
            {"command": "color", "scale": scale, "scale_source": scale_source, "samples": samples},
            lines, as_json,
        )

    if cmd == "hline":
        if not rest:
            raise ValueError("hline 需要 y 坐标")
        y = min(max(px(rest[0]), 0), max(0, h - 1))
        x0 = min(max(px(rest[1]) if len(rest) > 2 else 0, 0), max(0, w - 1))
        x1 = min(max(px(rest[2]) if len(rest) > 2 else w - 1, x0), max(0, w - 1))
        runs = _collect_runs([(x, _measure_pixel(rows, w, h, x, y)) for x in range(x0, x1 + 1)], scale, tolerance)
        lines = [f"{r['start_pt']}..{r['end_pt']}  ({r['length_pt']} pt)  {r['color']}" for r in runs]
        return _emit_measure(
            {"command": "hline", "scale": scale, "scale_source": scale_source, "y_pt": _measure_pt(y, scale), "runs": runs},
            lines, as_json,
        )

    if cmd == "vline":
        if not rest:
            raise ValueError("vline 需要 x 坐标")
        x = min(max(px(rest[0]), 0), max(0, w - 1))
        y0 = min(max(px(rest[1]) if len(rest) > 2 else 0, 0), max(0, h - 1))
        y1 = min(max(px(rest[2]) if len(rest) > 2 else h - 1, y0), max(0, h - 1))
        runs = _collect_runs([(y, _measure_pixel(rows, w, h, x, y)) for y in range(y0, y1 + 1)], scale, tolerance)
        lines = [f"{r['start_pt']}..{r['end_pt']}  ({r['length_pt']} pt)  {r['color']}" for r in runs]
        return _emit_measure(
            {"command": "vline", "scale": scale, "scale_source": scale_source, "x_pt": _measure_pt(x, scale), "runs": runs},
            lines, as_json,
        )

    if cmd == "rows":
        if len(rest) < 2:
            raise ValueError("rows 需要 x0 x1 [y0 y1]")
        x0 = min(max(px(rest[0]), 0), max(0, w - 1))
        x1 = min(max(px(rest[1]), x0 + 1), w)
        y0 = min(max(px(rest[2]) if len(rest) > 3 else 0, 0), max(0, h - 1))
        y1 = min(max(px(rest[3]) if len(rest) > 3 else h, y0), h)
        bg = _measure_pixel(rows, w, h, x0, y0)
        bands = _collect_bands(
            y1 - y0, y0, scale,
            lambda i: any(_measure_dist(_measure_pixel(rows, w, h, xx, y0 + i), bg) > tolerance for xx in range(x0, x1)),
        )
        lines = [f"background {_measure_hex(bg)}", *([f"{b['start_pt']}..{b['end_pt']}  size {b['size_pt']}" for b in bands] or ["no content"])]
        return _emit_measure(
            {"command": "rows", "scale": scale, "scale_source": scale_source, "background": _measure_hex(bg), "bands": bands},
            lines, as_json,
        )

    if cmd == "cols":
        if len(rest) < 2:
            raise ValueError("cols 需要 y0 y1 [x0 x1]")
        y0 = min(max(px(rest[0]), 0), max(0, h - 1))
        y1 = min(max(px(rest[1]), y0 + 1), h)
        x0 = min(max(px(rest[2]) if len(rest) > 3 else 0, 0), max(0, w - 1))
        x1 = min(max(px(rest[3]) if len(rest) > 3 else w, x0), w)
        bg = _measure_pixel(rows, w, h, x0, y0)
        bands = _collect_bands(
            x1 - x0, x0, scale,
            lambda i: any(_measure_dist(_measure_pixel(rows, w, h, x0 + i, yy), bg) > tolerance for yy in range(y0, y1)),
        )
        lines = [f"background {_measure_hex(bg)}", *([f"{b['start_pt']}..{b['end_pt']}  size {b['size_pt']}" for b in bands] or ["no content"])]
        return _emit_measure(
            {"command": "cols", "scale": scale, "scale_source": scale_source, "background": _measure_hex(bg), "bands": bands},
            lines, as_json,
        )

    if cmd == "palette":
        x = min(max(px(rest[0]), 0), max(0, w - 1)) if len(rest) >= 4 else 0
        y = min(max(px(rest[1]), 0), max(0, h - 1)) if len(rest) >= 4 else 0
        rw = min(max(px(rest[2]), 1), w - x) if len(rest) >= 4 else w
        rh = min(max(px(rest[3]), 1), h - y) if len(rest) >= 4 else h
        counts = Counter()
        for yy in range(y, y + rh):
            row = rows[yy]
            for xx in range(x, x + rw):
                c = row[xx]
                counts[_measure_hex((c[0] // 4 * 4, c[1] // 4 * 4, c[2] // 4 * 4))] += 1
        total = float(max(1, rw * rh))
        top = [{"color": color, "pct": round(cnt / total * 100.0, 1), "pixels": cnt}
               for color, cnt in counts.most_common(12)]
        lines = [f"{item['color']}  {item['pct']}%" for item in top]
        return _emit_measure(
            {"command": "palette", "scale": scale, "scale_source": scale_source, "colors": top},
            lines, as_json,
        )

    if cmd == "ink":
        if len(rest) < 4:
            raise ValueError("ink 需要 x y w h")
        x = min(max(px(rest[0]), 0), max(0, w - 1))
        y = min(max(px(rest[1]), 0), max(0, h - 1))
        rw = min(max(px(rest[2]), 1), w - x)
        rh = min(max(px(rest[3]), 1), h - y)
        bg = _measure_pixel(rows, w, h, x, y)
        counts = Counter()
        strongest, max_dist = bg, 0
        for yy in range(y, y + rh):
            row = rows[yy]
            for xx in range(x, x + rw):
                c = row[xx]
                d = _measure_dist(c, bg)
                if d <= 90:
                    continue
                counts[_measure_hex((c[0] // 4 * 4, c[1] // 4 * 4, c[2] // 4 * 4))] += 1
                if d > max_dist:
                    max_dist = d
                    strongest = c
        inks = [{"color": color, "pixels": cnt} for color, cnt in counts.most_common(6)]
        lines = [f"background {_measure_hex(bg)}  strongest {_measure_hex(strongest)}",
                 *[f"{item['color']}  {item['pixels']} px" for item in inks]]
        return _emit_measure(
            {"command": "ink", "scale": scale, "scale_source": scale_source,
             "background": _measure_hex(bg), "strongest": _measure_hex(strongest), "inks": inks},
            lines, as_json,
        )

    if cmd == "crop":
        if len(rest) < 5:
            raise ValueError("crop 需要 x y w h out.png [zoom]")
        rx, ry, rw, rh = px(rest[0]), px(rest[1]), px(rest[2]), px(rest[3])
        zoom = max(1.0, float(rest[5])) if len(rest) > 5 else 1.0
        x0, y0 = max(0, rx), max(0, ry)
        x1, y1 = min(w, rx + rw), min(h, ry + rh)
        if rw <= 0 or rh <= 0 or x1 <= x0 or y1 <= y0:
            raise ValueError("裁剪区域超出图片范围")
        cropped = [row[x0:x1] for row in rows[y0:y1]]
        cw, ch = x1 - x0, y1 - y0
        target_w = max(1, int(math.floor(cw * zoom + 0.5)))
        target_h = max(1, int(math.floor(ch * zoom + 0.5)))
        out_rows = resize_rows(cropped, cw, ch, target_w, target_h) if (target_w != cw or target_h != ch) else cropped
        write_png(rest[4], target_w, target_h, out_rows)
        return _emit_measure(
            {"command": "crop", "scale": scale, "scale_source": scale_source, "out": rest[4],
             "width_px": target_w, "height_px": target_h, "zoom": zoom},
            [f"wrote {rest[4]}"], as_json,
        )

    raise ValueError(f"未知命令：{cmd}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    measure = sub.add_parser("measure", help="复用原 Skill 的尺寸、颜色、边线和裁剪测量")
    measure.add_argument("measure_args", nargs=argparse.REMAINDER)
    compare = sub.add_parser("compare", help="比较 B 的基准与回放截图，定位视觉变化")
    compare.add_argument("baseline", type=Path)
    compare.add_argument("current", type=Path)
    compare.add_argument("--out-dir", type=Path)
    compare.add_argument("--width", type=int, default=480)
    compare.add_argument("--mode", choices=("layout", "pixel", "both"), default="both")
    compare.add_argument("--check-blank", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.command == "measure":
            print(run_measure(args.measure_args), end="")
            return 0
        result, diff, side, overlay = compare_images(
            read_image(args.baseline), read_image(args.current), mode=args.mode, width=args.width,
        )
        result["baseline"] = result.pop("original")
        result["current"] = result.pop("clone")
        result.update(kind="b_replay_visual_diagnostic", created_at=now())
        if args.out_dir:
            args.out_dir.mkdir(parents=True, exist_ok=True)
            width, height = result["compared_at"]["width"], result["compared_at"]["height"]
            write_png(args.out_dir / "diff.png", width, height, diff)
            write_png(args.out_dir / "side-by-side.png", width * 2, height, side)
            write_png(args.out_dir / "overlay.png", width, height, overlay)
            write_json(args.out_dir / "report.json", result)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 1 if args.check_blank and result["current"]["blank"] else 0
    except (ValueError, OSError, TypeError, subprocess.SubprocessError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

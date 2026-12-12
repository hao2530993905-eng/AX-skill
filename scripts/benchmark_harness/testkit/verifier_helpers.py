"""
verifier_helpers.py — High-level keyboard/mouse, Quartz window, Vision OCR,
polling assertion, and screenshot utilities for macOS blackbox Candidate C testing.
"""

import math
import os
import subprocess
import tempfile
import time
from typing import Optional

from ..macos import desktop_session

# ---------------------------------------------------------------------------
# Key codes (macOS virtual key codes)
# ---------------------------------------------------------------------------
KC_LEFT_ARROW = 123
KC_RIGHT_ARROW = 124
KC_UP_ARROW = 126
KC_DOWN_ARROW = 125
KC_SPACE = 49
KC_RETURN = 36
KC_TAB = 48
KC_ESCAPE = 53
KC_Q = 12
KC_W = 13


# ---------------------------------------------------------------------------
# Desktop safety boundaries
# ---------------------------------------------------------------------------

def check_desktop_unlocked():
    """Verify the macOS console session is unlocked before input or visual capture.

    Set HARNESS_SKIP_DESKTOP_CHECK=1 in headless unit tests to bypass the check.
    Raises RuntimeError when the desktop is locked.
    """
    if os.environ.get("HARNESS_SKIP_DESKTOP_CHECK") == "1":
        return True
    session = desktop_session()
    if session.get("locked"):
        raise RuntimeError("desktop_locked：桌面已锁定，拒绝执行键鼠或视觉操作")
    return True


def activate_pid(pid):
    """Bring the process identified by `pid` to the foreground via NSRunningApplication."""
    try:
        from AppKit import NSRunningApplication
    except ImportError:
        return False
    try:
        app = NSRunningApplication.runningApplicationWithProcessIdentifier_(int(pid))
        if app is None:
            return False
        return bool(app.activateWithOptions_(1 << 1))  # NSApplicationActivateIgnoringOtherApps
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Low-level: Key & mouse events via CGEvent
# ---------------------------------------------------------------------------

def send_key(keycode, modifiers=None):
    """Send a keyboard event via CGEvent API.
    modifiers: list of "cmd", "shift", "alt", "ctrl"."""
    check_desktop_unlocked()
    import Quartz

    src = Quartz.CGEventSourceCreate(Quartz.kCGEventSourceStateHIDSystemState)
    down = Quartz.CGEventCreateKeyboardEvent(src, keycode, True)
    up = Quartz.CGEventCreateKeyboardEvent(src, keycode, False)
    flags = 0
    if modifiers:
        flag_map = {
            "cmd": Quartz.kCGEventFlagMaskCommand,
            "shift": Quartz.kCGEventFlagMaskShift,
            "alt": Quartz.kCGEventFlagMaskAlternate,
            "ctrl": Quartz.kCGEventFlagMaskControl,
        }
        for mod in modifiers:
            flags |= flag_map.get(mod, 0)
        Quartz.CGEventSetFlags(down, flags)
        Quartz.CGEventSetFlags(up, flags)
    Quartz.CGEventPost(Quartz.kCGHIDEventTap, down)
    Quartz.CGEventPost(Quartz.kCGHIDEventTap, up)
    time.sleep(0.3)


def click_at(x, y):
    """Click at absolute screen coordinates via CGEvent."""
    check_desktop_unlocked()
    import Quartz

    point = Quartz.CGPointMake(x, y)
    down = Quartz.CGEventCreateMouseEvent(
        None, Quartz.kCGEventLeftMouseDown, point, Quartz.kCGMouseButtonLeft
    )
    up = Quartz.CGEventCreateMouseEvent(
        None, Quartz.kCGEventLeftMouseUp, point, Quartz.kCGMouseButtonLeft
    )
    Quartz.CGEventPost(Quartz.kCGHIDEventTap, down)
    time.sleep(0.05)
    Quartz.CGEventPost(Quartz.kCGHIDEventTap, up)
    time.sleep(0.3)


def double_click_at(x, y):
    """Double-click at absolute screen coordinates via CGEvent."""
    check_desktop_unlocked()
    import Quartz

    point = Quartz.CGPointMake(x, y)
    for click_state in (1, 2):
        down = Quartz.CGEventCreateMouseEvent(
            None, Quartz.kCGEventLeftMouseDown, point, Quartz.kCGMouseButtonLeft
        )
        up = Quartz.CGEventCreateMouseEvent(
            None, Quartz.kCGEventLeftMouseUp, point, Quartz.kCGMouseButtonLeft
        )
        Quartz.CGEventSetIntegerValueField(down, Quartz.kCGMouseEventClickState, click_state)
        Quartz.CGEventSetIntegerValueField(up, Quartz.kCGMouseEventClickState, click_state)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, down)
        time.sleep(0.03)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, up)
        time.sleep(0.03)
    time.sleep(0.3)


def right_click_at(x, y):
    """Right-click at absolute screen coordinates via CGEvent."""
    check_desktop_unlocked()
    import Quartz

    point = Quartz.CGPointMake(x, y)
    down = Quartz.CGEventCreateMouseEvent(
        None, Quartz.kCGEventRightMouseDown, point, Quartz.kCGMouseButtonRight
    )
    up = Quartz.CGEventCreateMouseEvent(
        None, Quartz.kCGEventRightMouseUp, point, Quartz.kCGMouseButtonRight
    )
    Quartz.CGEventPost(Quartz.kCGHIDEventTap, down)
    time.sleep(0.05)
    Quartz.CGEventPost(Quartz.kCGHIDEventTap, up)
    time.sleep(0.3)


def drag_between(x1, y1, x2, y2, steps=10, duration=0.3):
    """Drag mouse from (x1, y1) to (x2, y2) via CGEvent."""
    check_desktop_unlocked()
    import Quartz

    n_steps = max(1, int(steps))
    step_delay = max(0.0, float(duration)) / n_steps
    start = Quartz.CGPointMake(x1, y1)
    end = Quartz.CGPointMake(x2, y2)
    down = Quartz.CGEventCreateMouseEvent(
        None, Quartz.kCGEventLeftMouseDown, start, Quartz.kCGMouseButtonLeft
    )
    Quartz.CGEventPost(Quartz.kCGHIDEventTap, down)
    time.sleep(0.05)
    for i in range(1, n_steps + 1):
        t = i / n_steps
        pt = Quartz.CGPointMake(x1 + (x2 - x1) * t, y1 + (y2 - y1) * t)
        drag = Quartz.CGEventCreateMouseEvent(
            None, Quartz.kCGEventLeftMouseDragged, pt, Quartz.kCGMouseButtonLeft
        )
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, drag)
        if step_delay > 0:
            time.sleep(step_delay)
    up = Quartz.CGEventCreateMouseEvent(
        None, Quartz.kCGEventLeftMouseUp, end, Quartz.kCGMouseButtonLeft
    )
    Quartz.CGEventPost(Quartz.kCGHIDEventTap, up)
    time.sleep(0.3)


def type_text(text, interval=0.02):
    """Type Unicode text character-by-character via CGEvent."""
    check_desktop_unlocked()
    import Quartz

    src = Quartz.CGEventSourceCreate(Quartz.kCGEventSourceStateHIDSystemState)
    for ch in str(text):
        u16_len = len(ch.encode("utf-16-le")) // 2
        down = Quartz.CGEventCreateKeyboardEvent(src, 0, True)
        up = Quartz.CGEventCreateKeyboardEvent(src, 0, False)
        Quartz.CGEventKeyboardSetUnicodeString(down, u16_len, ch)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, down)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, up)
        if interval > 0:
            time.sleep(interval)
    time.sleep(0.2)


# ---------------------------------------------------------------------------
# Non-AX window discovery & screenshot capture (Quartz)
# ---------------------------------------------------------------------------

def get_app_windows(pid, on_screen_only=True):
    """Return visible windows owned by `pid` via CGWindowListCopyWindowInfo,
    sorted by area descending. Prefers layer-0 windows; when none exist (e.g.
    menu-bar popovers or floating NSPanels), falls back to visible non-zero-layer
    windows while filtering out tiny status-bar icon rects (w < 50 and h < 50).
    Works without Accessibility permissions or AX tree."""
    import Quartz

    options = Quartz.kCGWindowListExcludeDesktopElements
    if on_screen_only:
        options |= Quartz.kCGWindowListOptionOnScreenOnly
    else:
        options |= Quartz.kCGWindowListOptionAll
    raw_windows = Quartz.CGWindowListCopyWindowInfo(options, Quartz.kCGNullWindowID) or []
    target_pid = int(pid)
    layer_zero = []
    non_zero_layer = []
    for w in raw_windows:
        if int(w.get("kCGWindowOwnerPID", -1)) != target_pid:
            continue
        raw_alpha = w.get("kCGWindowAlpha")
        if raw_alpha is not None and float(raw_alpha) <= 0:
            continue
        bounds = w.get("kCGWindowBounds") or {}
        width = float(bounds.get("Width", 0) or 0)
        height = float(bounds.get("Height", 0) or 0)
        if width <= 1 or height <= 1:
            continue
        layer = int(w.get("kCGWindowLayer", 0) or 0)
        entry = {
            "window_id": int(w.get("kCGWindowNumber", 0) or 0),
            "pid": target_pid,
            "title": str(w.get("kCGWindowName") or ""),
            "layer": layer,
            "x": float(bounds.get("X", 0) or 0),
            "y": float(bounds.get("Y", 0) or 0),
            "width": width,
            "height": height,
        }
        if layer == 0:
            layer_zero.append(entry)
        elif not (width < 50 and height < 50):
            non_zero_layer.append(entry)
    windows = layer_zero if layer_zero else non_zero_layer
    windows.sort(key=lambda item: item["width"] * item["height"], reverse=True)
    return windows


def get_main_window_bounds(pid):
    """Return the largest visible window dict for `pid` (preferring layer-0), or None."""
    windows = get_app_windows(pid, on_screen_only=True)
    return windows[0] if windows else None


def wait_for_window(pid, timeout=15.0, interval=0.3):
    """Poll Quartz window list until a visible window appears for `pid`."""
    deadline = time.time() + float(timeout)
    while time.time() < deadline:
        win = get_main_window_bounds(pid)
        if win is not None:
            return win
        time.sleep(interval)
    return get_main_window_bounds(pid)


def click_in_window(pid, x_ratio, y_ratio, button="left", clicks=1):
    """Click at normalized (x_ratio, y_ratio) within the app's main window."""
    if not (0.0 <= float(x_ratio) <= 1.0 and 0.0 <= float(y_ratio) <= 1.0):
        raise ValueError(f"x_ratio and y_ratio must be within [0, 1], got ({x_ratio}, {y_ratio})")
    win = get_main_window_bounds(pid)
    if win is None:
        return False
    x = win["x"] + win["width"] * float(x_ratio)
    y = win["y"] + win["height"] * float(y_ratio)
    if button == "right":
        right_click_at(x, y)
    elif clicks == 2:
        double_click_at(x, y)
    else:
        click_at(x, y)
    return True


def capture_window_screenshot(pid, save_path, window=None):
    """Capture a screenshot of the app's main window.

    Uses window-targeted `screencapture -x -l <window_id> -o` whenever `window_id`
    is available so occluded windows are not polluted by foreground windows; falls
    back to `-R` screen-rect capture only when `window_id` is unavailable.
    """
    check_desktop_unlocked()
    win = window or get_main_window_bounds(pid)
    if win is None:
        return None
    raw_wid = win.get("window_id")
    if isinstance(raw_wid, int) and not isinstance(raw_wid, bool) and raw_wid > 0:
        return take_screenshot(save_path, window_id=raw_wid)
    region = (
        int(round(win["x"])),
        int(round(win["y"])),
        int(round(win["width"])),
        int(round(win["height"])),
    )
    return take_screenshot(save_path, region=region)


# ---------------------------------------------------------------------------
# macOS native Vision OCR (zero AX, offline)
# ---------------------------------------------------------------------------

def _vision_box_to_screen(bbox, win):
    """Convert Vision normalized (vx, vy, vw, vh) bottom-left bbox into top-left screen coords."""
    vx, vy, vw, vh = (float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3]))
    sx = win["x"] + vx * win["width"]
    sy = win["y"] + (1.0 - vy - vh) * win["height"]
    sw = vw * win["width"]
    sh = vh * win["height"]
    return {
        "screen_rect": (sx, sy, sw, sh),
        "center": (sx + sw / 2.0, sy + sh / 2.0),
    }


def ocr_image_texts(image_path, languages=None):
    """Run macOS Vision text recognition on `image_path`.
    Returns list of {"text": str, "confidence": float, "bbox": (vx, vy, vw, vh)}."""
    import Foundation
    import Vision

    url = Foundation.NSURL.fileURLWithPath_(os.path.abspath(image_path))
    handler = Vision.VNImageRequestHandler.alloc().initWithURL_options_(url, None)
    request = Vision.VNRecognizeTextRequest.alloc().init()
    request.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
    request.setUsesLanguageCorrection_(True)
    request.setRecognitionLanguages_(list(languages) if languages else ["zh-Hans", "en-US"])

    ok, err = handler.performRequests_error_([request], None)
    if not ok:
        raise RuntimeError(f"Vision OCR failed: {err}")

    results = []
    for obs in request.results() or []:
        candidates = obs.topCandidates_(1)
        if not candidates:
            continue
        top = candidates[0]
        box = obs.boundingBox()
        results.append(
            {
                "text": str(top.string()),
                "confidence": float(top.confidence()),
                "bbox": (
                    float(box.origin.x),
                    float(box.origin.y),
                    float(box.size.width),
                    float(box.size.height),
                ),
            }
        )
    return results


def ocr_window_texts(pid, languages=None, save_path=None):
    """Capture the app's main window and run Vision OCR with screen coordinates."""
    win = get_main_window_bounds(pid)
    if win is None:
        return []

    tmp_path = None
    target_path = save_path
    if not target_path:
        fd, tmp_path = tempfile.mkstemp(suffix="_ocr.png")
        os.close(fd)
        target_path = tmp_path

    try:
        captured = capture_window_screenshot(pid, target_path, window=win)
        if not captured:
            return []
        items = ocr_image_texts(captured, languages=languages)
        enriched = []
        for item in items:
            coords = _vision_box_to_screen(item["bbox"], win)
            enriched.append({**item, **coords})
        return enriched
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def find_text_in_window(pid, keyword, exact=False, case_sensitive=False, languages=None):
    """Find OCR text items matching `keyword` in the app's main window."""
    items = ocr_window_texts(pid, languages=languages)
    needle = str(keyword) if case_sensitive else str(keyword).lower()
    matches = []
    for item in items:
        text = str(item.get("text") or "")
        haystack = text if case_sensitive else text.lower()
        if (haystack == needle) if exact else (needle in haystack):
            matches.append(item)
    return matches


def click_text_in_window(pid, keyword, exact=False, case_sensitive=False, index=0, languages=None):
    """Locate `keyword` via Vision OCR in the app's main window and click its center."""
    matches = find_text_in_window(
        pid, keyword, exact=exact, case_sensitive=case_sensitive, languages=languages
    )
    if index < 0 or len(matches) <= index:
        return False
    cx, cy = matches[index]["center"]
    click_at(cx, cy)
    return True


# ---------------------------------------------------------------------------
# Application lifecycle & screenshot capture
# ---------------------------------------------------------------------------

def is_process_running(pid):
    """Check if a process owned by the current user is still running (excluding zombies).

    Treats `ProcessLookupError`, `PermissionError` (cross-user PID reuse), and zombie (`Z`)
    process states as not running.
    """
    if isinstance(pid, bool):
        return False
    try:
        pid_int = int(pid)
    except (TypeError, ValueError):
        return False
    if pid_int <= 1:
        return False
    try:
        os.kill(pid_int, 0)
    except (ProcessLookupError, PermissionError):
        return False
    try:
        result = subprocess.run(
            ["/bin/ps", "-ww", "-p", str(pid_int), "-o", "stat="],
            capture_output=True,
            text=True,
            env={**os.environ, "LC_ALL": "C"},
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return True
    if result.returncode == 1 and not result.stdout.strip() and not result.stderr.strip():
        return False
    if result.returncode != 0:
        return True
    stat = result.stdout.strip()
    if not stat or stat.startswith("Z"):
        return False
    return True


def quit_app_via_shortcut(pid):
    """Activate target PID and quit app via Cmd+Q. Returns True if process terminated.

    Refuses to send Cmd+Q if the target process cannot be activated, avoiding
    accidentally quitting the host's frontmost application.
    """
    pid = int(pid)
    if not is_process_running(pid):
        return True
    if not activate_pid(pid):
        return False
    time.sleep(0.2)
    if not is_process_running(pid):
        return True
    send_key(KC_Q, modifiers=["cmd"])
    time.sleep(1.5)
    return not is_process_running(pid)


def take_screenshot(save_path, region=None, *, window_id=None):
    """Take a screenshot and save to save_path.
    window_id: optional Quartz CGWindowID for occlusion-safe window capture (`-l <id> -o`).
    region: optional (x, y, w, h) tuple for screen-rect fallback capture (`-R`).
    Returns the save_path on success, None on failure."""
    check_desktop_unlocked()
    os.makedirs(os.path.dirname(os.path.abspath(save_path)), exist_ok=True)
    cmd = ["screencapture", "-x"]
    if window_id is not None and not isinstance(window_id, bool) and int(window_id) > 0:
        cmd.extend(["-l", str(int(window_id)), "-o"])
    elif region:
        x, y, w, h = region
        cmd.extend(["-R", f"{x},{y},{w},{h}"])
    cmd.append(save_path)
    try:
        subprocess.run(cmd, timeout=10, check=True, capture_output=True, text=True)
        if os.path.exists(save_path) and os.path.getsize(save_path) > 0:
            return save_path
    except (subprocess.SubprocessError, OSError):
        pass
    return None


def take_screenshot_of_panel(ax, save_path):
    """Capture the target app's main window screenshot (never captures full desktop)."""
    pid = ax.get_pid() if hasattr(ax, "get_pid") else (ax if isinstance(ax, int) else -1)
    if pid and pid > 0:
        return capture_window_screenshot(pid, save_path)
    return None


# ---------------------------------------------------------------------------
# Generic polling / eventual assertion helpers
# ---------------------------------------------------------------------------


def _format_diagnostic_repr(value, *, max_len: int = 240) -> str:
    try:
        text = repr(value)
    except Exception as exc:
        text = f"<unrepresentable {type(value).__name__}: {exc!r}>"
    if len(text) > max_len:
        return text[: max_len - 3] + "..."
    return text


def _normalize_ignore_exceptions(ignore_exceptions) -> tuple:
    if ignore_exceptions is None:
        return ()
    if isinstance(ignore_exceptions, type) and issubclass(ignore_exceptions, BaseException):
        return (ignore_exceptions,)
    try:
        normalized = tuple(ignore_exceptions)
    except TypeError as exc:
        raise TypeError(
            "ignore_exceptions must be an exception class or tuple of exception classes"
        ) from exc
    for item in normalized:
        if not (isinstance(item, type) and issubclass(item, BaseException)):
            raise TypeError(f"ignore_exceptions entries must be exception classes, got {item!r}")
    return normalized


def wait_until(
    predicate,
    *,
    timeout: float = 8.0,
    interval: float = 0.25,
    max_attempts: Optional[int] = None,
    desc: str = "condition",
    ignore_exceptions: tuple = (),
):
    """Poll `predicate()` until it returns a truthy value or budget is exhausted.

    Always invokes `predicate()` at least once. Stops when either `max_attempts`
    is reached (if set) or `timeout` seconds have elapsed on `time.monotonic()`.
    Exceptions matching `ignore_exceptions` are recorded and retried until the
    budget expires; non-matching exceptions propagate immediately.

    Raises `AssertionError` on exhaustion with `desc`, attempt count, elapsed
    time, and either `last_value=...` or `last_error=...`.
    """
    if not callable(predicate):
        raise TypeError(f"predicate must be callable, got {type(predicate).__name__}")

    if isinstance(timeout, bool):
        raise ValueError(f"timeout must be >= 0, got {timeout!r}")
    try:
        timeout_val = float(timeout)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"timeout must be >= 0, got {timeout!r}") from exc
    if math.isnan(timeout_val) or timeout_val < 0:
        raise ValueError(f"timeout must be >= 0, got {timeout!r}")

    if isinstance(interval, bool):
        raise ValueError(f"interval must be >= 0, got {interval!r}")
    try:
        interval_val = float(interval)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"interval must be >= 0, got {interval!r}") from exc
    if math.isnan(interval_val) or interval_val < 0:
        raise ValueError(f"interval must be >= 0, got {interval!r}")

    if max_attempts is not None:
        if isinstance(max_attempts, bool) or not isinstance(max_attempts, int) or max_attempts < 1:
            raise ValueError(f"max_attempts must be None or an integer >= 1, got {max_attempts!r}")

    ignored = _normalize_ignore_exceptions(ignore_exceptions)
    label = str(desc) if desc else "condition"

    start = time.monotonic()
    deadline = start + timeout_val
    attempts = 0
    last_value = None
    last_error: Optional[BaseException] = None
    hit_max_attempts = False

    while True:
        attempts += 1
        try:
            value = predicate()
        except ignored as exc:
            last_error = exc
        else:
            if value:
                return value
            last_value = value
            last_error = None

        now = time.monotonic()
        remaining = deadline - now
        if max_attempts is not None and attempts >= max_attempts:
            hit_max_attempts = remaining > 0
            break
        if remaining <= 0:
            break
        sleep_for = min(interval_val, remaining)
        if sleep_for > 0:
            time.sleep(sleep_for)

    elapsed = max(0.0, now - start)
    if last_error is not None:
        detail = f"last_error={_format_diagnostic_repr(last_error)}"
    else:
        detail = f"last_value={_format_diagnostic_repr(last_value)}"

    meta_parts = [
        f"attempts={attempts}",
        f"elapsed={elapsed:.2f}s",
        f"timeout={timeout_val:.2f}s",
    ]
    if max_attempts is not None:
        meta_parts.append(f"max_attempts={max_attempts}")
    meta_parts.append(detail)
    meta = ", ".join(meta_parts)

    if hit_max_attempts:
        message = f"wait_until reached max_attempts waiting for {label} ({meta})"
    else:
        message = f"wait_until timed out waiting for {label} ({meta})"

    if last_error is not None:
        raise AssertionError(message) from last_error
    raise AssertionError(message)


eventually = wait_until

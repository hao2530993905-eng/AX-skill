import json
import os
import plistlib
import subprocess
import tempfile
import time
import unicodedata
import warnings
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from ..macos import build
from . import verifier_helpers

try:
    from ApplicationServices import (
        AXUIElementCopyActionNames,
        AXUIElementCopyAttributeValue,
        AXUIElementCreateApplication,
        AXUIElementGetPid,
        AXUIElementPerformAction,
        AXUIElementSetAttributeValue,
        AXUIElementSetMessagingTimeout,
        AXValueGetValue,
        kAXValueCGPointType,
        kAXValueCGSizeType,
    )
except ImportError:  # pragma: no cover - optional pyobjc dependency
    AXUIElementCopyActionNames = None
    AXUIElementCopyAttributeValue = None
    AXUIElementCreateApplication = None
    AXUIElementGetPid = None
    AXUIElementPerformAction = None
    AXUIElementSetAttributeValue = None
    AXUIElementSetMessagingTimeout = None
    AXValueGetValue = None
    kAXValueCGPointType = None
    kAXValueCGSizeType = None

ROLE_MAP = {
    "AXButton": "button",
    "AXStaticText": "label",
    "AXTextField": "text_field",
    "AXTextArea": "text_area",
    "AXCheckBox": "checkbox",
    "AXRadioButton": "radio",
    "AXPopUpButton": "popup",
    "AXComboBox": "combobox",
    "AXSlider": "slider",
    "AXImage": "image",
    "AXGroup": "group",
    "AXList": "list",
    "AXTable": "table",
    "AXGrid": "grid",
    "AXCell": "cell",
    "AXRow": "row",
    "AXColumn": "column",
    "AXOutline": "outline",
    "AXToolbar": "toolbar",
    "AXTabGroup": "tab_group",
    "AXTab": "tab",
    "AXScrollArea": "scroll_area",
    "AXScrollBar": "scroll_bar",
    "AXWindow": "window",
    "AXSheet": "sheet",
    "AXDialog": "dialog",
    "AXPopover": "popover",
    "AXMenu": "menu",
    "AXMenuBar": "menu_bar",
    "AXMenuBarItem": "menu_bar_item",
    "AXMenuButton": "menu_button",
    "AXMenuItem": "menu_item",
    "AXWebArea": "web_area",
    "AXSplitGroup": "split_group",
    "AXSplitter": "splitter",
    "AXProgressIndicator": "progress",
    "AXBusyIndicator": "busy",
    "AXValueIndicator": "value_indicator",
    "AXLink": "link",
    "AXDisclosureTriangle": "disclosure",
}


@dataclass
class AXElement:
    id: str
    role: str
    name: Optional[str] = None
    value: Optional[str] = None
    text: Optional[str] = None
    enabled: bool = True
    actions: list = field(default_factory=list)
    ref: object = field(default=None, repr=False)


def _require_ax_framework():
    if AXUIElementCreateApplication is None:
        raise RuntimeError(
            "pyobjc (ApplicationServices) is required for AX operations; "
            "install with: uv sync --extra blackbox"
        )


def _bundle_for_pid(pid):
    """Best-effort .app bundle path for a running pid (via its executable path)."""
    try:
        out = subprocess.run(
            ["ps", "-o", "comm=", "-p", str(int(pid))],
            capture_output=True,
            text=True,
        ).stdout.strip()
    except Exception:
        return ""
    marker = "/Contents/MacOS/"
    return out.split(marker)[0] if marker in out else ""


def _resolve_pid_arg(proc_or_pid) -> int:
    """Normalize an int PID, AXHelper, subprocess/process object, or dict into a positive int PID."""
    if isinstance(proc_or_pid, bool):
        raise TypeError(f"Expected process PID or AXHelper, got bool: {proc_or_pid!r}")
    if isinstance(proc_or_pid, int):
        pid = proc_or_pid
    elif hasattr(proc_or_pid, "get_pid") and callable(proc_or_pid.get_pid):
        pid = int(proc_or_pid.get_pid())
        if pid <= 0 and hasattr(proc_or_pid, "_pid") and isinstance(proc_or_pid._pid, int):
            pid = int(proc_or_pid._pid)
    elif hasattr(proc_or_pid, "pid"):
        pid = int(proc_or_pid.pid)
    elif isinstance(proc_or_pid, dict) and "pid" in proc_or_pid:
        pid = int(proc_or_pid["pid"])
    else:
        raise TypeError(
            f"Expected int PID, AXHelper, or process object with .pid; got {type(proc_or_pid).__name__}"
        )
    if pid <= 0:
        raise ValueError(f"Invalid PID: {pid}")
    return pid


def _bundle_id_from_app_path(app_path) -> Optional[str]:
    if not app_path:
        return None
    plist_path = Path(app_path).expanduser() / "Contents/Info.plist"
    if not plist_path.is_file():
        return None
    try:
        with plist_path.open("rb") as handle:
            info = plistlib.load(handle)
    except (OSError, ValueError, plistlib.InvalidFileException):
        return None
    bid = info.get("CFBundleIdentifier") if isinstance(info, dict) else None
    return bid.strip() if isinstance(bid, str) and bid.strip() else None


def _bundle_id_for_pid(pid: int) -> Optional[str]:
    bid = _bundle_id_from_app_path(_bundle_for_pid(pid))
    if bid:
        return bid
    try:
        from AppKit import NSRunningApplication

        app = NSRunningApplication.runningApplicationWithProcessIdentifier_(int(pid))
        if app is not None:
            raw = app.bundleIdentifier()
            if isinstance(raw, str) and raw.strip():
                return raw.strip()
    except Exception:
        pass
    return None


def _ax_binary(cache_dir=None) -> str:
    resolved_cache = Path(
        cache_dir
        or os.environ.get("HARNESS_CACHE_DIR")
        or (Path(tempfile.gettempdir()) / "benchmark-harness-bin")
    )
    return build(resolved_cache, names=("ax",))["ax"]


def dump_ax_snapshot(
    pid,
    *,
    bundle_id: Optional[str] = None,
    capture_dir=None,
    out=None,
    root: Optional[str] = None,
    skip_menubar: bool = True,
    skip_apple_menu: bool = False,
    max_depth: Optional[int] = None,
    max_nodes: Optional[int] = None,
    frames: bool = True,
    timeout: float = 30.0,
    cache_dir=None,
) -> dict:
    """Capture a native `native/ax.swift dump` AX snapshot (`{"roots": [...], ...}`).

    Produces the exact schema required by Stage 3/4 S1 & U1 scoring without
    relying on `AXHelper.tree()`'s simplified pyobjc format.
    """
    verifier_helpers.check_desktop_unlocked()
    target_pid = _resolve_pid_arg(pid)
    resolved_bundle_id = (
        bundle_id.strip()
        if isinstance(bundle_id, str) and bundle_id.strip()
        else _bundle_id_for_pid(target_pid)
        or _bundle_id_from_app_path(os.environ.get("APP_PATH"))
    )
    if not resolved_bundle_id:
        raise RuntimeError(
            f"Unable to determine CFBundleIdentifier for PID {target_pid}; pass bundle_id=... explicitly"
        )

    ax_bin = _ax_binary(cache_dir=cache_dir)
    cmd = [ax_bin, "dump", resolved_bundle_id, "--pid", str(target_pid)]
    if root:
        cmd.extend(["--root", str(root)])
    if skip_menubar:
        cmd.append("--skip-menubar")
    if skip_apple_menu:
        cmd.append("--skip-apple-menu")
    if max_depth is not None:
        cmd.extend(["--max-depth", str(int(max_depth))])
    if max_nodes is not None:
        cmd.extend(["--max-nodes", str(int(max_nodes))])
    if capture_dir is not None:
        cmd.extend(["--capture-dir", str(Path(capture_dir).expanduser().resolve())])
    if not frames:
        cmd.append("--no-frames")

    out_path = Path(out).expanduser().resolve() if out is not None else None
    if out_path is not None:
        cmd.extend(["--out", str(out_path)])

    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=float(timeout),
        check=False,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        raise RuntimeError(
            f"ax.swift dump failed for PID {target_pid} ({resolved_bundle_id}): {detail}"
        )

    raw_json = out_path.read_text(encoding="utf-8") if out_path is not None else proc.stdout
    try:
        snapshot = json.loads(raw_json)
    except ValueError as error:
        raise RuntimeError(
            f"Invalid JSON returned by ax.swift dump for PID {target_pid}: {error}"
        ) from error
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get("roots"), list):
        raise RuntimeError(
            f"Unexpected ax.swift dump schema for PID {target_pid}: missing 'roots' list"
        )
    return snapshot


_UNSET = object()


def _normalize_nfc(value):
    return unicodedata.normalize("NFC", value) if isinstance(value, str) else value


def _normalize_role(role_raw) -> str:
    if not role_raw:
        return "unknown"
    text = str(role_raw)
    return ROLE_MAP.get(text, text.replace("AX", "").lower())


def _name_candidates(*values) -> list:
    candidates = []
    for raw in values:
        if raw is None or raw == "":
            continue
        text = _normalize_nfc(raw) if isinstance(raw, str) else _normalize_nfc(str(raw))
        if text and text not in candidates:
            candidates.append(text)
    return candidates


def _name_matches_candidates(candidates, name, name_contains) -> bool:
    if name:
        target_name = _normalize_nfc(name) if isinstance(name, str) else _normalize_nfc(str(name))
        if not any(candidate == target_name for candidate in candidates):
            return False
    if name_contains:
        target_sub = (
            _normalize_nfc(name_contains)
            if isinstance(name_contains, str)
            else _normalize_nfc(str(name_contains))
        )
        if not any(target_sub in candidate for candidate in candidates):
            return False
    return True


def _value_matches(actual, expected) -> bool:
    if isinstance(actual, str) and isinstance(expected, str):
        return _normalize_nfc(actual) == _normalize_nfc(expected)
    return actual == expected


def _ref_key(ref):
    """Return a hashable visited-set key for an AXUIElementRef (CFHash/CFEqual) or fallback id(ref)."""
    try:
        hash(ref)
        return ("ref", ref)
    except TypeError:
        return ("id", id(ref))


def _iter_elements(val) -> list:
    if val is None or isinstance(val, (str, bytes, dict)):
        return []
    try:
        return list(val)
    except TypeError:
        return []


def _copy_attr(ref, attr_name):
    try:
        return AXUIElementCopyAttributeValue(ref, attr_name, None)
    except Exception:
        return (-1, None)


def _otool_linked_libraries(executable_path) -> list:
    """Return linked library lines from `otool -L` on a Mach-O executable, or [] on error."""
    try:
        result = subprocess.run(
            ["otool", "-L", str(executable_path)],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if result.returncode != 0 or not result.stdout:
        return []
    lines = result.stdout.splitlines()
    return [line.strip() for line in lines[1:] if line.strip()]


def _bundle_executable(bundle_path) -> Optional[Path]:
    if not bundle_path:
        return None
    bundle = Path(bundle_path).expanduser()
    macos_dir = bundle / "Contents" / "MacOS"
    if not macos_dir.is_dir():
        return None
    plist_path = bundle / "Contents" / "Info.plist"
    if plist_path.is_file():
        try:
            with plist_path.open("rb") as handle:
                info = plistlib.load(handle)
            exe_name = info.get("CFBundleExecutable") if isinstance(info, dict) else None
            if isinstance(exe_name, str) and exe_name.strip():
                candidate = macos_dir / exe_name.strip()
                if candidate.is_file():
                    return candidate
        except (OSError, ValueError, plistlib.InvalidFileException):
            pass
    try:
        for child in sorted(macos_dir.iterdir(), key=lambda p: p.name):
            if child.is_file():
                return child
    except OSError:
        return None
    return None


def is_electron_app(pid):
    """True if the app for `pid` is a Chromium-based app (Electron or CEF) whose web
    content AX tree stays empty unless launched with --force-renderer-accessibility.
    Detected by the presence of the Electron/CEF framework — precise, and does NOT
    false-positive on a native app that merely bundles a "* Helper.app" (XPC helper)."""
    bundle = _bundle_for_pid(pid)
    if not bundle:
        return False
    fw = bundle + "/Contents/Frameworks"
    return (
        os.path.isdir(fw + "/Electron Framework.framework")
        or os.path.isdir(fw + "/Chromium Embedded Framework.framework")
    )


def is_webkit_app(pid):
    """True if the app for `pid` uses WKWebView / WebKit (`WebKit.framework`), detected via
    bundled frameworks or `otool -L` on the main executable (matching `ax_contract.py`)."""
    bundle = _bundle_for_pid(pid)
    if not bundle:
        return False
    bundle_path = Path(bundle).expanduser()
    fw_dir = bundle_path / "Contents" / "Frameworks"
    if fw_dir.is_dir():
        try:
            for child in fw_dir.iterdir():
                if "WebKit" in child.name:
                    return True
        except OSError:
            pass
    exe_path = _bundle_executable(bundle_path)
    if exe_path is not None:
        for lib in _otool_linked_libraries(exe_path):
            if "WebKit.framework" in lib:
                return True
    return False


def is_web_based_app(pid):
    """True if the app for `pid` is Electron/CEF or WKWebView/WebKit-based."""
    return bool(is_electron_app(pid) or is_webkit_app(pid))


def _enable_manual_ax_if_electron(app_ref, pid) -> None:
    """Enable AXManualAccessibility on Electron/CEF and WKWebView/WebKit apps (matching native/ax.swift)."""
    if AXUIElementSetAttributeValue is None:
        return
    try:
        if is_web_based_app(pid):
            AXUIElementSetAttributeValue(app_ref, "AXManualAccessibility", True)
    except Exception:
        pass


def _set_ax_messaging_timeout(app_ref, timeout: float = 5.0) -> None:
    if AXUIElementSetMessagingTimeout is None:
        return
    try:
        AXUIElementSetMessagingTimeout(app_ref, float(timeout))
    except Exception:
        pass


def wait_for_web_ax(pid, timeout=8.0):
    """For Electron/CEF and WKWebView/WebKit apps, enable `AXManualAccessibility` and poll until
    `AXWebArea` appears so an immediate read after launch doesn't see an empty window.
    Fast no-op returning True for non-web apps; returns True once `AXWebArea` is
    found and False if the timeout expires or AX cannot be queried."""
    try:
        if not is_web_based_app(pid):
            return True
    except Exception:
        return True
    if AXUIElementCreateApplication is None:
        return False
    try:
        app = AXUIElementCreateApplication(int(pid))
    except Exception:
        return False
    _set_ax_messaging_timeout(app, 5.0)
    if AXUIElementSetAttributeValue is not None:
        try:
            AXUIElementSetAttributeValue(app, "AXManualAccessibility", True)
        except Exception:
            pass
    deadline = time.time() + float(timeout)
    while time.time() < deadline:
        dq = deque([app])
        visited = set()
        seen = 0
        while dq and seen < 8000:
            el = dq.popleft()
            key = _ref_key(el)
            if key in visited:
                continue
            visited.add(key)
            seen += 1
            err, role = _copy_attr(el, "AXRole")
            if err == 0 and str(role) == "AXWebArea":
                return True
            err, kids = _copy_attr(el, "AXChildren")
            if err == 0:
                for k in _iter_elements(kids):
                    dq.append(k)
            if el is app:
                err, windows = _copy_attr(el, "AXWindows")
                if err == 0:
                    for w in _iter_elements(windows):
                        dq.append(w)
        remaining = deadline - time.time()
        if remaining <= 0:
            break
        time.sleep(min(0.5, remaining))
    return False


class AXHelper:
    def __init__(self, app_name_or_pid, wait_for_ready=True, ready_timeout=10, prime=True):
        _require_ax_framework()
        verifier_helpers.check_desktop_unlocked()
        if isinstance(app_name_or_pid, int):
            self._pid = app_name_or_pid
        else:
            self._pid = self._find_pid_by_name(app_name_or_pid)
        self._app_ref = AXUIElementCreateApplication(self._pid)
        self._element_cache = {}
        _set_ax_messaging_timeout(self._app_ref, 5.0)
        _enable_manual_ax_if_electron(self._app_ref, self._pid)

        if prime:
            if not wait_for_web_ax(self._pid):
                warnings.warn(
                    f"Electron/CEF/WKWebView AXWebArea for PID {self._pid} not ready after timeout",
                    stacklevel=2,
                )

        if wait_for_ready:
            self._wait_until_ready(ready_timeout)

    def _wait_until_ready(self, timeout):
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                err, role = AXUIElementCopyAttributeValue(self._app_ref, "AXRole", None)
                if err == 0 and role:
                    err, children = AXUIElementCopyAttributeValue(
                        self._app_ref, "AXChildren", None
                    )
                    if err == 0 and _iter_elements(children):
                        return
                    err, windows = AXUIElementCopyAttributeValue(
                        self._app_ref, "AXWindows", None
                    )
                    if err == 0 and _iter_elements(windows):
                        return
            except Exception:
                pass
            time.sleep(0.3)
        warnings.warn(f"AX tree for PID {self._pid} not ready after {timeout}s", stacklevel=2)

    def _find_pid_by_name(self, name):
        search_name = name[:15]
        uid = str(os.getuid())
        result = subprocess.run(
            ["pgrep", "-u", uid, "-x", search_name], capture_output=True, text=True
        )
        if result.returncode != 0:
            result = subprocess.run(
                ["pgrep", "-u", uid, "-f", search_name], capture_output=True, text=True
            )
        if result.returncode != 0:
            raise RuntimeError(f"Process '{name}' not found")
        return int(result.stdout.strip().split("\n")[0])

    # ── Core API ──

    def find(
        self,
        role=None,
        name=None,
        name_contains=None,
        value=None,
        enabled=None,
        max_results=50,
        root_id=None,
        max_depth=None,
    ):
        root_ref = self._get_ref(root_id) if root_id else self._app_ref
        if root_ref is None:
            return []
        results = []
        visited = set()

        def _recurse(ref, depth):
            if max_depth is not None and depth > max_depth:
                return
            if len(results) >= max_results:
                return
            key = _ref_key(ref)
            if key in visited:
                return
            visited.add(key)

            # Filter role BEFORE reading title/description/value/enabled/actions IPC attrs.
            role_raw = self._get_attr(ref, "AXRole", "")
            mapped_role = _normalize_role(role_raw)
            matched = not role or mapped_role == role

            title = _UNSET
            description = _UNSET
            el_value = _UNSET
            el_enabled = _UNSET

            if matched and (name or name_contains):
                title = self._get_attr(ref, "AXTitle", "")
                title_candidates = _name_candidates(title)
                if not _name_matches_candidates(title_candidates, name, name_contains):
                    description = self._get_attr(ref, "AXDescription", "")
                    all_candidates = _name_candidates(title, description)
                    if not _name_matches_candidates(all_candidates, name, name_contains):
                        matched = False

            if matched and value is not None:
                el_value = self._get_attr(ref, "AXValue", "")
                if not _value_matches(el_value, value):
                    matched = False

            if matched and enabled is not None:
                el_enabled = self._get_attr(ref, "AXEnabled", True)
                if el_enabled != enabled:
                    matched = False

            if matched:
                el = self._build_element(
                    ref,
                    role_raw=role_raw,
                    title=title,
                    description=description,
                    value=el_value,
                    enabled=el_enabled,
                )
                results.append(el)
                if len(results) >= max_results:
                    return

            if max_depth is not None and depth >= max_depth:
                return

            for child in self._child_refs(ref, include_windows=(ref is self._app_ref)):
                _recurse(child, depth + 1)
                if len(results) >= max_results:
                    return

        _recurse(root_ref, 0)
        return results

    def action(self, element_id, action_name):
        verifier_helpers.check_desktop_unlocked()
        ref = self._get_ref(element_id)
        if ref is None:
            return False
        try:
            err = AXUIElementPerformAction(ref, action_name)
            return err == 0
        except Exception:
            return False

    def click_element_cg(self, element_id):
        """Simulate a real mouse click at the element's screen position via `verifier_helpers.click_at`.

        Enforces `check_desktop_unlocked()` before posting mouse events.
        """
        ref = self._get_ref(element_id)
        if ref is None:
            return False
        center = self._get_element_center(ref)
        if center is None:
            return False
        verifier_helpers.click_at(center[0], center[1])
        return True

    def get(self, element_id, attributes):
        ref = self._get_ref(element_id) if element_id else self._app_ref
        if ref is None:
            return {}
        result = {}
        for attr in attributes:
            try:
                err, val = AXUIElementCopyAttributeValue(ref, attr, None)
                if err == 0:
                    result[attr] = self._serialize_value(val)
                else:
                    result[attr] = None
            except Exception:
                result[attr] = None
        return result

    def activate(self):
        """Bring the bound app to the foreground via NSRunningApplication."""
        return verifier_helpers.activate_pid(self._pid)

    def set_value(self, element_id, value):
        verifier_helpers.check_desktop_unlocked()
        ref = self._get_ref(element_id)
        if ref is None:
            return False
        try:
            err = AXUIElementSetAttributeValue(ref, "AXValue", value)
            return err == 0
        except Exception:
            return False

    def get_pid(self, element_id=None):
        ref = self._get_ref(element_id) if element_id else self._app_ref
        if ref is None:
            return -1
        try:
            err, pid = AXUIElementGetPid(ref, None)
            return pid if err == 0 else -1
        except Exception:
            return -1

    def dump_snapshot(
        self,
        *,
        bundle_id: Optional[str] = None,
        capture_dir=None,
        out=None,
        root: Optional[str] = None,
        skip_menubar: bool = True,
        skip_apple_menu: bool = False,
        max_depth: Optional[int] = None,
        max_nodes: Optional[int] = None,
        frames: bool = True,
        timeout: float = 30.0,
        cache_dir=None,
    ) -> dict:
        """Capture a native `native/ax.swift dump` AX snapshot (`{"roots": [...]}`) for this app."""
        return dump_ax_snapshot(
            self._pid,
            bundle_id=bundle_id,
            capture_dir=capture_dir,
            out=out,
            root=root,
            skip_menubar=skip_menubar,
            skip_apple_menu=skip_apple_menu,
            max_depth=max_depth,
            max_nodes=max_nodes,
            frames=frames,
            timeout=timeout,
            cache_dir=cache_dir,
        )

    def tree(self, max_depth=5, root_id=None):
        root_ref = self._get_ref(root_id) if root_id else self._app_ref
        if root_ref is None:
            return None
        visited = set()

        def _build(ref, depth):
            el = self._ref_to_element(ref)
            node = {
                "role": el.role,
                "name": el.name,
                "id": el.id,
                "actions": el.actions,
            }
            if el.value:
                node["value"] = str(el.value)[:100]
            key = _ref_key(ref)
            if key in visited:
                return node
            visited.add(key)
            if depth < max_depth:
                children = self._child_refs(ref, include_windows=(ref is self._app_ref))
                if children:
                    child_nodes = [
                        _build(c, depth + 1) for c in children if _ref_key(c) not in visited
                    ]
                    if child_nodes:
                        node["children"] = child_nodes
            return node

        return _build(root_ref, 0)

    # ── Capability-based Search ──

    def find_clickable(self, root_id=None, max_results=50):
        all_elements = self._walk_tree(root_id, max_results * 3)
        clickable = []
        for el in all_elements:
            if "AXPress" in el.actions or "AXConfirm" in el.actions:
                subrole = self._get_attr(el.ref, "AXSubrole", "")
                if subrole in (
                    "AXCloseButton",
                    "AXMinimizeButton",
                    "AXZoomButton",
                    "AXFullScreenButton",
                ):
                    continue
                clickable.append(el)
                if len(clickable) >= max_results:
                    break
        return clickable

    def find_text_elements(self, root_id=None, max_results=100):
        all_elements = self._walk_tree(root_id, max_results * 3)
        text_elements = []
        for el in all_elements:
            text = (
                self._get_attr(el.ref, "AXValue", "")
                or self._get_attr(el.ref, "AXTitle", "")
                or self._get_attr(el.ref, "AXDescription", "")
                or el.name
                or ""
            )
            if isinstance(text, str) and text.strip():
                el.text = text.strip()
                text_elements.append(el)
                if len(text_elements) >= max_results:
                    break
        return text_elements

    def wait_for(
        self,
        role=None,
        name=None,
        timeout=5.0,
        max_results=1,
        name_contains=None,
        value=None,
        enabled=None,
        root_id=None,
        max_depth=None,
    ):
        deadline = time.time() + float(timeout)
        while True:
            results = self.find(
                role=role,
                name=name,
                name_contains=name_contains,
                value=value,
                enabled=enabled,
                max_results=max_results,
                root_id=root_id,
                max_depth=max_depth,
            )
            if results:
                return results
            remaining = deadline - time.time()
            if remaining <= 0:
                break
            time.sleep(min(0.3, remaining))
        return []

    # ── Internal ──

    def _child_refs(self, ref, *, include_windows: bool = False) -> list:
        kids = []
        err, children = _copy_attr(ref, "AXChildren")
        if err == 0:
            kids.extend(_iter_elements(children))
        if include_windows:
            err, windows = _copy_attr(ref, "AXWindows")
            if err == 0:
                kids.extend(_iter_elements(windows))
        return kids

    def _walk_tree(self, root_id, max_count):
        root_ref = self._get_ref(root_id) if root_id else self._app_ref
        if root_ref is None:
            return []
        results = []
        visited = set()

        def _recurse(ref):
            if len(results) >= max_count:
                return
            key = _ref_key(ref)
            if key in visited:
                return
            visited.add(key)
            el = self._ref_to_element(ref)
            results.append(el)
            if len(results) >= max_count:
                return
            for child in self._child_refs(ref, include_windows=(ref is self._app_ref)):
                _recurse(child)
                if len(results) >= max_count:
                    return

        _recurse(root_ref)
        return results

    def _build_element(
        self,
        ref,
        *,
        role_raw=_UNSET,
        title=_UNSET,
        description=_UNSET,
        value=_UNSET,
        enabled=_UNSET,
    ):
        try:
            el_id = str(hash(ref))
        except TypeError:
            el_id = str(id(ref))
        self._element_cache[el_id] = ref

        if role_raw is _UNSET:
            role_raw = self._get_attr(ref, "AXRole", "")
        role = _normalize_role(role_raw)

        if title is _UNSET:
            title = self._get_attr(ref, "AXTitle", "")
        if description is _UNSET:
            description = "" if title else self._get_attr(ref, "AXDescription", "")
        name = title or description

        if value is _UNSET:
            value = self._get_attr(ref, "AXValue", "")
        if enabled is _UNSET:
            enabled = self._get_attr(ref, "AXEnabled", True)

        actions = []
        try:
            err, action_names = AXUIElementCopyActionNames(ref, None)
            if err == 0 and action_names:
                actions = list(action_names)
        except Exception:
            pass

        return AXElement(
            id=el_id,
            role=role,
            name=name,
            value=value,
            enabled=enabled,
            actions=actions,
            ref=ref,
        )

    def _ref_to_element(self, ref):
        return self._build_element(ref)

    def _get_ref(self, element_id):
        return self._element_cache.get(element_id)

    def _get_element_center(self, ref):
        """Return (x, y) screen coordinates of the element's center using AXValue decoding."""
        pos = self._serialize_value(self._get_attr(ref, "AXPosition", None))
        size = self._serialize_value(self._get_attr(ref, "AXSize", None))
        if not (isinstance(pos, dict) and isinstance(size, dict)):
            return None
        if not ({"x", "y"} <= pos.keys() and {"width", "height"} <= size.keys()):
            return None
        return (pos["x"] + size["width"] / 2.0, pos["y"] + size["height"] / 2.0)

    def _get_attr(self, ref, attr_name, default=None):
        try:
            err, val = AXUIElementCopyAttributeValue(ref, attr_name, None)
            return val if err == 0 else default
        except Exception:
            return default

    def _matches(self, el, role, name, name_contains, value, enabled, *, title=None, description=None):
        if role and el.role != role:
            return False
        if name or name_contains:
            candidates = _name_candidates(title, description, el.name)
            if not _name_matches_candidates(candidates, name, name_contains):
                return False
        if value is not None and not _value_matches(el.value, value):
            return False
        if enabled is not None and el.enabled != enabled:
            return False
        return True

    def _serialize_value(self, val):
        if val is None:
            return None
        if isinstance(val, (str, int, float, bool)):
            return val
        if hasattr(val, "width") and hasattr(val, "height"):
            return {"width": float(val.width), "height": float(val.height)}
        if hasattr(val, "x") and hasattr(val, "y"):
            return {"x": float(val.x), "y": float(val.y)}
        try:
            ok, size = AXValueGetValue(val, kAXValueCGSizeType, None)
            if ok and hasattr(size, "width") and hasattr(size, "height"):
                return {"width": float(size.width), "height": float(size.height)}
        except Exception:
            pass
        try:
            ok, point = AXValueGetValue(val, kAXValueCGPointType, None)
            if ok and hasattr(point, "x") and hasattr(point, "y"):
                return {"x": float(point.x), "y": float(point.y)}
        except Exception:
            pass
        return str(val)

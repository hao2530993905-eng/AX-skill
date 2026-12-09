import fcntl
import importlib.util
import json
import os
import plistlib
import subprocess
import sys
import uuid
from pathlib import Path

from .core import require, sha256, tree_sha256

NATIVE = Path(__file__).with_name("native")
BLACKBOX_MODULES = (
    "pytest",
    "pytest_check",
    "numpy",
    "PIL",
    "objc",
    "Quartz",
    "ApplicationServices",
    "Vision",
)


def _module_available(name):
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def blackbox_status():
    modules = {name: _module_available(name) for name in BLACKBOX_MODULES}
    return {
        "ready": all(modules.values()),
        "optional": True,
        "modules": modules,
        "install_hint": "uv sync --extra blackbox",
    }


def visual_status():
    from .ui_scoring import lpips_availability

    numpy_ok = _module_available("numpy")
    pillow_ok = _module_available("PIL")
    torch_ok = _module_available("torch")
    torchvision_ok = _module_available("torchvision")
    lpips_pkg_ok = _module_available("lpips")
    lpips_info = lpips_availability()
    modules = {
        "numpy": numpy_ok,
        "pillow": pillow_ok,
        "torch": torch_ok,
        "torchvision": torchvision_ok,
        "lpips": lpips_pkg_ok,
    }
    return {
        "ready": bool(numpy_ok and pillow_ok and lpips_info["available"]),
        "optional": True,
        "numpy": numpy_ok,
        "pillow": pillow_ok,
        "lpips": lpips_info["available"],
        "lpips_backend": lpips_info["backend"],
        "ssim_psnr_ready": True,
        "modules": modules,
        "missing": [name for name, ok in modules.items() if not ok],
        "install_hint": "uv sync --extra visual  # or: pip install '.[visual]'",
    }


def _is_cached_binary_valid(binary: Path) -> bool:
    return binary.is_file() and os.access(binary, os.X_OK)


def build(cache, *, names=("ax", "environment", "process", "input")):
    require(sys.platform == "darwin", "正式 GUI 回放仅支持 macOS")
    cache = Path(cache).expanduser().resolve()
    cache.mkdir(parents=True, exist_ok=True)
    result = {}
    for name in names:
        source = NATIVE / f"{name}.swift"
        binary = cache / f"{name}-{sha256(source)[:16]}"
        if not _is_cached_binary_valid(binary):
            lock_path = cache / f".{binary.name}.lock"
            with lock_path.open("a", encoding="utf-8") as lock_file:
                fcntl.flock(lock_file, fcntl.LOCK_EX)
                try:
                    if not _is_cached_binary_valid(binary):
                        tmp_binary = cache / f".{binary.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp"
                        try:
                            subprocess.run(
                                ["xcrun", "swiftc", str(source), "-o", str(tmp_binary)],
                                check=True,
                                capture_output=True,
                                text=True,
                            )
                            os.replace(tmp_binary, binary)
                        except BaseException:
                            tmp_binary.unlink(missing_ok=True)
                            raise
                finally:
                    fcntl.flock(lock_file, fcntl.LOCK_UN)
        result[name] = str(binary)
    return result


def desktop_session():
    raw = subprocess.run(["/usr/sbin/ioreg", "-a", "-n", "Root", "-d", "1"],
                         check=True, capture_output=True).stdout
    value = plistlib.loads(raw)
    require(type(value.get("IOConsoleLocked")) is bool, "无法确认桌面锁定状态")
    return {"locked": value["IOConsoleLocked"], "source": "ioreg:Root.IOConsoleLocked"}


def canonical_app_path(value):
    if not isinstance(value, str) or not value.strip():
        return None
    return str(Path(value).expanduser().resolve())


def same_app_path(left, right):
    left_path = canonical_app_path(left)
    right_path = canonical_app_path(right)
    return left_path is not None and left_path == right_path


def app_identity(path):
    path = Path(path).expanduser().resolve()
    require(path.is_dir() and path.suffix == ".app", "交付路径须为真实 .app 目录")
    with (path / "Contents/Info.plist").open("rb") as handle:
        info = plistlib.load(handle)
    executable = path / "Contents/MacOS" / info["CFBundleExecutable"]
    require(executable.resolve().is_relative_to(path) and executable.is_file(), "App 可执行文件无效")
    signature = subprocess.run(["/usr/bin/codesign", "-d", "--verbose=4", str(path)], check=False,
                               capture_output=True, text=True, timeout=30)
    if signature.returncode == 0:
        subprocess.run(["/usr/bin/codesign", "--verify", "--strict", str(path)], check=True,
                       capture_output=True, text=True, timeout=30)
        code_signature = signature.stderr
    elif "code object is not signed at all" in (signature.stderr or ""):
        code_signature = "unsigned"
    else:
        raise subprocess.CalledProcessError(signature.returncode, signature.args, output=signature.stdout,
                                            stderr=signature.stderr)
    identity = {
        "path": str(path), "bundle_id": info["CFBundleIdentifier"],
        "version": info.get("CFBundleShortVersionString"), "build": info.get("CFBundleVersion"),
        "executable_sha256": sha256(executable), "app_sha256": tree_sha256(path),
        "code_signature": code_signature,
    }
    display_name = info.get("CFBundleDisplayName")
    if isinstance(display_name, str) and display_name.strip():
        identity["display_name"] = display_name.strip()
    bundle_name = info.get("CFBundleName")
    if isinstance(bundle_name, str) and bundle_name.strip():
        identity["bundle_name"] = bundle_name.strip()
    return identity


def doctor(cache):
    binaries = build(cache)
    environment = json.loads(subprocess.run([binaries["environment"]], check=True, capture_output=True,
                                             text=True, timeout=20).stdout)
    return {"platform": sys.platform, "python": sys.version.split()[0], "binaries": binaries,
            "environment": environment, "desktop": desktop_session(),
            "blackbox": blackbox_status(),
            "visual": visual_status(),
            "pid": os.getpid(), "visual_capture_performed": False}

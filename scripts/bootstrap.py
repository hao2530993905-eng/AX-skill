import argparse
import ctypes
import datetime
import json
import os
import platform
import re
import shutil
import subprocess
import sys
from pathlib import Path

_SCRIPTS_DIR = str(Path(__file__).resolve().parent)
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

from benchmark_harness.macos import blackbox_status, visual_status  # noqa: E402
from common import sha256_file, write_json  # noqa: E402

NETWORK_TIMEOUT = 600
DOWNLOAD_TIMEOUT = 1800
PLUGINS = {"computer_use": "computer-use"}
# 独立 headless 分析固定使用 Ghidra 12.1.x 与 JDK 21。
GHIDRA_ROOT_NAME = "ghidra_12.1.4_PUBLIC"
GHIDRA_ARCHIVE = "ghidra_12.1.4_PUBLIC_20260921.zip"
GHIDRA_URL = ("https://github.com/NationalSecurityAgency/ghidra/releases/download/"
              "Ghidra_12.1.4_build/ghidra_12.1.4_PUBLIC_20260921.zip")
GHIDRA_SHA256 = "ddac49f903da9d5bac833e5cc79395098b9c33cfd3279be5f31bd00387d2d4db"
JDK_PACKAGES = {
    "arm64": {
        "name": "OpenJDK21U-jdk_aarch64_mac_hotspot_21.0.12.1_1.tar.gz",
        "url": ("https://github.com/adoptium/temurin21-binaries/releases/download/"
                "jdk-21.0.12.1%2B1/OpenJDK21U-jdk_aarch64_mac_hotspot_21.0.12.1_1.tar.gz"),
        "sha256": "3623232f33a9c3baadf304480b2535f9a3cba8a58d42ecbb438ba267315d9998",
    },
}
DECOMPILER_OS = {"arm64": "mac_arm_64"}


def execute(argv, timeout):
    # 使用参数数组；不把路径或 JSON 当作 shell 代码。
    env = dict(os.environ, NO_COLOR="1")
    return subprocess.run(argv, text=True, capture_output=True, timeout=timeout, env=env)


def failure(argv, proc):
    return RuntimeError(f"{argv[0]} 退出码 {proc.returncode}: "
                        f"{(proc.stderr or proc.stdout).strip()[-1600:]}")


def run(argv, timeout=60):
    proc = execute(argv, timeout)
    if proc.returncode:
        raise failure(argv, proc)
    return proc.stdout.strip()


def probe(argv):
    try:
        return run(argv, timeout=15)
    except (OSError, subprocess.SubprocessError, RuntimeError):
        return None


def normalized_arch(machine=None):
    raw = platform.machine() if machine is None else machine
    return "arm64" if raw == "aarch64" else raw


def host_cpu():
    machine = normalized_arch()
    if machine not in JDK_PACKAGES:
        raise RuntimeError(f"当前 CPU 架构 {platform.machine()} 没有对应的 Ghidra 与 JDK 安装包。")
    return machine


def java_major(text):
    match = re.search(r'version "(?:1\.)?(\d+)', text or "")
    return int(match.group(1)) if match else None


def ghidra_version_accepted(version):
    match = re.fullmatch(r"(\d+)\.(\d+)(?:\.(\d+))?([-+].*)?", version or "")
    return bool(match) and (int(match.group(1)), int(match.group(2))) == (12, 1)


def ghidra_root_ready(root):
    try:
        cpu = host_cpu()
    except RuntimeError:
        return False
    root = Path(root)
    properties = root / "Ghidra" / "application.properties"
    headless = root / "support" / "analyzeHeadless"
    decompiler = (root / "Ghidra" / "Features" / "Decompiler" / "os"
                  / DECOMPILER_OS[cpu] / "decompile")
    if not (properties.is_file() and os.access(headless, os.X_OK) and os.access(decompiler, os.X_OK)):
        return False
    version = next((line.split("=", 1)[1].strip() for line in
                    properties.read_text(encoding="utf-8", errors="replace").splitlines()
                    if line.startswith("application.version=")), "")
    return ghidra_version_accepted(version)


def jdk_ready(home):
    home = Path(home)
    java, javac = home / "bin" / "java", home / "bin" / "javac"
    if not (os.access(java, os.X_OK) and os.access(javac, os.X_OK)):
        return False
    proc = execute([str(java), "-version"], timeout=30)
    if proc.returncode:
        return False
    major = java_major((proc.stderr or "") + (proc.stdout or ""))
    return major is not None and major >= 21


def download_verified(url, dest, expected):
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.is_file() and sha256_file(dest) == expected:
        return dest
    partial = dest.with_suffix(dest.suffix + ".partial")
    run(["curl", "-fL", "--retry", "3", "-o", str(partial), url], timeout=DOWNLOAD_TIMEOUT)
    os.replace(partial, dest)
    if sha256_file(dest) != expected:
        dest.unlink()
        raise RuntimeError(f"下载校验失败：{dest.name}")
    return dest


def clear_quarantine(path):
    run(["xattr", "-cr", str(path)])


def ensure_ghidra():
    configured = os.environ.get("GHIDRA_INSTALL_DIR")
    if configured:
        if not ghidra_root_ready(configured):
            raise RuntimeError(f"GHIDRA_INSTALL_DIR 不是可用的 Ghidra 12.1.x：{configured}")
        return Path(configured)
    dest = state_dir() / "ghidra" / GHIDRA_ROOT_NAME
    if ghidra_root_ready(dest):
        return dest
    if dest.exists():
        shutil.rmtree(dest)
    archive = download_verified(GHIDRA_URL, state_dir() / "cache" / GHIDRA_ARCHIVE, GHIDRA_SHA256)
    staging = state_dir() / "ghidra" / ".extract"
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True)
    run(["ditto", "-x", "-k", str(archive), str(staging)], timeout=DOWNLOAD_TIMEOUT)
    clear_quarantine(staging)
    extracted = staging / GHIDRA_ROOT_NAME
    for relative in ("support/analyzeHeadless",
                     f"Ghidra/Features/Decompiler/os/{DECOMPILER_OS[host_cpu()]}/decompile"):
        binary = extracted / relative
        if binary.is_file():
            binary.chmod(binary.stat().st_mode | 0o755)
    if not ghidra_root_ready(extracted):
        raise RuntimeError("解压后的 Ghidra 不是可用的 12.1.x 安装。")
    os.replace(extracted, dest)
    shutil.rmtree(staging)
    return dest


def existing_jdk():
    configured = os.environ.get("JAVA_HOME")
    if configured and jdk_ready(configured):
        return Path(configured)
    home = probe(["/usr/libexec/java_home", "-v", "21"])
    if home and jdk_ready(home):
        return Path(home)
    return None


def ensure_jdk():
    found = existing_jdk()
    if found:
        return found
    dest_root = state_dir() / "jdk"
    installed = next((home for home in dest_root.glob("*/Contents/Home") if jdk_ready(home)), None)
    if installed:
        return installed
    package = JDK_PACKAGES[host_cpu()]
    archive = download_verified(package["url"], state_dir() / "cache" / package["name"], package["sha256"])
    if dest_root.exists():
        shutil.rmtree(dest_root)
    dest_root.mkdir(parents=True)
    run(["tar", "-xzf", str(archive), "-C", str(dest_root)], timeout=DOWNLOAD_TIMEOUT)
    clear_quarantine(dest_root)
    for binary in dest_root.glob("*/Contents/Home/bin/*"):
        if binary.is_file():
            binary.chmod(binary.stat().st_mode | 0o755)
    installed = next((home for home in dest_root.glob("*/Contents/Home") if jdk_ready(home)), None)
    if installed is None:
        raise RuntimeError("解压后的 JDK 不是可用的 JDK 21 或更新版本。")
    return installed


def ensure_analysis_engines():
    java_home, ghidra = ensure_jdk(), ensure_ghidra()
    return {"java_home": str(java_home), "ghidra": str(ghidra)}


def state_dir():
    value = os.environ.get("REPLICA_STATE_DIR")
    return Path(value).expanduser().resolve() if value else Path.home() / ".local/share/replicate-macos-app"


def codex_cli():
    path = shutil.which("codex") or os.environ.get("CODEX_CLI_PATH")
    return path if path and Path(path).is_file() else None


def accessibility_trusted():
    # 检查的是运行本脚本的 App（如 Codex）是否有辅助功能权限，bin/ax 继承同一授权。
    services = ctypes.CDLL("/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices")
    services.AXIsProcessTrusted.restype = ctypes.c_bool
    return bool(services.AXIsProcessTrusted())


def _core_graphics_preflight(symbol):
    cg = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
    func = getattr(cg, symbol)
    func.restype = ctypes.c_bool
    return bool(func())


def screen_recording_trusted():
    # 与 benchmark_harness/native/environment.swift 的 CGPreflightScreenCaptureAccess() 保持一致。
    return _core_graphics_preflight("CGPreflightScreenCaptureAccess")


def post_event_trusted():
    # 与 benchmark_harness/native/environment.swift 的 CGPreflightPostEventAccess() 保持一致。
    return _core_graphics_preflight("CGPreflightPostEventAccess")


def plugin_status(codex):
    listing = json.loads(run([codex, "plugin", "list", "--json", "--available"], timeout=NETWORK_TIMEOUT))
    report = {}
    for key, name in PLUGINS.items():
        entries = [item for group in ("installed", "available") for item in listing.get(group, [])
                   if item.get("name") == name]
        installed = [item for item in entries if item.get("installed")]
        report[key] = {"installed": bool(installed),
                       "enabled": any(item.get("enabled") for item in installed),
                       "plugin_ids": sorted({item["pluginId"] for item in installed or entries})}
    return report


def analysis_engine_status():
    warnings = []
    try:
        host_cpu()
        arch_supported = True
    except RuntimeError as exc:
        arch_supported = False
        warnings.append(str(exc))
    configured = os.environ.get("GHIDRA_INSTALL_DIR")
    ghidra = None
    if arch_supported:
        if configured:
            if ghidra_root_ready(configured):
                ghidra = configured
            else:
                warnings.append(f"忽略不兼容的 GHIDRA_INSTALL_DIR：{configured}")
        if ghidra is None:
            candidate = state_dir() / "ghidra" / GHIDRA_ROOT_NAME
            ghidra = str(candidate) if ghidra_root_ready(candidate) else None
    elif configured:
        warnings.append(f"忽略不兼容的 GHIDRA_INSTALL_DIR：{configured}")
    configured_java = os.environ.get("JAVA_HOME")
    java = existing_jdk()
    if configured_java and not jdk_ready(configured_java):
        warnings.append(f"忽略不兼容的 JAVA_HOME：{configured_java}")
    if java is None:
        java = next((home for home in (state_dir() / "jdk").glob("*/Contents/Home") if jdk_ready(home)), None)
    result = {"ghidra": ghidra, "java_home": None if java is None else str(java)}
    if warnings:
        result["warnings"] = warnings
    return result


def macos_version():
    if sys.platform != "darwin":
        return None
    version = platform.mac_ver()[0]
    return version or None


def macos_version_ok(version=None):
    value = macos_version() if version is None else version
    if not value:
        return False
    try:
        return int(value.split(".")[0]) >= 14
    except ValueError:
        return False


def check():
    mac = sys.platform == "darwin"
    mac_ver = macos_version() if mac else None
    codex = codex_cli()
    raw_arch = platform.machine()
    arch_ok = normalized_arch(raw_arch) in JDK_PACKAGES
    accessibility = accessibility_trusted() if mac else None
    screen_recording = screen_recording_trusted() if mac else None
    post_event = post_event_trusted() if mac else None
    warnings = []
    if not arch_ok:
        warnings.append(f"仅支持 Apple Silicon 原生 arm64 Python，当前为 {raw_arch}（请勿在 Rosetta 下运行）。")
    if mac and macos_version_ok(mac_ver) is False:
        warnings.append(f"需要 macOS 14.0 及以上版本，当前为 {mac_ver or '未知'}。")
    if mac:
        if not accessibility:
            warnings.append("缺少辅助功能权限（accessibility）；请在系统设置中授权 Agent 宿主。")
        if not screen_recording:
            warnings.append("缺少屏幕录制权限（screen_recording）；请在系统设置中授权 Agent 宿主。")
        if not post_event:
            warnings.append("缺少发送输入事件权限（post_event）；请在系统设置中授权 Agent 宿主。")
    result = {
        "macos": mac, "macos_version": mac_ver, "macos_ok": macos_version_ok(mac_ver) if mac else None,
        "arch": raw_arch, "arch_ok": arch_ok,
        "python": sys.version.split()[0], "python_ok": sys.version_info >= (3, 9),
        "cli_tools": {name: shutil.which(name) for name in
                      ("file", "plutil", "otool", "nm", "strings", "codesign", "sqlite3", "rg", "jq", "node", "npm", "npx")},
        "swift": probe(["xcrun", "--find", "swift"]) if mac else None,
        "accessibility": accessibility,
        "screen_recording": screen_recording,
        "post_event": post_event,
        "permissions": ({"accessibility": accessibility, "screen_recording": screen_recording,
                         "post_event": post_event} if mac else None),
        "codex_cli": codex,
        # 只读检查不请求插件仓库；--install 需要时再查询 marketplace。
        "plugins": "unchecked: 只读检查不联网，插件清单在 --install 时核对" if codex else "unchecked: 找不到 codex CLI",
        "analysis_engines": analysis_engine_status() if mac else None,
        "blackbox": blackbox_status(),
        "visual": visual_status(),
        "live_session": "unknown: 安装状态不代表当前会话已加载 Computer Use 插件 Skill",
    }
    if warnings:
        result["warnings"] = warnings
    return result


def install_plugin(codex, name, status):
    if status["installed"]:
        if not status["enabled"]:
            raise RuntimeError(f"{name} 已安装但未启用；请在 Codex 的 Plugins 中启用。")
        return {"status": "ready", "plugin_id": status["plugin_ids"][0]}
    candidates = status["plugin_ids"]
    if not candidates:
        raise RuntimeError(f"已配置的 marketplace 中没有 {name}；请在 Codex 桌面版的 Plugins 中安装。")
    if len(candidates) > 1:
        raise RuntimeError(f"{name} 有多个来源 {candidates}；请让用户选择后运行 "
                           f"codex plugin add {name}@<marketplace>。")
    result = json.loads(run([codex, "plugin", "add", candidates[0], "--json"], timeout=NETWORK_TIMEOUT))
    return {"status": "installed", "plugin_id": candidates[0], "result": result}


def install(readiness, with_ghidra=False):
    if not readiness["macos"]:
        raise RuntimeError("安装必须在用户的 Mac 上运行。")
    if readiness.get("macos_ok") is False:
        raise RuntimeError(f"需要 macOS 14.0 及以上版本，当前为 {readiness.get('macos_version') or '未知'}。")
    if readiness.get("arch_ok") is False or readiness.get("arch") not in (None, "arm64", "aarch64"):
        raise RuntimeError(f"仅支持 Apple Silicon 原生 arm64 Python，当前为 {readiness.get('arch')}（请勿在 Rosetta 下运行）。")
    if readiness.get("python_ok") is False:
        raise RuntimeError(f"需要 Python 3.9 及以上版本，当前为 {readiness.get('python') or '未知'}。")
    codex = readiness["codex_cli"]
    root = state_dir()
    root.mkdir(parents=True, exist_ok=True)
    report = {"timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(),
              "plugins": {}, "analysis_engines": None, "user_actions": []}
    if codex is None:
        for key in PLUGINS:
            report["plugins"][key] = {"status": "skipped", "reason": "未检测到 codex CLI"}
        report["user_actions"].append("未检测到 codex CLI；已跳过插件安装，继续使用宿主自带的桌面操作能力。")
    else:
        statuses = readiness.get("plugins")
        plugin_list_error = None
        if not isinstance(statuses, dict):
            try:
                statuses = plugin_status(codex)
            except (OSError, ValueError, subprocess.SubprocessError, RuntimeError) as exc:
                plugin_list_error = str(exc)
                statuses = None
        if plugin_list_error is not None:
            for key in PLUGINS:
                report["plugins"][key] = {"status": "action_required", "error": plugin_list_error}
            report["user_actions"].append(f"无法通过 codex CLI 检查插件状态（{plugin_list_error}）；请在 Codex 中手动安装并启用 computer-use 插件。")
        else:
            for key, name in PLUGINS.items():
                try:
                    report["plugins"][key] = install_plugin(codex, name, statuses[key])
                except (OSError, ValueError, subprocess.SubprocessError, RuntimeError) as exc:
                    report["plugins"][key] = {"status": "action_required", "error": str(exc)}
                    report["user_actions"].append(str(exc))
    if with_ghidra:
        report["analysis_engines"] = ensure_analysis_engines()
    if not readiness["swift"]:
        report["user_actions"].append("准备可用的 Swift 工具链；需要 Xcode 的工程再安装或选择完整 Xcode。")
    report["user_actions"].append("按系统提示授予 Computer Use 屏幕录制和辅助功能权限，并允许访问目标 App。")
    if not readiness.get("accessibility"):
        report["user_actions"].append("在「系统设置 → 隐私与安全性 → 辅助功能」中允许 Agent 宿主。")
    if readiness.get("screen_recording") is False:
        report["user_actions"].append("在「系统设置 → 隐私与安全性 → 屏幕录制与系统音频录制」中允许 Agent 宿主。")
    if readiness.get("post_event") is False:
        report["user_actions"].append("在「系统设置 → 隐私与安全性 → 辅助功能」中确认 Agent 宿主已授予发送输入事件（post_event）权限。")
    if any(item["status"] == "installed" for item in report["plugins"].values()):
        report["user_actions"].append("重启或重连 Agent 会话加载新安装的插件，随后在活动会话验证各工具。")
    report["status"] = "dependencies_prepared"
    write_json(root / "installation.json", report)
    return report


def main():
    parser = argparse.ArgumentParser(description="检查本地分析工具与 macOS 插件；按需准备独立 Ghidra。")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="只读检查，不安装包、不写客户端配置")
    mode.add_argument("--install", action="store_true", help="准备 Computer Use 插件")
    parser.add_argument("--with-ghidra", action="store_true", help="配合 --install 准备 Ghidra 与 JDK")
    args = parser.parse_args()
    if args.with_ghidra and not args.install:
        parser.error("--with-ghidra 必须与 --install 一起使用")
    try:
        readiness = check()
        report = install(readiness, with_ghidra=args.with_ghidra) if args.install else {"status": "checked", **readiness}
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    except (OSError, ValueError, subprocess.SubprocessError, RuntimeError) as exc:
        print(json.dumps({"status": "failed", "error": str(exc)}, ensure_ascii=False, indent=2))
        return 1


if __name__ == "__main__":
    sys.exit(main())

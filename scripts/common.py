import datetime
from contextlib import contextmanager
from contextvars import ContextVar
import fcntl
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path


def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def same_json(left, right):
    return json.dumps(left, ensure_ascii=False, sort_keys=True) == json.dumps(right, ensure_ascii=False, sort_keys=True)


def without_times(value):
    if isinstance(value, dict):
        return {key: without_times(item) for key, item in value.items() if key not in {"created_at", "updated_at"}}
    if isinstance(value, list):
        return [without_times(item) for item in value]
    return value


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write_json(path, value, fsync: bool = False):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(value, ensure_ascii=False, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            if fsync:
                os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise


def evidence_path(project, value):
    path = Path(value).expanduser()
    if path.is_absolute():
        return path
    root = Path(project).expanduser().resolve()
    return root / path if path.parts[:1] == ("replica",) else root / "replica" / path


_file_digests = ContextVar("file_digests", default=None)


@contextmanager
def file_digest_cache():
    token = _file_digests.set({})
    try:
        yield
    finally:
        _file_digests.reset(token)


def file_stamp(stat):
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def sha256_file(path):
    path = Path(path)
    cache = _file_digests.get()
    if cache is not None:
        stamp = file_stamp(path.stat())
        if stamp in cache:
            return cache[stamp]
    hasher = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            hasher.update(chunk)
        value = hasher.hexdigest()
        if cache is not None and stamp == file_stamp(os.fstat(handle.fileno())):
            cache[stamp] = value
    return value


def tree_sha256(root):
    # 相对路径、空目录、符号链接目标和文件内容共同确定摘要。
    entries = []

    def scan_error(error):
        raise error

    for directory, dirnames, filenames in os.walk(root, onerror=scan_error):
        base = Path(directory)
        for name in dirnames + filenames:
            path = base / name
            relative = path.relative_to(root).as_posix()
            if path.is_symlink():
                entries.append(f"l {relative} {os.readlink(path)}")
            elif path.is_dir():
                entries.append(f"d {relative}")
            else:
                entries.append(f"f {relative} {sha256_file(path)}")
    return hashlib.sha256("\n".join(sorted(entries)).encode()).hexdigest()


def process_info(pid):
    if type(pid) is not int or pid <= 1:
        raise ValueError("进程 PID 必须是大于 1 的整数")
    result = subprocess.run(
        ["/bin/ps", "-ww", "-p", str(pid), "-o", "lstart=", "-o", "stat=", "-o", "ucomm="],
        capture_output=True, text=True, env={**os.environ, "LC_ALL": "C"}, check=False)
    if result.returncode == 1 and not result.stdout.strip() and not result.stderr.strip():
        return None
    result.check_returncode()
    fields = result.stdout.strip().split(None, 6)
    if len(fields) != 7:
        raise RuntimeError(f"无法识别 PID {pid} 的 ps 输出")
    if fields[5].startswith("Z"):
        return None
    return {"pid": pid, "started_at": " ".join(fields[:5]), "name": fields[6]}


def _default_swift_cache_dir():
    state_root = os.environ.get("REPLICA_STATE_DIR")
    base = Path(state_root).expanduser().resolve() if state_root else Path.home() / ".local/share/replicate-macos-app"
    return base / "bin"


def compile_swift(source, binary_name, *, cache_dir=None, extra_args=()):
    source_path = Path(source).expanduser().resolve()
    if not source_path.is_file():
        raise FileNotFoundError(f"Swift 源码不存在：{source_path}")
    require(
        nonempty(binary_name) and "/" not in binary_name and "\\" not in binary_name
        and binary_name not in {".", ".."},
        f"无效的二进制名称：{binary_name}",
    )
    extra = tuple(str(arg) for arg in extra_args)
    source_hash = sha256_file(source_path)
    if extra:
        key_material = f"{source_hash}\0" + "\0".join(extra)
        cache_key = hashlib.sha256(key_material.encode("utf-8")).hexdigest()[:20]
    else:
        cache_key = source_hash[:20]

    base_dir = Path(cache_dir).expanduser().resolve() if cache_dir is not None else _default_swift_cache_dir()
    target_dir = base_dir / cache_key
    binary = target_dir / binary_name
    if binary.is_file():
        return {"path": str(binary), "status": "reused"}

    target_dir.mkdir(parents=True, exist_ok=True)
    lock_path = target_dir / f".{binary_name}.lock"
    with lock_path.open("a", encoding="utf-8") as lock_file:
        fcntl.flock(lock_file, fcntl.LOCK_EX)
        if binary.is_file():
            return {"path": str(binary), "status": "reused"}
        tmp_binary = target_dir / f".{binary_name}.{os.getpid()}.{uuid.uuid4().hex}.tmp"
        try:
            subprocess.run(
                ["xcrun", "swiftc", *extra, str(source_path), "-o", str(tmp_binary)],
                stdout=sys.stderr,
                check=True,
            )
            os.replace(tmp_binary, binary)
        except BaseException:
            tmp_binary.unlink(missing_ok=True)
            raise
    return {"path": str(binary), "status": "built"}

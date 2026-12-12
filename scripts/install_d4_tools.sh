#!/usr/bin/env bash
# Install D4 parsers on Apple Silicon macOS; no post-install tool probes.
set -euo pipefail

WITH_VISUAL=0
while [[ "$#" -gt 0 ]]; do
    case "$1" in
        --help|-h)
            printf '%s\n' 'Usage: bash scripts/install_d4_tools.sh [--with-visual]' \
                'Requires Apple Silicon macOS and Homebrew.' \
                'Installs Python parsers (and [blackbox]) in a managed Python 3.12 environment and CLI tools with Homebrew.' \
                '  --with-visual  Also install optional [visual] dependencies (lpips/torch/torchvision) for full U2 scoring.' \
                'AX_SKILL_STATE_DIR overrides ~/.local/share/software-ax-interface.'
            exit 0
            ;;
        --with-visual)
            WITH_VISUAL=1
            shift
            ;;
        *)
            printf '%s\n' "Unknown argument: $1. Use --help for usage." >&2
            exit 2
            ;;
    esac
done
if [[ "$(uname -s)" != "Darwin" || "$(uname -m)" != "arm64" ]]; then
    printf '%s\n' 'Run this installer on an Apple Silicon Mac using a native arm64 shell.' >&2
    exit 1
fi

BREW="$(command -v brew || true)"
if [[ -z "$BREW" && -x /opt/homebrew/bin/brew ]]; then
    BREW=/opt/homebrew/bin/brew
fi
if [[ -z "$BREW" ]]; then
    printf '%s\n' 'Homebrew is required. Install it from https://brew.sh and run this script again.' >&2
    exit 1
fi

SKILL_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
D4_ROOT="${AX_SKILL_STATE_DIR:-$HOME/.local/share/software-ax-interface}/d4-tools"
mkdir -p "$D4_ROOT"
D4_ROOT="$(cd -- "$D4_ROOT" && pwd)"
D4_PYTHON="$D4_ROOT/.venv/bin/python"
export UV_CACHE_DIR="$D4_ROOT/cache"
export UV_PYTHON_INSTALL_DIR="$D4_ROOT/python"

UV="$(command -v uv || true)"
if [[ -z "$UV" && -x /opt/homebrew/bin/uv ]]; then
    UV=/opt/homebrew/bin/uv
elif [[ -z "$UV" && -x "$HOME/.local/bin/uv" ]]; then
    UV="$HOME/.local/bin/uv"
fi

BREW_FORMULAE=(ffmpeg gdal assimp hdf5)
if [[ -z "$UV" ]]; then
    BREW_FORMULAE=(uv "${BREW_FORMULAE[@]}")
fi
"$BREW" install "${BREW_FORMULAE[@]}"
if [[ -z "$UV" ]]; then
    UV="$("$BREW" --prefix uv)/bin/uv"
fi
if [[ ! -x "$D4_PYTHON" ]]; then
    "$UV" venv --python 3.12 "$D4_ROOT/.venv"
fi

PACKAGES=(
    numpy pillow lxml beautifulsoup4 python-docx openpyxl python-pptx pypdf
    psd-tools mido music21 musicdiff ezdxf rhino3dm cadquery-ocp
    ifcopenshell ifcdiff usd-core OpenImageIO h5py scipy pyreadstat
    opentimelineio OpenTimelineIO-Plugins
)
SKILL_EXTRAS="blackbox"
if [[ "$WITH_VISUAL" -eq 1 ]]; then
    SKILL_EXTRAS="blackbox,visual"
fi
# Install the skill package in editable mode so Skill updates stay in sync with this interpreter.
"$UV" pip install --python "$D4_PYTHON" -e "${SKILL_DIR}[${SKILL_EXTRAS}]" "${PACKAGES[@]}"

FFMPEG_PREFIX="$("$BREW" --prefix ffmpeg)"
GDAL_PREFIX="$("$BREW" --prefix gdal)"
ASSIMP_PREFIX="$("$BREW" --prefix assimp)"
HDF5_PREFIX="$("$BREW" --prefix hdf5)"
NATIVE_PATH="$FFMPEG_PREFIX/bin:$GDAL_PREFIX/bin:$ASSIMP_PREFIX/bin:$HDF5_PREFIX/bin"
ENV_TMP="$D4_ROOT/env.sh.$$.tmp"
trap 'rm -f "$ENV_TMP"' EXIT
{
    printf 'export D4_TOOLS_PYTHON=%q\n' "$D4_PYTHON"
    printf 'export D4_TOOLS_MANIFEST=%q\n' "$D4_ROOT/tools.json"
    printf 'export PATH=%q:"$PATH"\n' "$D4_ROOT/.venv/bin:$NATIVE_PATH"
} > "$ENV_TMP"
mv -f "$ENV_TMP" "$D4_ROOT/env.sh"
trap - EXIT

# Persist invocation paths without importing parsers or probing installed commands.
"$D4_PYTHON" - "$D4_ROOT" "$SKILL_DIR" "$FFMPEG_PREFIX" "$GDAL_PREFIX" \
    "$ASSIMP_PREFIX" "$HDF5_PREFIX" "$UV" "$SKILL_EXTRAS" "${PACKAGES[@]}" <<'PY'
import json
import os
import sys
import tempfile
from pathlib import Path

root, skill, ffmpeg, gdal, assimp, hdf5, uv = map(Path, sys.argv[1:8])
extras = [item for item in sys.argv[8].split(",") if item]
manifest = root / "tools.json"
record = {
    "schema_version": 1,
    "python": str(root / ".venv/bin/python"),
    "environment_script": str(root / "env.sh"),
    "extras": extras,
    "python_packages": sys.argv[9:],
    "commands": {
        "ffmpeg": str(ffmpeg / "bin/ffmpeg"),
        "ffprobe": str(ffmpeg / "bin/ffprobe"),
        "gdal": str(gdal / "bin/gdal"),
        "gdalinfo": str(gdal / "bin/gdalinfo"),
        "gdal_translate": str(gdal / "bin/gdal_translate"),
        "assimp": str(assimp / "bin/assimp"),
        "h5diff": str(hdf5 / "bin/h5diff"),
        "uv": str(uv),
    },
}


def save(path, value):
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         prefix=path.name + ".", suffix=".tmp", delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(json.dumps(value, ensure_ascii=False, indent=2) + "\n")
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


save(manifest, record)
save(skill / ".d4-tools.json", {"manifest": str(manifest)})
PY

printf '\nD4 parser installation commands completed. No post-install validation was run.\n'
printf 'Python: %s\n' "$D4_PYTHON"
printf 'Installed skill extras: %s\n' "$SKILL_EXTRAS"
printf 'Saved tool paths: %s\n' "$D4_ROOT/tools.json"
printf 'Skill lookup file: %s\n' "$SKILL_DIR/.d4-tools.json"
printf 'Activate for this shell: source %q\n' "$D4_ROOT/env.sh"
printf 'Use this Python for B validation and replay: %q\n' "$D4_PYTHON"
printf 'Choose and validate the actual parsers required by B before producing D4 Gold.\n'

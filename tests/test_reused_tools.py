"""Behavior checks for reused image tools; installer tests never install dependencies."""
import json
import subprocess
import sys
from pathlib import Path

import visual_diff

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


def make_image(path, change=False):
    rows = [[((x * 11) % 256, (y * 9) % 256, 100) for x in range(32)] for y in range(24)]
    if change:
        for y in range(8, 16):
            for x in range(8, 16):
                rows[y][x] = (255, 0, 0)
    visual_diff.write_png(path, 32, 24, rows)


def test_reused_image_measurement_reports_real_dimensions(tmp_path):
    image = tmp_path / "window.png"
    make_image(image)
    result = subprocess.run([sys.executable, str(SCRIPTS / "visual_diff.py"), "measure", "info", str(image),
                             "--scale", "2", "--json"], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    info = json.loads(result.stdout)
    assert (info["width_px"], info["height_px"], info["width_pt"], info["height_pt"]) == (32, 24, 16, 12)


def test_reused_image_comparison_detects_change_and_writes_artifacts(tmp_path):
    baseline, current = tmp_path / "baseline.png", tmp_path / "current.png"
    make_image(baseline)
    make_image(current, change=True)
    output = tmp_path / "comparison"
    result = subprocess.run([sys.executable, str(SCRIPTS / "visual_diff.py"), "compare", str(baseline), str(current),
                             "--out-dir", str(output)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report["score"] < 100
    assert {p.name for p in output.iterdir()} == {"diff.png", "side-by-side.png", "overlay.png", "report.json"}


def test_original_d4_installer_help_and_syntax_only():
    script = str(SCRIPTS / "install_d4_tools.sh")
    subprocess.run(["bash", "-n", script], check=True, capture_output=True)
    result = subprocess.run(["bash", script, "--help"], check=True, capture_output=True, text=True)
    assert "AX_SKILL_STATE_DIR" in result.stdout

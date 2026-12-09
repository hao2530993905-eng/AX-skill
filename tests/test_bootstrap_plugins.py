"""Original Skill plugin tests; all installation side effects use temporary directories and mocks."""
import tempfile
import unittest
from pathlib import Path

import bootstrap


class PluginTests(unittest.TestCase):
    def test_only_computer_use_is_required(self):
        self.assertEqual(bootstrap.PLUGINS, {"computer_use": "computer-use"})

    def test_ready_plugin_is_reused(self):
        status = {"installed": True, "enabled": True, "plugin_ids": ["computer-use@openai-bundled"]}
        self.assertEqual(bootstrap.install_plugin("codex", "computer-use", status),
                         {"status": "ready", "plugin_id": "computer-use@openai-bundled"})

    def test_plugin_needing_user_action(self):
        cases = {
            "已安装未启用": ({"installed": True, "enabled": False, "plugin_ids": ["computer-use@a"]}, "未启用"),
            "没有来源": ({"installed": False, "enabled": False, "plugin_ids": []}, "marketplace"),
            "多个来源": ({"installed": False, "enabled": False,
                      "plugin_ids": ["computer-use@a", "computer-use@b"]}, "多个来源"),
        }
        for name, (status, fragment) in cases.items():
            with self.subTest(name):
                with self.assertRaisesRegex(RuntimeError, fragment):
                    bootstrap.install_plugin("codex", "computer-use", status)

    def test_install_succeeds_without_codex_cli(self):
        import unittest.mock as mock
        with tempfile.TemporaryDirectory() as temp:
            readiness = {
                "macos": True,
                "codex_cli": None,
                "swift": "/usr/bin/swift",
                "accessibility": True,
                "plugins": {},
            }
            with mock.patch.object(bootstrap, "state_dir", return_value=Path(temp)):
                report = bootstrap.install(readiness, with_ghidra=False)
            self.assertNotIn("python_packages", report)
            self.assertEqual(report["plugins"]["computer_use"]["status"], "skipped")
            self.assertIsNone(report["analysis_engines"])
            with mock.patch.object(bootstrap, "state_dir", return_value=Path(temp)), \
                 mock.patch.object(bootstrap, "ensure_analysis_engines", return_value={"java_home": "/jdk", "ghidra": "/ghidra"}):
                report = bootstrap.install(readiness, with_ghidra=True)
            self.assertNotIn("python_packages", report)
            self.assertEqual(report["plugins"]["computer_use"]["status"], "skipped")
            self.assertEqual(report["analysis_engines"], {"java_home": "/jdk", "ghidra": "/ghidra"})
            self.assertTrue((Path(temp) / "installation.json").is_file())

    def test_install_continues_when_codex_plugin_requires_user_action(self):
        import unittest.mock as mock
        with tempfile.TemporaryDirectory() as temp:
            readiness = {
                "macos": True,
                "codex_cli": "/usr/local/bin/codex",
                "swift": "/usr/bin/swift",
                "accessibility": True,
                "plugins": {"computer_use": {"installed": True, "enabled": False, "plugin_ids": ["computer-use@a"]}},
            }
            with mock.patch.object(bootstrap, "state_dir", return_value=Path(temp)), \
                 mock.patch.object(bootstrap, "ensure_analysis_engines", return_value={"java_home": "/jdk", "ghidra": "/ghidra"}):
                report = bootstrap.install(readiness, with_ghidra=True)
            self.assertEqual(report["plugins"]["computer_use"]["status"], "action_required")
            self.assertIn("未启用", report["plugins"]["computer_use"]["error"])
            self.assertTrue(any("未启用" in item for item in report["user_actions"]))
            self.assertEqual(report["analysis_engines"], {"java_home": "/jdk", "ghidra": "/ghidra"})
            self.assertTrue((Path(temp) / "installation.json").is_file())

    def test_install_continues_when_codex_plugin_list_fails(self):
        import unittest.mock as mock
        with tempfile.TemporaryDirectory() as temp:
            readiness = {
                "macos": True,
                "codex_cli": "/usr/local/bin/codex",
                "swift": "/usr/bin/swift",
                "accessibility": True,
                "plugins": "unchecked: 只读检查不联网，插件清单在 --install 时核对",
            }
            with mock.patch.object(bootstrap, "state_dir", return_value=Path(temp)), \
                 mock.patch.object(bootstrap, "plugin_status", side_effect=RuntimeError("codex 退出码 2: unknown subcommand plugin")), \
                 mock.patch.object(bootstrap, "ensure_analysis_engines", return_value={"java_home": "/jdk", "ghidra": "/ghidra"}):
                report = bootstrap.install(readiness, with_ghidra=True)
            self.assertEqual(report["plugins"]["computer_use"]["status"], "action_required")
            self.assertIn("unknown subcommand plugin", report["plugins"]["computer_use"]["error"])
            self.assertEqual(report["analysis_engines"], {"java_home": "/jdk", "ghidra": "/ghidra"})
            self.assertTrue((Path(temp) / "installation.json").is_file())

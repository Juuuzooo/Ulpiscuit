import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from moss.storage import Store
from moss.service import Conversation


class CliTests(unittest.TestCase):
    def command(self, *args):
        return subprocess.run([sys.executable, "-X", "utf8", "-B", "-m", "moss", *args],
                              capture_output=True, encoding="utf-8")

    def test_init_reopens_same_folder_and_inspect_exposes_sources(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "示例工作区"
            args = ["--workspace", str(folder)]
            self.assertNotEqual(self.command("inspect", *args).returncode, 0)
            self.assertFalse(folder.exists())
            self.assertEqual(self.command("init", *args).returncode, 0)
            record = Store(folder).add_record("personality", "虚构示例：先征求用户意见。", "owner_setting")
            self.assertEqual(self.command("init", *args).returncode, 0)
            inspected = self.command("inspect", *args, "--area", "personality")
            self.assertEqual(inspected.returncode, 0, inspected.stderr)
            self.assertEqual(json.loads(inspected.stdout)["records"], [record])
            report = self.command("inspect", *args)
            self.assertEqual(report.returncode, 0, report.stderr)
            self.assertEqual(json.loads(report.stdout)["maintenance_operations"], [])
            self.assertEqual(json.loads(report.stdout)["handoffs"], [])
            self.assertEqual(json.loads(report.stdout)["events"], [])
            missing = self.command("inspect", *args, "--event", "missing")
            self.assertNotEqual(missing.returncode, 0)
            self.assertFalse(missing.stdout)
            both = self.command("inspect", *args, "--event", "missing", "--area", "notes")
            self.assertEqual(both.returncode, 2)

    def test_two_local_personas_and_repeat_init_keeps_edits(self):
        with tempfile.TemporaryDirectory() as tmp:
            for folder_name, name in [("A", "苔青"), ("B", "小舟")]:
                folder = Path(tmp) / folder_name
                args = ["--workspace", str(folder)]
                created = self.command("init", *args, "--persona-name", name)
                self.assertEqual(created.returncode, 0, created.stderr)
                path = folder / "PERSONA.md"
                self.assertEqual(path.read_text(encoding="utf-8").splitlines()[0], "# " + name)
                edited = "# " + name + "\n\n虚构的私有人格设定。"
                path.write_text(edited, encoding="utf-8-sig")
                original = path.read_bytes()
                reopened = self.command("init", *args, "--persona-name", "其他名称")
                self.assertEqual(reopened.returncode, 0, reopened.stderr)
                self.assertEqual(path.read_bytes(), original)
                inspected = self.command("inspect", *args, "--area", "personality")
                self.assertEqual(inspected.returncode, 0, inspected.stderr)
                report = json.loads(inspected.stdout)
                self.assertEqual((folder_name, name), (report["workspace"], report["persona_name"]))
                self.assertEqual("虚构的私有人格设定。", report["persona"]["settings"])
                model = Mock()
                model.with_persona.return_value = SimpleNamespace(label="测试")
                service = Conversation(Store(folder), model)
                model.with_persona.assert_called_once_with(name)
                self.assertEqual(service.state()["persona_name"], name)
                self.assertNotIn("虚构的私有人格设定", str(service.state()))

    def test_legacy_settings_initialize_once_and_name_changes_on_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "旧工作区"
            store = Store(folder)
            record = store.add_record("personality", "早期明确填写的设定。", "owner_setting")
            args = ["--workspace", str(folder)]
            path = folder / "PERSONA.md"
            before = self.command("inspect", *args, "--area", "personality")
            self.assertEqual(before.returncode, 0, before.stderr)
            self.assertFalse(path.exists())
            legacy = json.loads(before.stdout)["persona"]
            self.assertEqual(legacy, {"name": folder.name, "settings": record["content"],
                                      "source": "personality_records"})
            initialized = self.command("init", *args)
            self.assertEqual(initialized.returncode, 0, initialized.stderr)
            self.assertEqual(path.read_text(encoding="utf-8"), "# 旧工作区\n\n" + record["content"])
            old_host = Conversation(store, SimpleNamespace(label="测试"))
            path.write_text("# 新名字\n\n新的明确设定。", encoding="utf-8")
            self.assertEqual(old_host.state()["persona_name"], folder.name)
            new_host = Conversation(Store(folder), SimpleNamespace(label="测试"))
            self.assertEqual(new_host.state()["persona_name"], "新名字")
            new = json.loads(self.command("inspect", *args, "--area", "personality").stdout)
            self.assertEqual(new["persona"]["settings"], "新的明确设定。")
            self.assertEqual(new["records"], [record])

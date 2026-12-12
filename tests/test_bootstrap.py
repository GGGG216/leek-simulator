"""Launcher checks without installing any packages."""

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import bootstrap


class BootstrapTests(unittest.TestCase):
    def launch(self, args):
        with (
            patch.object(bootstrap.os, "chdir"),
            patch.object(bootstrap.os, "execv") as execute,
            patch.object(bootstrap.subprocess, "call") as call,
        ):
            bootstrap.main(args)
        return (call if os.name == "nt" else execute).call_args.args[-1]

    @patch.object(bootstrap, "_prepare_zones", return_value=True)
    @patch.object(bootstrap, "_prepare_dsh")
    def test_rules_bypasses_dsh(self, dsh, zones):
        cmd = self.launch(["--rules", "--port", "8810"])
        self.assertEqual(["run.py", "--rules", "--port", "8810"], cmd[-4:])
        zones.assert_called_once()
        dsh.assert_not_called()

    @patch.object(bootstrap, "_prepare_zones")
    @patch.object(bootstrap, "_prepare_dsh")
    def test_help_and_offline_never_install(self, dsh, zones):
        self.assertEqual("--help", self.launch(["--help"])[-1])
        self.assertEqual(["--replay", "--offline"], self.launch(["--replay", "--offline"])[-2:])
        zones.assert_not_called()
        dsh.assert_not_called()

    @patch.object(bootstrap, "_prepare_zones", return_value=True)
    @patch.object(bootstrap, "_run", return_value="v24.8.1")
    @patch.object(bootstrap.shutil, "which", return_value="node")
    def test_unsupported_node_falls_back(self, which, run, zones):
        with patch("sys.stderr") as log:
            self.assertEqual(["run.py", "--rules"], self.launch([])[-2:])
        self.assertTrue(log.write.called)
        run.assert_called_once_with(["node", "--version"])

    @patch.object(bootstrap.shutil, "which", side_effect=lambda name: name)
    @patch.object(bootstrap, "_run", side_effect=["v24.9.0", bootstrap.DSH_VERSION])
    def test_existing_dsh_not_reinstalled(self, run, which):
        with patch.object(bootstrap, "DSH", Path("absent-dsh-bin.js")):
            self.assertIsNone(bootstrap._prepare_dsh())
        self.assertEqual(2, run.call_count)
        self.assertEqual(["dsh", "--version"], run.call_args.args[0])

    @patch.object(bootstrap.shutil, "which", side_effect=lambda name: name)
    @patch.object(bootstrap, "_run", side_effect=["v25.0.1", "0.1.0", "", bootstrap.DSH_VERSION])
    def test_incompatible_dsh_installs_project_local_version(self, run, which):
        with patch.object(bootstrap, "DSH", Path("absent-dsh-bin.js")), patch("sys.stdout"):
            self.assertIsNone(bootstrap._prepare_dsh())
        install = run.call_args_list[2].args[0]
        self.assertEqual(["npm", "install", "--prefix", ".runtime"], install[:4])
        self.assertIn(f"@deepseek-ai/dsh@{bootstrap.DSH_VERSION}", install)
        self.assertIn("--ignore-scripts", install)

    @unittest.skipIf(os.name == "nt", "POSIX shell only")
    def test_shell_paths_and_arguments(self):
        with tempfile.TemporaryDirectory(prefix="leek test ") as tmp:
            folder = Path(tmp)
            for name in ("start.command", "start.sh", "bootstrap.py"):
                shutil.copy(bootstrap.ROOT / name, folder)
            (folder / "run.py").write_text(
                "import os,sys,json\nprint(json.dumps([os.getcwd(),sys.argv]))\n", encoding="utf-8"
            )
            args = ["--help", "含 空格", "a&b"]
            for launcher in ("start.command", "start.sh"):
                out = subprocess.check_output(
                    ["/bin/sh", str(folder / launcher), *args], timeout=10, text=True
                )
                self.assertEqual([str(folder.resolve()), ["run.py", *args]], json.loads(out))


if __name__ == "__main__":
    unittest.main()

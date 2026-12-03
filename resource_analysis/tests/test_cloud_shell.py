import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def find_bash():
    if os.name == "nt":
        git = shutil.which("git")
        if git:
            candidate = Path(git).resolve().parents[1] / "bin" / "bash.exe"
            if candidate.is_file():
                return str(candidate)
        return None
    return shutil.which("bash")


@unittest.skipUnless(find_bash(), "Bash is required for launcher integration tests")
class CloudShellTests(unittest.TestCase):
    def test_distributed_shell_scripts_have_unix_line_endings(self):
        for name in ("run_cloud_shell.sh", "run_resource_analysis.sh"):
            with self.subTest(script=name):
                data = (ROOT / name).read_bytes()
                self.assertNotIn(b"\r", data, "CRLF breaks Linux Bash; distribute shell scripts with LF endings")
                self.assertFalse(data.startswith(b"\xef\xbb\xbf"), "Bash scripts must not have a UTF-8 BOM")

    def run_launcher(self, root, inventory_exit):
        shutil.copyfile(ROOT / "run_cloud_shell.sh", root / "run_cloud_shell.sh")
        (root / "resource_groups.resolved.csv").write_text("subscription_id,resource_group\n")
        bin_path = root / "bin"
        venv = root / ".venv" / "bin"
        bin_path.mkdir()
        venv.mkdir(parents=True)
        fixtures = {
            bin_path / "az": "#!/bin/bash\nexit 0\n",
            bin_path / "python3": "#!/bin/bash\nexit 0\n",
            venv / "python": (
                '#!/bin/bash\nif [ "$1" = "-c" ]; then exit 0; fi\n'
                'echo report >> calls.txt\nprintf "%s\\n" "$@" > arguments.txt\n'
            ),
            root / "run_resource_analysis.sh": (
                "#!/bin/bash\necho inventory >> calls.txt\n"
                'exit "$INVENTORY_EXIT"\n'
            ),
        }
        for path, content in fixtures.items():
            path.write_text(content, encoding="utf-8", newline="\n")
            path.chmod(0o755)
        environment = os.environ.copy()
        environment["PATH"] = str(bin_path) + os.pathsep + environment["PATH"]
        environment["INVENTORY_EXIT"] = str(inventory_exit)
        return subprocess.run(
            [find_bash(), str(root / "run_cloud_shell.sh"), "--days", "30"],
            cwd=root, env=environment, capture_output=True, text=True, timeout=30,
        )

    def test_inventory_failure_stops_before_assessment(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            result = self.run_launcher(root, 1)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual((root / "calls.txt").read_text().splitlines(), ["inventory"])
            self.assertFalse((root / "arguments.txt").exists())

    def test_successful_inventory_runs_all_collectors_into_new_report(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            result = self.run_launcher(root, 0)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual((root / "calls.txt").read_text().splitlines(), ["inventory", "report"])
            arguments = (root / "arguments.txt").read_text().splitlines()
            for flag in ("--collect-evidence", "--collect-dependencies", "--collect-usage"):
                self.assertIn(flag, arguments)
            self.assertEqual(arguments[arguments.index("--days") + 1], "30")
            self.assertTrue(arguments[arguments.index("--output") + 1].startswith("reports/resource_assessment_"))


if __name__ == "__main__":
    unittest.main()

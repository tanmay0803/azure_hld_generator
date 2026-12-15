import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from app.cli import azure_cli_token, main
from app.discovery.client import ArmError
from app.discovery.subscriptions import Subscription


ONE = Subscription("0e4fc522-01e3-48fb-83ef-785404238539", "One", "Enabled")
TWO = Subscription("c302010d-d497-4b79-9db4-31a348913403", "Two", "Enabled")


class CliTests(unittest.TestCase):
    def test_help_uses_client_facing_name(self):
        with contextlib.redirect_stdout(io.StringIO()) as output:
            with self.assertRaises(SystemExit) as result:
                main(["--help"])
        self.assertEqual(result.exception.code, 0)
        self.assertIn("usage: azlldgenerator", output.getvalue())
        self.assertIn("Azure as-is LLD report", output.getvalue())

    def test_list_does_not_run_generator(self):
        with patch("app.cli.list_subscriptions", return_value=[ONE, TWO]), \
             patch("app.cli.subprocess.run") as run, \
             contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(["--list"]), 0)
        self.assertIn(ONE.id, output.getvalue())
        self.assertIn(TWO.id, output.getvalue())
        run.assert_not_called()

    def test_azure_cli_token_is_returned_without_printing(self):
        response = Mock(stdout=json.dumps({"accessToken": "secret-token"}))
        with patch("app.cli.shutil.which", return_value="resolved-az"), \
             patch("app.cli.subprocess.run", return_value=response) as run:
            with contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(azure_cli_token(), "secret-token")
        self.assertEqual(output.getvalue(), "")
        self.assertEqual(run.call_args.args[0][0], "resolved-az")

    def test_token_failure_is_reported_without_cli_output(self):
        error = subprocess.CalledProcessError(1, ["az"], stderr="secret-token")
        with patch("app.cli.shutil.which", return_value="resolved-az"), \
             patch("app.cli.subprocess.run", side_effect=error):
            with self.assertRaises(ArmError) as caught:
                azure_cli_token()
        self.assertNotIn("secret-token", str(caught.exception))

    def test_missing_azure_cli_reports_path_error(self):
        with patch("app.cli.shutil.which", return_value=None), \
             patch("app.cli.subprocess.run") as run:
            with self.assertRaisesRegex(ArmError, "not found on PATH"):
                azure_cli_token()
        run.assert_not_called()

    def test_runs_script_for_all_or_selected_subscriptions(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "generate_evidences.sh").touch()
            template = root / "template.docx"
            template.touch()
            with patch("app.cli.ROOT", root), \
                 patch("app.cli.list_subscriptions", return_value=[ONE, TWO]), \
                 patch("app.cli.subprocess.run", return_value=Mock(returncode=0)) as run, \
                 contextlib.redirect_stdout(io.StringIO()):
                common = ["--management-group", "mg", "--template", str(template),
                          "--output", "output.docx"]
                self.assertEqual(main(common), 0)
                self.assertEqual(run.call_args.kwargs["env"]["HLD_PYTHON"], sys.executable)
                self.assertEqual(run.call_args.kwargs["env"]["HLD_TEMP_DIR"], str(root / "temp"))
                self.assertEqual(run.call_args.args[0][4], str(root / "temp" / "output.docx"))
                self.assertEqual(run.call_args.args[0][-3:], [
                    "--account-visible", f"{ONE.id},{TWO.id}", "0",
                ])
                self.assertEqual(main(common + ["--subscription", TWO.id]), 0)
                command = run.call_args.args[0]
                self.assertEqual(command[-3:], ["--account-visible", TWO.id, "0"])
                self.assertEqual(command[1], str(root / "generate_evidences.sh"))
                self.assertEqual(main(common + ["--enable-ai-enrichment"]), 0)
                self.assertEqual(run.call_args.args[0][-1], "1")

    def test_ai_enrichment_is_not_allowed_in_offline_or_list_mode(self):
        for args in (["--reuse-inventory"], ["--list"]):
            with self.subTest(args=args), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as result:
                    main(args + ["--enable-ai-enrichment"])
                self.assertEqual(result.exception.code, 2)

    def test_default_report_filename_uses_lld_name(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "generate_evidences.sh").touch()
            (root / "template_lld.docx").touch()
            with patch("app.cli.ROOT", root), \
                 patch("app.cli.list_subscriptions", return_value=[ONE]), \
                 patch("app.cli.subprocess.run", return_value=Mock(returncode=0)) as run, \
                 contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(["--management-group", "mg"]), 0)
            output_path = Path(run.call_args.args[0][4])
            self.assertEqual(output_path.parent, root / "temp")
            self.assertRegex(output_path.name, r"^Azure_LLD_\d{8}_\d{6}\.docx$")

    def test_unavailable_subscription_does_not_run_script(self):
        with patch("app.cli.list_subscriptions", return_value=[ONE]), \
             patch("app.cli.subprocess.run") as run, \
             contextlib.redirect_stderr(io.StringIO()) as error:
            result = main([
                "--management-group", "mg", "--subscription", TWO.id,
            ])
        self.assertEqual(result, 1)
        self.assertIn("not available", error.getvalue())
        run.assert_not_called()

    def test_generator_failure_propagates_exit_status(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "generate_evidences.sh").touch()
            template = root / "template.docx"
            template.touch()
            with patch("app.cli.ROOT", root), \
                 patch("app.cli.list_subscriptions", return_value=[ONE]), \
                 patch("app.cli.subprocess.run", return_value=Mock(returncode=17)), \
                 contextlib.redirect_stdout(io.StringIO()), \
                 contextlib.redirect_stderr(io.StringIO()) as error:
                result = main([
                    "--management-group", "mg", "--template", str(template),
                    "--output", "output.docx",
                ])
            self.assertEqual(result, 17)
            self.assertIn("exit code 17", error.getvalue())

    def test_rejects_output_outside_temp_and_existing_report(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "temp").mkdir()
            (root / "temp" / "existing.docx").touch()
            template = root / "template.docx"
            template.touch()
            with patch("app.cli.ROOT", root), \
                 patch("app.cli.list_subscriptions", return_value=[ONE]), \
                 patch("app.cli.subprocess.run") as run:
                for output, message in (
                    (str(root / "outside.docx"), "inside the generator temp directory"),
                    ("existing.docx", "already exists"),
                ):
                    with contextlib.redirect_stderr(io.StringIO()) as error:
                        self.assertEqual(main([
                            "--management-group", "mg", "--template", str(template),
                            "--output", output,
                        ]), 1)
                    self.assertIn(message, error.getvalue())
                run.assert_not_called()

    def test_reuse_uses_imported_customer_scope_without_azure(self):
        for filename, arguments in (
            ("inventory.json", ["--reuse-inventory"]),
            ("resources.json", []),
        ):
            with self.subTest(filename=filename), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                (root / "temp").mkdir()
                (root / "generate_evidences.sh").touch()
                (root / "template_lld.docx").touch()
                (root / "temp" / filename).write_text(json.dumps({
                    "management_group_id": "customer-mg",
                    "subscriptions": [
                        {"subscription_id": ONE.id, "display_name": "Customer one"},
                        {"subscription_id": TWO.id, "display_name": "Customer two"},
                    ],
                }), encoding="utf-8")
                with patch("app.cli.ROOT", root), \
                     patch.dict(os.environ, {"REUSE_INVENTORY": "1" if not arguments else "0"}), \
                     patch("app.cli.list_subscriptions", side_effect=AssertionError("Must not call Azure")), \
                     patch("app.cli.azure_cli_token", side_effect=AssertionError("Must not authenticate")), \
                     patch("app.cli.subprocess.run", return_value=Mock(returncode=0)) as run, \
                     contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(main(arguments + ["--management-group", "old-mg"]), 0)
                    command = run.call_args.args[0]
                    self.assertEqual(command[2], "customer-mg")
                    self.assertEqual(command[-3:], ["--inventory-only", f"{ONE.id},{TWO.id}", "0"])
                    self.assertEqual(main(arguments + ["--subscription", TWO.id]), 0)
                    self.assertEqual(run.call_args.args[0][-2:], [TWO.id, "0"])

    def test_reuse_missing_inventory_fails_without_login(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch("app.cli.ROOT", Path(directory)), \
                 patch("app.cli.list_subscriptions") as subscriptions, \
                 patch("app.cli.subprocess.run") as run, \
                 contextlib.redirect_stderr(io.StringIO()) as error:
                self.assertEqual(main(["--reuse-inventory"]), 1)
                self.assertIn("Reuse requires", error.getvalue())
                subscriptions.assert_not_called()
                run.assert_not_called()


if __name__ == "__main__":
    unittest.main()

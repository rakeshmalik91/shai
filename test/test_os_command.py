import tempfile
import os
import shutil
import subprocess
import sys
import unittest
from unittest.mock import patch
from pathlib import Path

from modules.tools.os_command import execute_os_command, parse_os_command_line

_REAL_WHICH = shutil.which


def _test_which(name):
    found = _REAL_WHICH(name)
    if found:
        return found
    if name in ("grep", "rm", "true"):
        return "/usr/bin/{}".format(name)
    return None


class OSCommandTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.platform_key = "windows" if os.name == "nt" else "unix"
        self.which_patch = patch("modules.tools.os_command.shutil.which", side_effect=_test_which)
        self.which_patch.start()
        self.addCleanup(self.which_patch.stop)
        self.settings = {
            "enabled": True, "default_timeout_seconds": 30,
            "max_timeout_seconds": 60, "requires_approval": False,
            "allowed_commands": ["python", "pytest", "grep", "sed", "awk", "git"],
            "unrestricted_commands": {"common": [], "unix": [], "windows": []},
            "blocked_commands": {"common": ["sudo", "su", "rm", "rmdir"], "unix": [], "windows": []},
            "blocked_command_rules": {
                "common": {"git": ["reset", "push", "clean", "checkout --", "restore"]},
                "unix": {},
                "windows": {},
            },
            "blocked_command_exceptions": {
                "common": {"sudo": ["--help", "--version"], "su": ["--help", "--version"]},
                "unix": {},
                "windows": {},
            },
        }
        self.calls = []

    def tearDown(self):
        self.temp.cleanup()

    def runner(self, command, cwd, timeout, output_settings, env=None):
        git_config_contents = None
        if env and env.get("GIT_CONFIG_GLOBAL") != __import__("os").devnull:
            try:
                git_config_contents = Path(env["GIT_CONFIG_GLOBAL"]).read_text(encoding="utf-8")
            except OSError:
                pass
        self.calls.append((command, cwd, timeout, output_settings, env, git_config_contents))
        return {"timed_out": False, "returncode": 0, "stdout": "ok\n", "stderr": "",
                "duration_seconds": 0.01, "output_truncated": False,
                "stdout_total_bytes": 3, "stderr_total_bytes": 0}

    def execute(self, executable, args, **kwargs):
        return execute_os_command(executable, args, root=self.root, settings=self.settings,
                                  confirm=lambda preview: True, runner=self.runner, **kwargs)

    def test_configured_command_runs_with_argument_vector(self):
        result = self.execute("grep", ["-n", "bird", "notes.txt"])
        self.assertEqual(result["status"], "completed")
        self.assertEqual(self.calls[0][0][-4:], [self.calls[0][0][0], "-n", "bird", "notes.txt"])
        self.assertEqual(self.calls[0][1], self.root)

    def test_configured_commands_are_not_restricted_by_hardcoded_argument_rules(self):
        # This is a policy test, not an interpreter-installation test. iSH and
        # some Linux environments expose python3 but do not provide a `python`
        # alias, so resolve the configured command deterministically.
        with patch("modules.tools.os_command.shutil.which", return_value=sys.executable):
            result = self.execute("python", ["-c", "print('hello')"])
        self.assertEqual(
            result.get("status"), "completed",
            "Configured command unexpectedly rejected: {}".format(result.get("error")),
        )

    def test_unrestricted_command_skips_routine_approval(self):
        self.settings["unrestricted_commands"] = {"common": ["grep"], "unix": [], "windows": []}
        self.settings["requires_approval"] = True
        def reject(_preview):
            raise AssertionError("Unrestricted command must not prompt for routine approval")
        result = execute_os_command(
            "grep", ["bird", "notes.txt"], root=self.root, settings=self.settings,
            confirm=reject, runner=self.runner
        )
        self.assertEqual(result["status"], "completed")

    def test_model_command_requires_approval_when_not_unrestricted(self):
        self.settings["requires_approval"] = True
        self.settings["unrestricted_commands"] = {"common": [], "unix": [], "windows": []}
        result = execute_os_command(
            "grep", ["bird", "notes.txt"], root=self.root, settings=self.settings,
            confirm=lambda _preview: False, runner=self.runner,
        )
        self.assertEqual(result["status"], "rejected")
        self.assertEqual(len(self.calls), 0)

    def test_configured_readonly_git_subcommands_skip_approval(self):
        self.settings["requires_approval"] = True
        self.settings["unrestricted_subcommands"] = {
            "common": {"git": ["status", "diff", "log", "branch --list"]}, "unix": {},
            "windows": {},
        }
        for arguments in (["status"], ["diff", "--stat"], ["log", "--oneline", "-5"],
                          ["branch", "--list"]):
            with self.subTest(arguments=arguments):
                result = execute_os_command(
                    "git", arguments, root=self.root, settings=self.settings,
                    confirm=lambda _preview: self.fail("Read-only Git command prompted"),
                    runner=self.runner,
                )
                self.assertEqual(result["status"], "completed")

    def test_unlisted_git_subcommand_still_requires_approval(self):
        self.settings["requires_approval"] = True
        self.settings["unrestricted_subcommands"] = {
            "common": {"git": ["status", "diff", "log"]}, "unix": {},
            "windows": {},
        }
        result = execute_os_command(
            "git", ["branch", "-d", "old-branch"], root=self.root,
            settings=self.settings, confirm=lambda _preview: False,
            runner=self.runner,
        )
        self.assertEqual(result["status"], "rejected")
        self.assertEqual(len(self.calls), 0)

    def test_readonly_git_rule_does_not_bypass_blocked_rule(self):
        self.settings["requires_approval"] = True
        self.settings["unrestricted_subcommands"] = {
            "common": {"git": ["status", "diff", "log"]}, "unix": {},
            "windows": {},
        }
        result = self.execute("git", ["push", "origin", "main"])
        self.assertEqual(result["status"], "blocked_confirmation_required")
        self.assertEqual(len(self.calls), 0)

    def test_git_read_rule_with_output_or_external_diff_option_requires_approval(self):
        self.settings["requires_approval"] = True
        self.settings["unrestricted_subcommands"] = {
            "common": {"git": ["diff", "log", "show"]}, "unix": {},
            "windows": {},
        }
        for arguments in (["diff", "--output=patch.txt"], ["diff", "--ext-diff"],
                          ["log", "--output", "history.txt"]):
            with self.subTest(arguments=arguments):
                result = execute_os_command(
                    "git", arguments, root=self.root, settings=self.settings,
                    confirm=lambda _preview: False, runner=self.runner,
                )
                self.assertEqual(result["status"], "rejected")

    def test_unrestricted_command_does_not_bypass_blocked_rule(self):
        self.settings["unrestricted_commands"] = {"common": ["git"], "unix": [], "windows": []}
        result = self.execute("git", ["push", "origin", "main"])
        self.assertEqual(result["status"], "blocked_confirmation_required")

    def test_blocked_rules_are_configured_as_strings(self):
        self.assertEqual(
            self.settings["blocked_command_rules"]["common"]["git"],
            ["reset", "push", "clean", "checkout --", "restore"]
        )

    def test_nested_platform_policy_and_unrestricted_readonly_command(self):
        platform_settings = {
            "enabled": True,
            "requires_approval": True,
            "default_timeout_seconds": 30,
            "max_timeout_seconds": 120,
            "platforms": {
                "common": {
                    "allowed_commands": ["git"],
                    "unrestricted_commands": [],
                    "unrestricted_subcommands": {},
                    "blocked_commands": [],
                    "blocked_command_exceptions": {},
                    "blocked_command_rules": {},
                    "blocked_command_rule_exceptions": {},
                },
                "unix": {
                    "allowed_commands": ["grep"],
                    "unrestricted_commands": ["grep"],
                    "blocked_commands": ["rm"],
                    "blocked_command_exceptions": {},
                    "blocked_command_rules": {"git": ["push"]},
                    "blocked_command_rule_exceptions": {},
                },
                "windows": {
                    "allowed_commands": ["grep"],
                    "unrestricted_commands": ["grep"],
                    "unrestricted_subcommands": {},
                    "blocked_commands": ["rm"],
                    "blocked_command_exceptions": {},
                    "blocked_command_rules": {"git": ["push"]},
                    "blocked_command_rule_exceptions": {},
                },
            },
        }
        result = execute_os_command(
            "grep", ["bird", "notes.txt"], root=self.root, settings=platform_settings,
            confirm=lambda _preview: self.fail("unrestricted read-only command prompted"),
            runner=self.runner,
        )
        self.assertEqual(result["status"], "completed")

    def test_manual_cli_bypasses_allowlist_and_blocklist(self):
        result = self.execute("rm", ["-rf", "temporary-folder"], manual=True)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(len(self.calls), 1)

    def test_manual_cli_works_when_os_command_policy_is_disabled(self):
        self.settings["enabled"] = False
        result = self.execute("true", [], manual=True)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(len(self.calls), 1)

    def test_unconfigured_command_requests_whitelisting(self):
        result = self.execute("ipconfig", ["/all"])
        self.assertEqual(result["status"], "whitelist_required")
        self.assertEqual(len(self.calls), 0)

    def test_explicitly_blocked_command_cannot_be_whitelisted(self):
        result = self.execute("sudo", ["anything"])
        self.assertEqual(result["status"], "blocked_confirmation_required")
        self.assertEqual(len(self.calls), 0)

    def test_blocked_command_allows_only_exact_informational_exception(self):
        with patch("modules.tools.os_command.shutil.which", return_value="/usr/bin/sudo"):
            result = self.execute("sudo", ["--version"])
        self.assertEqual(result["status"], "completed")
        self.assertEqual(self.calls[0][0][1:], ["--version"])

    def test_blocked_command_exception_does_not_allow_extra_arguments(self):
        result = self.execute("sudo", ["--version", "whoami"])
        self.assertEqual(result["status"], "blocked_confirmation_required")
        self.assertEqual(len(self.calls), 0)

    def test_blocked_command_without_exception_requires_interactive_permission(self):
        result = self.execute("su", ["-"])
        self.assertEqual(result["status"], "blocked_confirmation_required")
        self.assertEqual(len(self.calls), 0)

    def test_git_receives_project_scoped_safe_directory_config(self):
        result = self.execute("git", ["status"])
        self.assertEqual(result["status"], "completed")
        command = self.calls[0][0]
        self.assertEqual(command[1:], ["status"])
        git_config = self.calls[0][4]["GIT_CONFIG_GLOBAL"]
        self.assertTrue(Path(git_config).name.startswith("shai-git-safe-"))
        self.assertFalse(Path(git_config).exists())
        self.assertIn('[safe]', self.calls[0][5])
        expected_dir = str(self.root).replace("\\", "\\\\").replace('"', '\\"')
        self.assertIn('directory = "{}"'.format(expected_dir), self.calls[0][5])

    def test_git_status_accepts_project_scoped_protected_safe_directory(self):
        repository = self.root
        initialized = subprocess.run(
            ["git", "init", str(repository)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
        )
        if initialized.returncode != 0:
            self.skipTest("Git is unavailable: {}".format(initialized.stderr))

        def real_git_runner(command, cwd, timeout, output_settings, env=None):
            child_env = os.environ.copy()
            child_env.update(env or {})
            # Ask Git to simulate a repository owned by another user. This
            # verifies safe.directory comes from a protected config scope.
            child_env["GIT_TEST_ASSUME_DIFFERENT_OWNER"] = "1"
            completed = subprocess.run(
                command, cwd=str(cwd), env=child_env, text=True,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout
            )
            return {
                "timed_out": False, "returncode": completed.returncode,
                "stdout": completed.stdout, "stderr": completed.stderr,
                "duration_seconds": 0.01, "output_truncated": False,
                "stdout_total_bytes": len(completed.stdout.encode()),
                "stderr_total_bytes": len(completed.stderr.encode()),
            }

        result = execute_os_command(
            "git", ["status"], root=self.root,
            settings=self.settings, confirm=lambda _preview: True,
            runner=real_git_runner,
        )
        self.assertEqual(result["status"], "completed", result.get("stderr"))
        self.assertNotIn("dubious ownership", result.get("stderr", "").lower())

    def test_non_git_commands_do_not_receive_git_configuration(self):
        result = self.execute("grep", ["bird", "notes.txt"])
        self.assertEqual(result["status"], "completed")
        self.assertNotIn("-c", self.calls[0][0])

    def test_destructive_git_subcommands_are_blocked_but_read_only_commands_work(self):
        for args in (["reset", "--hard"], ["push", "origin", "main"], ["clean", "-fd"],
                     ["-C", "repo", "push", "origin", "main"]):
            result = self.execute("git", args)
            self.assertEqual(result["status"], "blocked_confirmation_required")
        self.assertEqual(len(self.calls), 0)
        self.assertEqual(self.execute("git", ["status"])["status"], "completed")

    def test_allow_blocked_invocation_once_does_not_change_config(self):
        with patch("modules.tools.os_command.shutil.which", return_value="/usr/bin/rm"):
            result = execute_os_command(
                "rm", ["temporary.txt"], root=self.root, settings=self.settings,
                confirm=lambda preview: True, runner=self.runner, allow_blocked_once=True)
        self.assertEqual(result["status"], "completed")
        self.assertIn("rm", self.settings["blocked_commands"]["common"])

    def test_shell_syntax_is_passed_as_literal_arguments_not_interpreted(self):
        self.execute("grep", ["x", "file", "|", "cat"])
        self.assertEqual(self.calls[0][0][-4:], ["x", "file", "|", "cat"])

    def test_approval_preview_contains_complete_command(self):
        self.settings["requires_approval"] = True
        previews = []
        result = execute_os_command("grep", ["-n", "bird"], root=self.root,
                                    settings=self.settings,
                                    confirm=lambda preview: previews.append(preview) or False,
                                    runner=self.runner)
        self.assertEqual(result["status"], "rejected")
        # shlex.quote() wraps paths containing spaces (e.g. Windows Git's
        # grep.EXE), so match the stable arguments line and the executable
        # basename instead of a fixed "grep -n bird" substring.
        self.assertIn("Arguments: -n bird", previews[0])
        self.assertIn(os.path.basename(_test_which("grep")), previews[0])
        self.assertEqual(len(self.calls), 0)

    def test_timeout_is_bounded(self):
        self.execute("git", ["status"], timeout_seconds=999)
        self.assertEqual(self.calls[0][2], 60)

    def test_invalid_cwd_is_rejected(self):
        result = self.execute("grep", [], cwd="../")
        self.assertIn("inside the project", result["error"])

    def test_parse_command_line(self):
        self.assertEqual(parse_os_command_line("grep -n 'some text' file"),
                         ("grep", ["-n", "some text", "file"]))


if __name__ == "__main__":
    unittest.main()

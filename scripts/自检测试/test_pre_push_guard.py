"""验证 hook 协议和真实 git push；所有远端都是临时的本地裸仓库。"""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
HOOK = ROOT / ".githooks/pre-push"
GIT_BASH = Path("C:/Program Files/Git/bin/bash.exe")
BASH = str(GIT_BASH) if GIT_BASH.is_file() else shutil.which("bash")
ZERO = "0" * 40


@unittest.skipUnless(BASH, "需要 Git Bash")
class PrePushGuardTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="gov-pre-push-")
        self.addCleanup(self.temp.cleanup)
        self.repo = Path(self.temp.name)
        self.env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "GOV fixture")
        self.git("config", "user.email", "gov@example.invalid")
        self.git("config", "core.hooksPath", str(self.repo / "no-hooks"))

    def run_git(self, *args, check=True):
        return subprocess.run(["git", *args], cwd=self.repo, env=self.env,
                              capture_output=True, text=True, encoding="utf-8", check=check)

    def git(self, *args):
        return self.run_git(*args).stdout.strip()

    def new_remote(self, name):
        # Use .git so fixture files never appear in the worktree being pushed.
        path = self.repo / ".git" / f"{name} fixture.git"
        self.git("init", "--bare", "-q", str(path))
        self.git("remote", "add", name, str(path))
        return path

    def install_hook(self):
        path = Path(self.git("rev-parse", "--path-format=absolute", "--git-path", "hooks/pre-push"))
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(HOOK, path)
        path.chmod(0o755)

    def assert_push_blocked(self, destination, ref):
        result = self.run_git("push", destination, f"HEAD:{ref}", check=False)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("Blocked: non-delete changes under QuantProject/", result.stderr)
        self.assertEqual(self.git("ls-remote", destination, ref), "")

    def commit(self, filename, content="fixture"):
        path = self.repo / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        self.git("add", "--", filename)
        self.git("commit", "-qm", "fixture")
        return self.git("rev-parse", "HEAD")

    def check_hook(self, new, old=ZERO, *, diff_failure=False):
        command = [BASH, HOOK.as_posix()]
        if diff_failure:
            command = [BASH, "-c", 'git() { if [ "$1" = diff-tree ]; then return 128; fi; command git "$@"; }; export -f git; exec bash "$1"',
                       "fixture", HOOK.as_posix()]
        return subprocess.run(command, cwd=self.repo, env=self.env,
                              # Git hook 协议使用 LF；Windows text=True 会把它改成 CRLF。
                              input=f"refs/heads/main {new} refs/heads/main {old}\n".encode(),
                              capture_output=True)

    def test_new_branch_checks_earlier_commits(self):
        self.commit("safe.txt")
        self.commit("QuantProject/private.txt")
        tip = self.commit("later.txt")
        self.assertNotEqual(self.check_hook(tip).returncode, 0)

    def test_add_then_delete_still_blocks_history(self):
        base = self.commit("safe.txt")
        self.commit("QuantProject/private.txt")
        self.git("rm", "QuantProject/private.txt")
        self.git("commit", "-qm", "remove")
        self.assertNotEqual(self.check_hook(self.git("rev-parse", "HEAD"), base).returncode, 0)

    def test_private_root_commit_blocks(self):
        self.assertNotEqual(self.check_hook(self.commit("QuantProject/private.txt")).returncode, 0)

    def test_unrelated_new_branch_allows(self):
        self.assertEqual(self.check_hook(self.commit("safe.txt")).returncode, 0)

    def test_deletion_only_update_allows(self):
        base = self.commit("QuantProject/private.txt")
        self.git("rm", "QuantProject/private.txt")
        self.git("commit", "-qm", "remove")
        self.assertEqual(self.check_hook(self.git("rev-parse", "HEAD"), base).returncode, 0)

    def test_deleted_remote_ref_allows(self):
        base = self.commit("safe.txt")
        self.assertEqual(self.check_hook(ZERO, base).returncode, 0)

    def test_invalid_commit_fails_closed(self):
        self.commit("safe.txt")
        self.assertNotEqual(self.check_hook("f" * 40).returncode, 0)

    def test_diff_failure_fails_closed(self):
        tip = self.commit("safe.txt")
        self.assertNotEqual(self.check_hook(tip, diff_failure=True).returncode, 0)

    def test_merge_resolution_private_change_blocks(self):
        base = self.commit("safe.txt")
        self.git("checkout", "-qb", "side")
        self.commit("side.txt")
        self.git("checkout", "-q", "main")
        self.commit("main.txt")
        self.git("merge", "--no-commit", "--no-ff", "side")
        tip = self.commit("QuantProject/合并内容 with space.txt")
        self.assertNotEqual(self.check_hook(tip, base).returncode, 0)

    def test_normal_first_push_and_update_use_installed_hook(self):
        self.new_remote("origin")
        self.install_hook()
        self.commit("safe.txt")
        self.git("push", "origin", "HEAD:refs/heads/main")
        tip = self.commit("another.txt")
        self.git("push", "origin", "HEAD:refs/heads/main")
        self.assertEqual(self.git("ls-remote", "origin", "refs/heads/main").split()[0], tip)
        self.commit("QuantProject/changed.txt")
        result = self.run_git("push", "origin", "HEAD:refs/heads/main", check=False)
        self.assertIn("Blocked: non-delete changes under QuantProject/", result.stderr)
        self.assertEqual(self.git("ls-remote", "origin", "refs/heads/main").split()[0], tip)

    def test_new_branch_ignores_history_already_at_push_destination(self):
        self.new_remote("origin")
        destination = self.new_remote("publishing")
        self.git("remote", "set-url", "--push", "origin", str(destination))
        self.commit("QuantProject/old.txt")
        self.git("push", "publishing", "HEAD:refs/heads/main")
        self.install_hook()
        tip = self.commit("safe.txt")
        self.git("push", "origin", "HEAD:refs/heads/feature")
        self.assertEqual(self.git("ls-remote", "publishing", "refs/heads/feature").split()[0], tip)
        self.assertEqual(self.git("ls-remote", "origin"), "")

    def test_new_branch_blocks_add_then_delete_after_public_baseline(self):
        self.new_remote("origin")
        self.commit("safe.txt")
        self.git("push", "origin", "HEAD:refs/heads/main")
        self.install_hook()
        self.commit("QuantProject/private.txt")
        self.git("rm", "QuantProject/private.txt")
        self.git("commit", "-qm", "remove fixture")
        self.assert_push_blocked("origin", "refs/heads/feature")

    def test_empty_destination_does_not_reuse_other_remote_history(self):
        self.new_remote("origin")
        self.new_remote("blank")
        self.commit("QuantProject/private.txt")
        self.git("push", "origin", "HEAD:refs/heads/main")
        self.install_hook()
        self.assert_push_blocked("blank", "refs/heads/main")

    def test_baseline_query_cannot_follow_a_second_url_rewrite(self):
        populated = self.new_remote("populated").as_posix()
        blank = self.new_remote("blank").as_posix()
        self.commit("QuantProject/private.txt")
        self.git("push", "populated", "HEAD:refs/heads/main")
        self.git("remote", "add", "outbound", "gov-test-relay")
        self.git("config", f"url.{blank}.pushInsteadOf", "gov-test-relay")
        self.git("config", f"url.{populated}.insteadOf", blank)
        self.assertEqual(self.git("remote", "get-url", "--push", "outbound"), blank)
        self.assertEqual(self.git("ls-remote", "--get-url", blank), populated)
        self.install_hook()
        result = self.run_git("push", "outbound", "HEAD:refs/heads/feature", check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Could not confirm that the remote query uses the push destination", result.stderr)
        self.assertIn("Blocked: non-delete changes under QuantProject/", result.stderr)
        self.assertEqual(self.git(f"--git-dir={blank}", "for-each-ref"), "")

    def test_unavailable_destination_cannot_establish_baseline(self):
        tip = self.commit("QuantProject/private.txt")
        result = subprocess.run(
            [BASH, HOOK.as_posix(), "origin", str(self.repo / "no-such-remote.git")],
            cwd=self.repo, env=self.env,
            input=f"refs/heads/main {tip} refs/heads/main {ZERO}\n".encode(), capture_output=True,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b"Could not confirm remote history", result.stderr)
        self.assertIn(b"Blocked: non-delete changes under QuantProject/", result.stderr)


if __name__ == "__main__":
    unittest.main()

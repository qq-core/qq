"""Shared strict command checks for package audit fixtures."""

import json
import subprocess

from test_pkg_unsafe_policy import Project


class AuditProject(Project):
    def run(self, *args, tool=None, fail=()):
        cmd = [tool or self.qq, *args, "--json"]
        done = subprocess.run(cmd, cwd=self.app, text=True, capture_output=True, env=self.config, timeout=30)
        if done.returncode != int(bool(fail)) or done.stderr:
            raise AssertionError((cmd, done))
        row = json.loads(done.stdout)
        if any(word not in done.stdout for word in fail):
            raise AssertionError((cmd, fail, row))
        if fail and args[0] == "check" and "[allow-unsafe]" in fail and row["errors"][0]["code"] != "E105":
            raise AssertionError(row)
        return row

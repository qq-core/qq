"""Check that hash reference builds record and use the selected Go executable."""

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import hash_build as builds


class GoDriverTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.driver = self.root / "selected/bin/go"
        self.driver.parent.mkdir(parents=True)
        self.driver.write_bytes(b"selected Go executable")
        self.launcher = self.root / "launcher/go"
        self.launcher.parent.mkdir()
        self.launcher.write_bytes(b"Go launcher")
        self.version = "go version go1.27.5 linux/amd64"
        self.selection = json.dumps(dict(GOROOT=str(self.driver.parent.parent), GOVERSION="go1.27.5"))

    def test_host_identifies_the_selected_driver_and_detects_same_version_changes(self):
        controls = dict(PATH=str(self.launcher.parent), GOTOOLCHAIN="go1.27.5", GOFLAGS="-gcflags=all=-N",
                        GOENV="local-settings", GOWORK="local-workspace")

        def run(cmd, **_):
            return self.selection if cmd[1] == "env" else self.version

        with patch.dict(os.environ, controls), patch.object(builds, "execute", side_effect=run) as execute:
            original = builds.host_info(("go",))
            self.driver.write_bytes(b"selected Go executable\n")
            changed = builds.host_info(("go",))
        self.assertEqual(original["versions"]["go"], changed["versions"]["go"])
        self.assertNotEqual(original["tools"]["go"], changed["tools"]["go"])
        self.assertEqual(changed["tools"]["go"], dict(name="go", sha256=builds.digest(self.driver)))
        selection, direct, *_ = (call for call in execute.call_args_list if call.args[0][0] not in ("clang", "strip"))
        self.assertEqual(selection.args[0], ["go", "env", "-json", "GOROOT", "GOVERSION"])
        self.assertEqual(selection.kwargs["env"]["GOTOOLCHAIN"], "go1.27.5")
        self.assertEqual(direct.args[0], [self.driver, "version"])
        for launch in (selection, direct):
            child = launch.kwargs["env"]
            self.assertEqual({key: child[key] for key in ("GOENV", "GOFLAGS", "GOWORK")},
                             dict(GOENV="off", GOFLAGS="", GOWORK="off"))
        self.assertEqual(direct.kwargs["env"]["GOTOOLCHAIN"], "local")
        self.assertEqual(direct.kwargs["env"]["GOROOT"], str(self.driver.parent.parent))

    def test_rejects_version_mismatch_after_selection(self):
        outputs = [self.selection, "go version go1.27.4 linux/amd64"]
        with patch.object(builds, "execute", side_effect=outputs):
            with self.assertRaisesRegex(ValueError, "Go toolchain version changed"):
                builds.go_toolchain()

    def test_build_uses_and_rechecks_the_pinned_driver(self):
        pinned = builds.GoDriver(self.driver, self.version, builds.digest(self.driver))

        def execute(cmd, *, cwd, env, timeout):
            self.assertEqual(cmd[:5], [self.driver, "build", "-p", "2", "-trimpath"])
            self.assertEqual(env["GOTOOLCHAIN"], "local")
            self.assertEqual(env["GOROOT"], str(self.driver.parent.parent))
            self.driver.write_bytes(b"another Go executable")

        with patch.object(builds, "execute", side_effect=execute) as run:
            with self.assertRaisesRegex(ValueError, "Go toolchain changed"):
                builds.build_all(self.root / "work", None, ("go",), go=pinned)
        run.assert_called_once()

    def test_a_reused_go_arm_does_not_probe_local_go(self):
        with (patch.object(builds, "go_toolchain", side_effect=AssertionError("selected Go for a reused binary")),
              patch.object(builds, "execute", return_value="tool version")):
            host = builds.host_info(("qq", "go"), built=("qq",))
        self.assertNotIn("go", host["versions"])
        self.assertNotIn("go", host["tools"])


if __name__ == "__main__":
    unittest.main()

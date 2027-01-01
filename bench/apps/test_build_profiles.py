"""Check reference build commands without installed toolchains or a network."""
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
with patch.object(sys, "path", [str(HERE.parent), str(HERE / "hash"), str(HERE / "http"), *sys.path]):
    from apps import flagship
    from apps.hash import hash_build
    from apps.http import build


class LinkedReleaseDirectoryTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.physical = root / "physical"
        self.link = root / "linked"
        self.physical.mkdir()
        self.link.symlink_to(self.physical, target_is_directory=True)

    def test_shared_release_build_paths(self):
        work = self.physical / "build"
        work.mkdir()
        source = flagship.HERE / "rg/search.qq"
        qq = Path("qq")
        fields = ("root_unsafe_blocks", "root_uses_mem", "root_extern", "ownership_errors",
                  "possible_leaks", "disproved", "extern", "reachable_trust_count", "reachable_extern_count")
        safety = dict.fromkeys(fields, 0)
        safety["ok"] = True
        proof = {key: safety[key] for key in fields[-2:]}

        def run(argv, **kwargs):
            if argv[:2] == [qq, "build"]:
                argv[-1].write_bytes(b"release")
            return SimpleNamespace(stdout="qq test")

        with (patch.dict(os.environ), patch.object(flagship, "run", side_effect=run) as launch,
              patch.object(flagship, "check_qq", return_value=safety),
              patch.object(flagship, "receipt", return_value=proof)):
            programs, _, _ = flagship.build_qq(self.link / "build", qq, source)
            self.assertEqual(os.environ["TMPDIR"], str(work))
        self.assertEqual(programs["qq"]["argv"][-1], str(work / "bin/qq"))
        build_calls = [call.args[0] for call in launch.call_args_list if call.args[0][:2] == [qq, "build"]]
        self.assertEqual(build_calls[1][-4:], ["--receipt", work / "receipt.json", "-o", work / "release"])

class GoReleaseTest(unittest.TestCase):
    def test_hash_go_build_records_the_pinned_environment(self):
        overrides = {"GOFLAGS": "-gcflags=all=-N", "GOENV": "local-config", "GOWORK": "local-workspace",
                     "GOTOOLCHAIN": "go1.27.5", "GOARCH": "386", "GOAMD64": "v3", "GOEXPERIMENT": "none"}
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, overrides):
            work = Path(tmp)
            root = work / "goroot"
            path = root / "bin/go"
            path.parent.mkdir(parents=True)
            path.write_bytes(b"selected Go toolchain")
            driver = hash_build.GoDriver(path, "go version go1.27.5 linux/amd64", hash_build.digest(path))

            def execute(cmd, **kwargs):
                if cmd[:2] == [path, "build"]:
                    cmd[cmd.index("-o") + 1].write_bytes(b"go")
                elif cmd[0] == "strip" and len(cmd) > 2:
                    cmd[-2].write_bytes(b"stripped")
                return "tool version"

            with (patch.object(hash_build, "execute", side_effect=execute) as run,
                  patch.object(hash_build, "runtime_libraries", return_value={})):
                record = hash_build.build_all(work, "qq", ["go"], go=driver)["go"]
                host = hash_build.host_info(["go"], go=driver)
            [call] = [call for call in run.call_args_list if call.args[0][0] in ("go", path)]
            self.assertEqual(call.args[0][:2], [path, "build"])
            self.assertEqual(call.kwargs["cwd"], hash_build.HERE)
            self.assertEqual(host["versions"]["go"], driver.version)
            self.assertEqual(host["tools"]["go"], {"name": "go", "sha256": driver.sha256})
            settings = {"GOFLAGS": "", "GOENV": "off", "GOWORK": "off", "GOTOOLCHAIN": "local", "GOROOT": "$GOROOT"}
            settings.update(GOOS="", GOARCH="", GOAMD64="", GOARM64="", GOEXPERIMENT="")
            self.assertEqual(record["go_environment"], settings)
            child = call.kwargs["env"]
            self.assertEqual({key: child[key] for key in settings}, dict(settings, GOROOT=str(root)))
            self.assertEqual({key: os.environ[key] for key in overrides}, overrides)


class ReleaseProfileTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name).resolve()
        self.settings = {"CARGO_PROFILE_RELEASE_LTO": "off", "CARGO_PROFILE_RELEASE_OPT_LEVEL": "2",
                         "RUSTFLAGS": "-Copt-level=0", "CARGO_ENCODED_RUSTFLAGS": "-Copt-level=0",
                         "CARGO_HOME": str(self.work / "cache"), "RUSTC": "inherited", "CARGO_INCREMENTAL": "1"}
        child = patch.object(os, "environ", self.settings.copy())
        child.start()
        self.addCleanup(child.stop)

    def check_settings(self, launch, flags=None):
        child = launch.kwargs.get("env") or os.environ
        self.assertNotIn("CARGO_PROFILE_RELEASE_LTO", child)
        self.assertNotIn("CARGO_PROFILE_RELEASE_OPT_LEVEL", child)
        self.assertNotIn("RUSTFLAGS", child)
        self.assertEqual(child.get("CARGO_ENCODED_RUSTFLAGS"), flags)
        self.assertEqual(child["CARGO_HOME"], self.settings["CARGO_HOME"])
        self.assertEqual(child["CARGO_INCREMENTAL"], "0")
        self.assertEqual(os.environ, self.settings)
        return child

    def check_profile(self, args, record, lto, units):
        options = [args[i + 1] for i, a in enumerate(args) if a == "--config"]
        profile = [value for value in options if value.startswith("profile.release.")]
        self.assertCountEqual(profile, ["profile.release.opt-level=3", f"profile.release.lto={lto}",
                                        f"profile.release.codegen-units={units}", "profile.release.incremental=false"])
        self.assertIn("CARGO_PROFILE_RELEASE_*", record["cargo_environment"]["unset"])
        self.assertEqual(record["cargo_incremental"], "0")

    def test_hash_fetch_and_build_use_the_manifest_profile(self):
        artifact = self.work / "cache/rust/release/qhash"
        artifact.parent.mkdir(parents=True)
        artifact.write_bytes(b"qhash")

        def execute(cmd, **kwargs):
            if cmd[0] == "strip":
                cmd[-2].write_bytes(b"stripped")

        with patch.object(hash_build, "execute", side_effect=execute) as run, patch.object(
                hash_build, "runtime_libraries", return_value={}):
            record = hash_build.build_all(self.work, "qq", ["rust"])["rust"]
        fetch, build_cmd, *_ = run.call_args_list
        self.check_settings(fetch)
        self.check_settings(build_cmd)
        self.assertIn("target-cpu=native", record["command"])
        self.check_profile(build_cmd.args[0], record, '"thin"', 1)

    def test_hyper_remaps_paths_only_in_the_child(self):
        artifact = self.work / "cargo/release/usage-hyper"
        artifact.parent.mkdir(parents=True)
        artifact.write_bytes(b"hyper")
        args = SimpleNamespace(qq="qq", cpus=[0], c_prefix=None)
        with patch.object(build.sp, "run") as run, patch.object(build, "rust_tool", side_effect=Path):
            record = build.build(self.work, "hyper", args, {"rust/src/main.rs": 1, "check.py": 1}, {}, go=None)
        flags = [f"{build.ROOT}=.", f"{self.work}=./out", f"{self.work / 'cache'}=./cargo"]
        child = self.check_settings(run.call_args_list[0], "\x1f".join("--remap-path-prefix=" + f for f in flags))
        self.assertEqual(child["RUSTC"], "rustc")
        self.check_profile(run.call_args_list[0].args[0], record, '"thin"', 1)


if __name__ == "__main__":
    unittest.main(buffer=True)

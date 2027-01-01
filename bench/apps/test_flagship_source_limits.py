"""Check flagship application limits and standard library inputs."""
from contextlib import redirect_stdout
from io import StringIO
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from apps import flagship

SAFETY = (
    '{"ok":true,"root_unsafe_blocks":0,"root_uses_mem":0,"root_extern":0,'
    '"ownership_errors":0,"possible_leaks":0,"disproved":0,"reachable_trust_count":0}'
)


def check_rg(args, **_):
    if args[1] == "map":
        return SimpleNamespace(stdout='{"mods":[{"m":"search"},{"m":"ignore"},{"m":"ignore_class"}]}')
    return SimpleNamespace(stdout=SAFETY)


class SourceLimitsTest(TestCase):
    def test_inline_tests_count_separately_from_production_and_shared_fixtures(self):
        code = "main() int: 0\n"
        helper = "value() int: 1\n"
        test = 'test "value":\n assert(value()==1)\n'
        with TemporaryDirectory() as folder:
            here = Path(folder)
            (here / "main.qq").write_text(code)
            (here / "helper.qq").write_text(helper + test)
            (here / "ref.c").write_text("reference")
            (here / "checks.py").write_text("fixture")
            files = {"qq": ["main.qq", "helper.qq"], "c": ["ref.c"]}

            def count(texts):
                return {path: {"o200k": len(text)} for path, text in texts.items()}

            pretty = [SimpleNamespace(returncode=0, stdout=s) for s in (code, "formatted\n" + test)]
            with (patch("agent_cost.compare_langs.subprocess.run", side_effect=pretty),
                  patch.object(flagship, "tokenize_batch", side_effect=count)):
                sizes = flagship.source_sizes("qq", here, files, ["checks.py"])
            self.assertEqual(sizes["qq"], dict(loc=4, files=files["qq"], prod_o200k=len(code + helper),
                                               test_o200k=len(test), qq_pretty_prod_o200k=len(code + "formatted\n")))
            self.assertEqual(sizes["c"]["test_o200k"], 0)
            self.assertEqual(sizes["shared_fixture_o200k"], len("fixture"))

    def test_accepts_limits_and_rejects_wide_secondary_module(self):
        with TemporaryDirectory() as tmp:
            rg = Path(tmp) / "rg"
            rg.mkdir()
            search, *helpers = (rg / name for name in flagship.APPS["rg"])
            search.write_text("// example\n" * 500)
            limit = "// " + "a" * 117
            for path in helpers:
                path.write_text(limit + "\n")
            with patch.object(flagship, "run", side_effect=check_rg) as run:
                flagship.check_qq(Path("qq"), search)
                run.reset_mock()
                for path in helpers:
                    with self.subTest(name=path.name):
                        path.write_text(limit + "b\n")
                        with self.assertRaisesRegex(ValueError, f"{path.name} line 1 has 121 columns"):
                            flagship.check_qq(Path("qq"), search)
                        path.write_text(limit + "\n")
                run.assert_not_called()

    def test_rejects_an_import_missing_from_the_registered_sources(self):
        with (patch.dict(flagship.APPS, rg=("search.qq", "ignore.qq")),
              patch.object(flagship, "run", side_effect=check_rg),
              self.assertRaisesRegex(ValueError, "qq map found .*ignore_class")):
            flagship.check_qq(Path("qq"), flagship.HERE / "rg" / "search.qq")

    def test_rejects_overlong_primary_module(self):
        with TemporaryDirectory() as tmp:
            source = Path(tmp) / "gzip.qq"
            source.write_text("// example\n" * 501)
            with patch.object(flagship, "run", side_effect=check_rg) as run:
                with self.assertRaisesRegex(ValueError, "gzip.qq has 501 lines"):
                    flagship.check_qq(Path("qq"), source)
                run.assert_not_called()

    def test_snapshot_requires_a_standard_library_listing(self):
        with TemporaryDirectory() as tmp, patch.object(flagship, "ROOT", Path(tmp)):
            with self.assertRaises(FileNotFoundError):
                flagship.source_snapshot(flagship.HERE / "rg", [], [], {})
            (Path(tmp) / "std").mkdir()
            with self.assertRaisesRegex(ValueError, "No standard library sources"):
                flagship.source_snapshot(flagship.HERE / "rg", [], [], {})

    def test_comparison_uses_the_inputs_that_passed_cutover(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = root / "rg"
            app.mkdir()
            (root / "std").mkdir()
            qq, library = root / "qq", root / "std/str.qq"
            # Discover the real sources independently of the driver's list.
            files = [qq, library, *(app / path.name for path in (flagship.HERE / "rg").glob("*.qq"))]
            for path in files:
                path.write_bytes(b"old")

            def launch(command, *, env):
                with patch.dict(os.environ, env):
                    flagship.check_compiler(flagship.digest(qq))
                    for path in files:
                        with self.subTest(changed=path.name):
                            path.write_bytes(b"new")
                            try:
                                # Even a fresh preparation can match the replacement compiler.
                                with self.assertRaisesRegex(ValueError, "changed since.*checks"):
                                    flagship.check_compiler(flagship.digest(qq))
                            finally:
                                path.write_bytes(b"old")
                    return 0

            argv = ["flagship.py", "--qq", str(qq), "rg", "--safety-cfg-cutover", "--compare"]
            with (patch.object(flagship, "ROOT", root), patch.object(flagship, "HERE", root),
                  patch.object(sys, "argv", argv),
                  patch.object(flagship, "run", side_effect=check_rg),
                  patch.object(flagship.subprocess, "call", side_effect=launch), redirect_stdout(StringIO())):
                self.assertEqual(flagship.main(), 0)

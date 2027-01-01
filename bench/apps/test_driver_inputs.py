"""Check each runner in a fresh interpreter so equally named local modules cannot hide one another."""

from pathlib import Path
import subprocess
import sys
import unittest


def check_driver(app):
    here = Path(__file__).resolve().parent
    folder = here / app
    sys.path.insert(0, str(folder))
    import run
    from apps.flagship import APPS

    if app == "gzip":
        # A new checked module must enter both capture modes without a second registration.
        APPS[app] += ("extra.qq",)
        inputs = [run.driver_inputs(run.RUNNER, False, None, live) for live in (False, True)]
        if ("runtime" in inputs[0]) or ("runtime" not in inputs[1]):
            raise ValueError("runtime evidence key must follow library capture")
        recorded = set.intersection(*[set(files.values()) for files in inputs])
    elif app == "hash":
        recorded = {here.parents[1] / path for path in run.source_snapshot()}
    else:
        sources = run.snapshot().keys()
        if app == "rg":
            sources &= run.snapshot(True).keys()
        recorded = {(folder / path).resolve() for path in sources}
    expected = {folder / name for name in APPS[app]}
    if expected - recorded:
        raise ValueError(f"{app} omitted checked modules {expected - recorded}")
    loaded = {Path(module.__file__).resolve() for name, module in list(sys.modules.items())
              if name != "__main__" and getattr(module, "__file__", None)}
    missing = sorted(path.relative_to(here.parent) for path in loaded - recorded
                     if path.is_relative_to(here.parent) and path.suffix == ".py")
    if missing:
        raise ValueError(f"{app} omitted {missing}")


class DriverInputsTest(unittest.TestCase):
    def test_recorded_inputs_cover_local_imports(self):
        for app in ("rg", "data", "hash", "gzip"):
            with self.subTest(app=app):
                command = [sys.executable, "-IB", __file__, "--check-driver", app]
                result = subprocess.run(command, capture_output=True, text=True, timeout=20)
                self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--check-driver"]:
        check_driver(sys.argv[2])
    else:
        unittest.main()

"""Keep search timing records bound to the corpus filesystem."""
from argparse import Namespace
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run


class CorpusMountTest(TestCase):
    def test_corpus_option_drift_preserves_saved_rounds(self):
        with TemporaryDirectory() as tmp:
            work = Path(tmp).resolve()
            corpus = work / "linux"
            corpus.mkdir()
            runs = work / "runs"
            runs.mkdir()
            dest = runs / "repo-literal-warm.jsonl"
            previous = b"original rounds\n"
            dest.write_bytes(previous)
            (work / "prepared.json").write_text(json.dumps(dict(vs_rg=True, corpus={"cache_pages": {
                "page_size": run.os.sysconf("SC_PAGE_SIZE")}})))
            args = Namespace(work=work, cpus="0", blocks=1, batch=1, tier="repo", query="literal", cache="warm")
            work_volume, corpus_volume = "/dev/mapper/work ext4", "corpus tmpfs"
            mount = dict(mount_id=59, device="0:57", filesystem="tmpfs", vfs_options=["rw", "relatime"])

            def findmnt(argv, *, text):
                return corpus_volume if argv[-1] == corpus else work_volume

            def mount_identity(path):
                self.assertEqual(path, corpus)
                return dict(mount)

            def record(*unused, **kwargs):
                mount["vfs_options"] = ["rw", "noatime"]
                return dest, [], [dict(new="round")]

            with (patch.object(run.os, "sched_getaffinity", return_value={0}),
                  patch.object(run.os, "sched_setaffinity"), patch.dict(run.os.environ),
                  patch.object(run.subprocess, "check_output", side_effect=findmnt),
                  patch.object(run, "mount_identity", side_effect=mount_identity, create=True),
                  patch.object(run, "verify"), patch.object(run, "runtime_identity", return_value={}),
                  patch.object(run, "read_rounds", return_value=[]), patch.object(run, "ensure_coverage"),
                  patch.object(run, "record", side_effect=record) as capture, redirect_stdout(StringIO())):
                with self.assertRaisesRegex(ValueError, "Recorded host settings changed"):
                    run.measure(args)
            self.assertEqual(capture.call_args.args[2]["host"]["volume"], corpus_volume)
            self.assertEqual(capture.call_args.args[2]["host"]["corpus_mount"]["vfs_options"], ["rw", "relatime"])
            self.assertEqual(dest.read_bytes(), previous)


if __name__ == "__main__":
    main()

"""Check exact builtin lookup alongside the streamed and indexed SDK search."""
import json
import os
import subprocess
import tempfile
from pathlib import Path

from query_session import same, session


def check_builtin(exe, wd):
    with tempfile.TemporaryDirectory(dir=wd) as tmp:
        root = Path(tmp)
        sdk = root / "sdk"
        sdk.mkdir()
        sample = sdk / "sample.qq"
        cleanup = "/// Cleanup a sample.\nclean() uint: 0\n"
        sample.write_text("struct Item: n uint\nItem.drop_val() uint: 1\n" + cleanup, encoding="utf-8")
        target = "builtin/drop_val"
        signature = "drop_val(ptr *T)"
        hit = dict(mod="builtin", name="drop_val", line=0, sig=signature, doc=target)

        def run(*args):
            result = subprocess.run(
                [exe, *args], cwd=root, env=dict(os.environ, QQ_STD=str(sdk)),
                capture_output=True, text=True, timeout=10,
            )
            assert result.returncode == 0 and not result.stderr, (exe, args, result)
            return result.stdout

        with session(exe, root, std=sdk) as query:
            for term in ("drop_val", "drop_val()", target):
                rows = same(query, "find " + term)["out"]
                assert rows and rows[0] == hit and rows.count(hit) == 1, (term, rows)
            for term in (".drop_val()", "Item.drop_val()", "std/sample.Item.drop_val()"):
                row, = same(query, "find " + term)["out"]
                assert row["mod"] == "sample" and row["name"] == "Item.drop_val" and "doc" not in row
            for term in ("drop_vall", "sizeof", "assert"):
                assert same(query, "find " + term)["out"] == [], term
        sample.write_text(cleanup, encoding="utf-8")
        with session(exe, root, std=sdk) as query:
            assert same(query, "find drop_val cleanup")["out"] == []
        assert json.loads(run("find", "--json", "drop_val", "cleanup")) == []
        assert run("find", "drop_val").splitlines()[0] == f"{target} {signature}"
        batch = json.loads(run("find", "--all", "--json", "drop_val(),cleanup"))
        assert [part["query"] for part in batch] == ["drop_val()", "cleanup"]
        assert batch[0]["hits"][0] == hit and batch[1]["hits"][0]["name"] == "clean"

        doc = run("doc", target)
        assert run("doc", "--compact", target) == doc
        assert doc.startswith(f"Signature: {signature}\n")
        assert "No import is needed." in doc and "effects of dropping T" in doc
        other = "std/sample.clean"
        assert run("doc", target, other) == f"{target}\n{doc}{other}\n{run('doc', other)}"
        file = root / target
        file.parent.mkdir()
        file.write_text("ordinary_file() uint: 1\n", encoding="utf-8")
        assert "ordinary_file" in run("doc", target)
        assert "ordinary_file" in run("doc", "./" + target)

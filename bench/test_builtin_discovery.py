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
        sample.write_text("struct Item: n uint\nItem.drop_val() uint: 1\nItem.assert() uint: 2\n"
                          + cleanup, encoding="utf-8")
        signatures = {"drop_val": "drop_val(ptr *T)", "assert": "assert(cond bool)",
                      "sizeof": "sizeof(T or value) uint"}
        hits = {name: dict(mod="builtin", name=name, line=0, sig=sig, doc=f"builtin/{name}")
                for name, sig in signatures.items()}
        target, signature = hits["drop_val"]["doc"], signatures["drop_val"]

        def run(*args):
            result = subprocess.run(
                [exe, *args], cwd=root, env=dict(os.environ, QQ_STD=str(sdk)),
                capture_output=True, text=True, timeout=10,
            )
            assert result.returncode == 0 and not result.stderr, (exe, args, result)
            return result.stdout

        with session(exe, root, std=sdk) as query:
            for name, hit in hits.items():
                for term in (name, f"{name}()", hit["doc"]):
                    rows = same(query, "find " + term)["out"]
                    assert rows and rows[0] == hit and rows.count(hit) == 1, (term, rows)
            for name in ("drop_val", "assert"):
                for term in (f".{name}()", f"Item.{name}()", f"std/sample.Item.{name}()", f"std/{name}"):
                    row, = same(query, "find " + term)["out"]
                    assert row["mod"] == "sample" and row["name"] == f"Item.{name}" and "doc" not in row
            for term in ("drop_vall", "alignof", "std/sizeof", "sizeof assert"):
                assert same(query, "find " + term)["out"] == [], term
            rows = same(query, "find assert")["out"]
            assert [row["name"] for row in rows] == ["assert", "Item.assert"], rows
            rows = same(query, "find STD/ASSERT")["out"]
            if [(row["mod"], row["name"]) for row in rows] != [("sample", "Item.assert")]:
                raise AssertionError(rows)
        batch = json.loads(run("find", "--json", "assert(),sizeof"))
        assert [(part["query"], part["hits"][0]) for part in batch] == [
            ("assert()", hits["assert"]), ("sizeof", hits["sizeof"]),
        ]
        sample.write_text(cleanup, encoding="utf-8")
        with session(exe, root, std=sdk) as query:
            assert same(query, "find drop_val cleanup")["out"] == []
        assert json.loads(run("find", "--json", "drop_val", "cleanup")) == []
        assert run("find", "drop_val").splitlines()[0] == f"{target} {signature}"
        batch = json.loads(run("find", "--all", "--json", "drop_val(),cleanup"))
        assert [part["query"] for part in batch] == ["drop_val()", "cleanup"]
        assert batch[0]["hits"][0] == hits["drop_val"] and batch[1]["hits"][0]["name"] == "clean"
        (sdk / "assert.qq").write_text("probe() uint: 0\n", encoding="utf-8")
        rows = json.loads(run("find", "--json", "std/assert.qq"))
        if [(row["mod"], row["name"]) for row in rows] != [("assert", "probe")]:
            raise AssertionError(rows)

        details = {"drop_val": "effects of dropping T", "assert": "Trap if the condition is false.",
                   "sizeof": "Use sizeof(uint) or sizeof(x)."}
        docs = {}
        for name, hit in hits.items():
            doc = run("doc", hit["doc"])
            assert run("doc", "--compact", hit["doc"]) == doc
            assert doc.startswith(f"Signature: {hit['sig']}\n"), doc
            assert "No import is needed." in doc and details[name] in doc, doc
            docs[hit["doc"]] = doc
        assert "including padding" in docs["builtin/sizeof"]
        other = "std/sample.clean"
        args = ("builtin/assert", other, target, "builtin/sizeof")
        docs[other] = run("doc", other)
        assert run("doc", *args) == "".join(f"{key}\n{docs[key]}" for key in args)
        file = root / target
        file.parent.mkdir()
        file.write_text("ordinary_file() uint: 1\n", encoding="utf-8")
        assert "ordinary_file" in run("doc", target)
        assert "ordinary_file" in run("doc", "./" + target)

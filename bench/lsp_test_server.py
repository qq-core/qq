"""Provide a checked LSP session for request fixtures."""
from contextlib import contextmanager
import os

if __package__:
    from .lsp_harness import Client, ROOT, require
    from .query_client import stdio_process
else:
    from lsp_harness import Client, ROOT, require
    from query_client import stdio_process


@contextmanager
def server(qq, root, **params):
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_CACHE=str(root / "cache"))
    with stdio_process([qq, "lsp"], cwd=root, env=settings) as proc:
        c = Client(proc)
        caps = c.call("initialize", params)["capabilities"]
        sync = caps["textDocumentSync"]
        require(sync == {"openClose": True, "change": 2, "save": True}
                and caps["positionEncoding"] == "utf-16", caps)
        c.capabilities = caps
        c.send("initialized", {})
        yield c
        reply = c.call("shutdown", None)
        require(reply is None, reply)
        c.send("exit", None)

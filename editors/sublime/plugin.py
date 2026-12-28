"""Optional clients for the compiler's stdio servers."""

import os

import sublime


_client = None
_adapter = None


def _refresh_schema():
    # Debugger can build the project schema before other packages register.
    try:
        from Debugger.modules.dap.schema import generate_lsp_json_schema
    except ImportError:
        return
    try:
        generate_lsp_json_schema()
    except Exception as error:
        # Other adapters also contribute snippets to this schema.
        print("qq could not refresh the Debugger schema", error)


def plugin_loaded():
    global _client, _adapter

    try:
        from LSP.plugin import LspPlugin
    except ImportError:
        pass
    else:
        class QqClient(LspPlugin):
            pass

        _client = QqClient
        _client.register()

    try:
        from Debugger.modules import dap
    except ImportError:
        return
    if "qq" in dap.Adapter.registered_types:
        return

    class QqAdapter(dap.Adapter):
        type = "qq"
        docs = "https://github.com/qq-core/qq/tree/main/editors/sublime"

        @property
        def configuration_snippets(self):
            source = sublime.load_resource("Packages/LSP-qq/qq.sublime-project")
            launch = sublime.decode_value(source)["debugger_configurations"][0]
            # Leave variable expansion to the debugger when the user starts a session.
            launch["program"] = launch["program"].replace("$", "\\$")
            return [{"label": launch["name"], "body": launch}]

        @property
        def configuration_schema(self):
            fields = {
                "program": {"type": "string"},
                "args": {"type": "array", "items": {"type": "string"}},
                "cwd": {"type": "string"},
                "test": {"type": "string"},
                "direct": {"type": "boolean", "default": False, "description": "Build without Clang on Linux."},
            }
            return {"launch": {"required": ["program"], "properties": fields}}

        async def start(self, console, configuration):
            source = configuration.get("program", "")
            if not isinstance(source, str) or not os.path.isabs(source) or not source.endswith(".qq"):
                raise dap.Error("Set program to the absolute path of a saved .qq file")
            cwd = configuration.get("cwd", "")
            if not isinstance(cwd, str) or "\0" in cwd:
                raise dap.Error("Set cwd to a directory path")
            if not os.path.isabs(cwd):
                cwd = os.path.normpath(os.path.join(os.path.dirname(source), cwd))
            # Debugger sends this configuration again in the launch request.
            configuration["cwd"] = cwd
            return dap.StdioTransport(["qq", "dap"], cwd=cwd)

    # Debugger registers subclasses at definition time.
    _adapter = QqAdapter.get("qq")
    _refresh_schema()


def plugin_unloaded():
    if _client is not None:
        _client.unregister()
    if _adapter is not None:
        registry = type(_adapter)
        if registry.registered_types.get("qq") is _adapter:
            del registry.registered_types["qq"]
        if _adapter in registry.registered:
            registry.registered.remove(_adapter)
            _refresh_schema()

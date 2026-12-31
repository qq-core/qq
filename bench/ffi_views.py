"""Compare generated extern signatures with both C header orders."""

import re


def c_aliases(generated):
    return {
        symbol: alias for alias, symbol in re.findall(
            r'\b((?:qqx_|qq_ext)\d+)\([^\n;]*\)\s+QQ_SYM\("([^"]+)"\);',
            generated.read_text(encoding="utf-8"),
        )
    }


def view_checks(root, stage, source, types, fields=""):
    aliases = c_aliases(root / source)
    if aliases.keys() != types.keys():
        raise SystemExit(f"{stage} {source} symbols {sorted(aliases)} != {sorted(types)}")
    checks = fields + "".join(
        f'_Static_assert(_Generic(&{aliases[name]}, {typ}:1, default:0), "{name} C type");\n'
        for name, typ in types.items()
    )
    sources = []
    for first, second in ((source, "libapi.h"), ("libapi.h", source)):
        name = f"with-{first}-{second}.c"
        (root / name).write_text(f'#include "{first}"\n#include "{second}"\n' + checks, encoding="utf-8")
        sources.append(name)
    return sources

#!/usr/bin/env python3
"""Preserve integer literal values and types when inferred arms are reordered."""

import argparse
import json
from pathlib import Path
import tempfile

from test_branch_peer_inference import ROOT, run

RUNTIME = """LIMIT=128*2
wide_if(c bool,v byte): if c: v else: LIMIT
wide_if_rev(c bool,v byte): if c: LIMIT else: v
wide_match(c bool,v byte): match c { true => v, false => 256 }
wide_match_rev(c bool,v byte): match c { false => 256, true => v }
narrow_if(c bool,v byte): if c: v else: 255
narrow_if_rev(c bool,v byte): if c: 255 else: v
signed_if(c bool,v i8): if c: v else: 128
signed_if_rev(c bool,v i8): if c: 128 else: v
neg_match(c bool,v byte): match c { true => v, false => -1 }
neg_match_rev(c bool,v byte): match c { false => -1, true => v }

same_type<T,U>(a T,b U) bool:
 _=a
 _=b
 T.type_id==U.type_id

main() uint uses panic:
 a=wide_if(false,7)
 b=wide_if_rev(true,7)
 c=wide_match(false,7)
 d=wide_match_rev(false,7)
 assert(a==256 && b==256 && c==256 && d==256)
 assert(same_type(a,0 as uint) && same_type(a,b) && same_type(a,c) && same_type(a,d))
 assert(wide_if(true,7)==7 && wide_if_rev(false,7)==7)
 assert(wide_match(true,7)==7 && wide_match_rev(true,7)==7)
 assert(narrow_if(false,7)==255 && narrow_if_rev(true,7)==255)
 assert(same_type(narrow_if(false,7),0 as byte) && same_type(narrow_if_rev(true,7),0 as byte))
 assert(signed_if(false,-7)==128 && signed_if_rev(true,-7)==128)
 assert(signed_if(true,-7)==-7 && signed_if_rev(false,-7)==-7)
 assert(same_type(signed_if(false,-7),0 as int) && same_type(signed_if_rev(true,-7),0 as int))
 assert(neg_match(false,7)==-1 && neg_match_rev(false,7)==-1)
 assert(same_type(neg_match(false,7),0 as int) && same_type(neg_match_rev(false,7),0 as int))
 r=if a==0: 1 as byte elif a==256: LIMIT else: 0 as byte
 assert(r==256 && same_type(r,a))
 _=if a!=0: 1 as byte else: LIMIT
 0
"""

ERRORS = {
    "return": ("pick(c bool,v byte) byte: if c: v else: 256", "256", "byte"),
    "local": ("pick(c bool,v byte):\n n byte=if c: 256 else: v\n n", "256", "byte"),
    "optional": ("pick(c bool,v byte) ?byte: if c: v else: 256", "256", "byte"),
    "match": ("pick(c bool,v byte) byte: match c { false => 256, true => v }", "256", "byte"),
    "unsigned": ("pick(c bool,v uint): if c: -1 else: v", "-1", "uint"),
    "signed": ("pick(c bool,v i8): match c { true => v, false => 0xffffffffffffffff }",
               "18446744073709551615", "i8"),
}


def main() -> None:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    cli.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = cli.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-branch-literal-") as raw:
        root = Path(raw)
        good = root / "inferred.qq"
        good.write_text(RUNTIME, encoding="utf-8")
        for exe in (args.qqc.resolve(), args.qq.resolve()):
            for target in ("interp", "native"):
                result = run(exe, good, "run", "-t", target)
                assert result.returncode == 0, (exe, good, target, result)
            for name, (text, value, ty) in ERRORS.items():
                bad = root / f"{name}.qq"
                bad.write_text(text + "\nmain() {}\n", encoding="utf-8")
                result = run(exe, bad, "check", "--json")
                assert result.returncode == 1 and result.stdout, (exe, bad, result)
                data = json.loads(result.stdout)
                assert not data["ok"] and len(data["errors"]) == 1, (exe, bad, data)
                error = data["errors"][0]
                wanted = f"integer literal {value} out of range for '{ty}'"
                assert (error["code"], error["msg"]) == ("E116", wanted), (exe, bad, data)
    print("PASS integer literal peers in Stage 0 and Selfhost")


if __name__ == "__main__":
    main()

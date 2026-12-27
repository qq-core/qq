#!/usr/bin/env python3
"""Preserve integer literal values and types when inferred arms are reordered."""

import argparse
import json
from pathlib import Path
import tempfile

from test_branch_peer_inference import ROOT, run

RUNTIME = """LIMIT=128*2
NEG_ENDPOINT=-128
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

id<T>(x T) T: x
nested_byte(c,d bool,v byte) byte: id((if !c: (if d: 1 else: 2) else: v))

nested_literals(c,d bool,v byte,s i8):
 a=if c: v else: (if d: 1 elif c: 2 else: 3)
 b=if !c: (if d: 1 elif c: 2 else: 3) else: v
 assert(same_type(a,v) && same_type(b,v) && a==b)
 wide=match c { true => v, false => (if d: LIMIT else: 2) }
 wide_rev=match c { false => (if d: LIMIT else: 2), true => v }
 assert(same_type(wide,0 as uint) && same_type(wide,wide_rev) && wide==wide_rev)
 signed=if c: v else: (if d: LIMIT else: -1)
 signed_rev=if !c: (if d: LIMIT else: -1) else: v
 assert(same_type(signed,0 as int) && same_type(signed,signed_rev) && signed==signed_rev)
 narrow_signed=if c: s else: (if d: -NEG_ENDPOINT else: NEG_ENDPOINT)
 narrow_rev=if !c: (if d: -NEG_ENDPOINT else: NEG_ENDPOINT) else: s
 assert(same_type(narrow_signed,0 as int) && same_type(narrow_signed,narrow_rev) && narrow_signed==narrow_rev)
 if !c && d: assert(wide==256 && signed==256 && narrow_signed==128)
 if !c && !d: assert(wide==2 && signed==-1 && narrow_signed==-128)

nested_matches(c,d bool,v byte,s i8):
 narrow=if c: v else: (match d { true => 255, false => 1 })
 narrow_rev=if !c: (match d { true => 255, false => 1 }) else: v
 assert(same_type(narrow,v) && same_type(narrow,narrow_rev) && narrow==narrow_rev)
 wide=match c { true => v, false => (match d { true => LIMIT, false => 1 }) }
 wide_rev=match c { false => (match d { true => LIMIT, false => 1 }), true => v }
 assert(same_type(wide,0 as uint) && same_type(wide,wide_rev) && wide==wide_rev)
 signed=if c: s else: (match d { true => -NEG_ENDPOINT, false => NEG_ENDPOINT })
 signed_rev=if !c: (match d { true => -NEG_ENDPOINT, false => NEG_ENDPOINT }) else: s
 assert(same_type(signed,0 as int) && same_type(signed,signed_rev) && signed==signed_rev)
 mixed=if c: v else: (if d: (match c { true => 2, false => 3 }) else: 4)
 mixed_rev=if !c: (if d: (match c { true => 2, false => 3 }) else: 4) else: v
 assert(same_type(mixed,v) && same_type(mixed,mixed_rev) && mixed==mixed_rev)
 if !c && d: assert(narrow==255 && wide==256 && signed==128 && mixed==3)
 if !c && !d: assert(narrow==1 && wide==1 && signed==-128 && mixed==4)

arithmetic(c,d bool,v byte):
 a=if c: v else: 256-1
 b=if !c: 256-1 else: v
 assert(same_type(a,0 as uint) && same_type(a,b) && a==b)
 x=if c: v else: (if d: (255+1)/2 else: 2)
 y=if !c: (if d: (255+1)/2 else: 2) else: v
 narrow byte=if c: v else: (if d: (255+1)/2 else: 2)
 assert(same_type(x,0 as uint) && same_type(x,y) && x==y)
 if !c && d: assert(a==255 && x==128 && narrow==0)

main() uint uses panic:
 assert(nested_byte(false,true,7)==1 && nested_byte(false,false,7)==2 && nested_byte(true,true,7)==7)
 nested_literals(false,true,7,-7)
 nested_literals(false,false,7,-7)
 nested_literals(true,true,7,-7)
 nested_matches(false,true,7,-7)
 nested_matches(false,false,7,-7)
 nested_matches(true,true,7,-7)
 arithmetic(false,true,7)
 arithmetic(false,false,7)
 arithmetic(true,true,7)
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
    "nested": ("pick(c,d bool,v byte) byte: if c: v else: (if d: 256 else: 2)", "256", "byte"),
    "nested_match": ("pick(c,d bool,v byte) byte: if c: v else: (match d { true => 256, false => 2 })", "256", "byte"),
    "optional": ("pick(c bool,v byte) ?byte: if c: v else: 256", "256", "byte"),
    "match": ("pick(c bool,v byte) byte: match c { false => 256, true => v }", "256", "byte"),
    "unsigned": ("pick(c bool,v uint): if c: -1 else: v", "-1", "uint"),
    "unsigned_nested": ("pick(c,d bool,v uint): if c: v else: (if d: -1 else: 0)", "-1", "uint"),
    "unsigned_nested_rev": ("pick(c,d bool,v uint): if !c: (if d: -1 else: 0) else: v", "-1", "uint"),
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

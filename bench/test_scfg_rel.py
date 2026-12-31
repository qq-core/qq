#!/usr/bin/env python3
"""Check when a scalar guard justifies disjoint borrows at a call."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

from safety_cfg_cutover import check_report
from safety_cfg_parity import ROOT, compare, run

HEADER = """swap(a,b *uint):
 t=*a
 *a=*b
 *b=t
clear(a,b *?uint):
 *a=none
 *b=none
merge(a,b []uint):
 if a.len>0: a[0]=7
 if b.len>0: b[0]=9
front(p *uint,t []uint): if t.len>0: *p=t[0]
back(t []uint,p *uint): if t.len>0: t[0]=*p
keep(t []uint,p *uint) *uint: p
pick(a,b *uint) *uint: a
three(a,b,c *uint): *a=*b+*c
exchange(a,b *f64):
 t=*a
 *a=*b
 *b=t
set(a *uint, b uint) uint:
 *a=b
 b
"""
SWAP = "swap(&s[i],&s[j])"
MERGE = "merge(s[..i],s[j..])"
# A long weak chain fills a bounded relation table. The strict middle
# link must distinguish both earlier keys from e, in either insertion order.
CHAIN = "a<=b<=c<=d<=e<=f<=g && g<=h && a!=b"
PRESSURE = "(((i<=s.len && i!=s.len) && (j<=s.len && j!=s.len)) && ((i<=k && j<=k) && (i<k && i==j)))"
ACCEPT = (
    f"if s[i]>s[j]: {SWAP}",
    "if s[i]==s[j]: return\n swap(&s[j],&s[i])",
    f"if !(s[j]<=s[i]) && flag: {SWAP}",
    f"if s[i]!=s[j] || i>j: {SWAP}",
    f"if {CHAIN} && d!=e:\n  if s[i]!=s[j]: swap(&s[b],&s[e])",
    f"if i<j<s.len:\n  if s[i]>=s[j]: {SWAP}",
    f"if i<j<s.len && s[i]>s[j]: {SWAP}",
    "for i in 1..s.len:\n  if s[i]<s[0]: swap(&s[i],&s[0])",
    f"if flag && i<j: {SWAP}",
    f"if i<j && !flag: {SWAP}",
    "if flag || i>s.len: return\n merge(s[..i],s[i..])",
    f"if i<j:\n  if flag: {SWAP}",
    "if j==k: front(&s[i],s[j..k])",
    "if j!=k: return\n back(s[j..k],&s[i])",
    "if j<=k && k<=j: merge(s[j..k],s[..i])",
    "if i<j || j==k: front(&s[i],s[j..k])",
    "if j==0: back(s[..j],&s[i])",
    "if j<=i<k: return\n front(&s[i],s[j..k])",
    "if !(k>i>=j): back(s[j..k],&s[i])",
    "if a<=j:\n  if !(a<=i<k): front(&s[i],s[j..k])",
    f"if i<j || j<i: {SWAP}",
    f"if i<j || i==j: {MERGE}",
    "if i<j || k<=i: front(&s[i],s[j..k])",
    "if j<=i && i<k: return\n back(s[j..k],&s[i])",
    "if (i<j || k<=i) && j<=k: back(s[j..k],&s[i])",
    "if i<=a || k<=i:\n  if a<j: front(&s[i],s[j..k])",
    "if i<=j:\n  if i!=j || k<=i: front(&s[i],s[j..k])",
    "if i<j: front(&s[i],s[j..])",
    "if i<j: back(s[j..],&s[i])",
    "if j<=i: front(&s[i],s[..j])",
    "if j==i: back(s[..j],&s[i])",
    "if i<=k && k<j: front(t=s[j..],p=&s[i])",
    "if 1<i: front(&s[1],s[i..])",
    "if i<=2: back(s[..i],&s[2])",
    "if i<j && j<=k: front(&s[i],s[j..k])",
    "if k<=i && j<=k: back(s[j..k],&s[i])",
    "if i!=0: swap(&s[0],&s[i])",
    "if i<2: swap(&s[i],&s[3])",
    "if 2==i: return\n swap(&s[i],&s[2])",
    "if i<=3: merge(s[..i],s[3..])",
    "if 4<=i: merge(s[i..],s[..3])",
    "if i<=k:\n  if !(k>2 || j>=s.len): merge(s[..i],s[2..])",
    f"if !(i==j): {SWAP}",
    f"if !(i>=k || k>=s.len):\n  if k<=j: {SWAP}",
    "a==b && a<g else return\n if b>g || a>g: return\n a<=f && a<=e else return\n"
    " if a>d || b==c: return\n b<=c && a!=c else return\n if a>c: return\n swap(&s[b],&s[g])",
    "if a<=b && b<=c:\n  if c<=d && (a!=b && c!=d): swap(&s[b],&s[d])",
    "if i<=k && i!=k:\n  if j<k || i==j: return\n  swap(&s[i],&s[j])",
    "if i<=k:\n  if (k<=a && a<=b) && b<=j: merge(s[..i],s[j..])",
    f"if {PRESSURE}: swap(&s[j],&s[k])",
    f"if {CHAIN} && d!=e: swap(&s[b],&s[e])",
    f"if d!=e && {CHAIN}: swap(&s[c],&s[e])",
    f"if {CHAIN} && h!=g: swap(&s[e],&s[h])",
    f"if i<j: {SWAP}",
    f"if i<j:\n  t=k+1\n  {SWAP}",
    f"if i<=j:\n  t uint=k\n  {MERGE}",
    f"t=k\n if i<j:\n  t=0\n  {SWAP}",
    "t=k\n if i<k:\n  t=j\n  if k<=t: swap(&s[i],&s[t])",
    "if i<j: swap(b=&s[j],a=&s[i])",
    f"if i!=j: {SWAP}",
    f"i<j else return\n {SWAP}",
    f"if i<k<=j<s.len: {SWAP}",
    f"if i==k || j<=k: return\n if i<k: {SWAP}",
    f"if i<=j: {MERGE}",
    f"if i==j: {MERGE}",
    "if j>=i: merge(s[j..],s[..i])",
    # Taking the address of a slot previously disabled every later dynamic split.
    f"if j>i: {SWAP}\n if i<=s.len: merge(s[..i],s[i..])",
    f"if i<k && k<=j && j<s.len: {SWAP}",
    f"if i<=k && k!=i && k<=j: {SWAP}",
    f"if i!=k && k>=i && k<=j: {SWAP}",
    f"if i<=k:\n  if k<=j: {MERGE}",
    f"if i>=j: return\n {SWAP}",
    f"if i==k: return\n elif j<i: {SWAP}",
    f"while i<j:\n  {SWAP}\n  i++",
    "for t in 0..s.len if t<j: swap(&s[t],&s[j])",
    "for t in j..s.len: back(s[..j],&s[t])",
    "for t in j..s.len: merge(s[..j],s[t..])",
    "for t in 1..s.len: swap(&s[t-1],&s[t])",
    "if flag: swap(&s[i],&s[1+i])",
    "swap(&s[i-1],&s[1+i])",
    "if i<j: front(&s[0+i],s[j..])",
    "if i!=j: swap(&s[2+i],&s[j+2])",
    "if i<k<=j: swap(&s[i-1],&s[j+0xffff_ffff_ffff_ffff])",
    "if flag: swap(&s[i+0xffff_ffff_ffff_ffff],&s[i])",
    "for t in 1..s.len: swap(&s[0],&s[t])",
    "for t in j..s.len if i<=j || (i<=k && k<=j): back(s[..i],&s[t])",
    "for t in i..j { swap(&s[t],&s[j]); i=t }",
    "for t..3: swap(&s[t],&s[3])",
    "for t..j: swap(&s[t],&s[j])",
    "for t..j: merge(s[..t],s[j..])",
    "for t..j:\n  pad=j+1\n  swap(&s[t],&s[j])\n  _=pad",
    "for t..j if j<=k: swap(&s[t],&s[k])",
    "for t..j if j<=k || (a<=k && j<=a): swap(&s[t],&s[k])",
    "for t..s.len: if s.len<=j: merge(s[..t],s[j..])",
    "for t..j: swap(&s[t],&s[j])\n j=0",
)
REJECT = (
    f"if s[i]>=s[j]: {SWAP}",
    f"if !(s[i]<s[j]): {SWAP}",
    f"if s[i]!=s[j] || flag: {SWAP}",
    f"if s[i]!=s[j]:\n  j=i\n  {SWAP}",
    "if s[i]!=s[j]: swap(&s[i],&s[i])",
    f"if s[i]!=s[i]: {SWAP}",
    "if s[i]!=s[j]: swap(&s[i+1],&s[j+1])",
    "if s[i]!=s[j]: _=pick(&s[i],&s[j])",
    f"if s[i]!=s[j]:\n  s[0]=2\n  {SWAP}",
    f"q=&s[i]\n _=*q\n if s[i]!=s[j]: {SWAP}",
    "if s[i]!=s[j]: front(&s[i],s[j..])",
    f"if s[i]!=s[k]: {SWAP}",
    f"p=&i\n _=*p\n if s[i]!=s[j]: {SWAP}",
    f"if s[i]!=s[set(&i,j)]: {SWAP}",
    f"t=s\n if t[i]!=s[j]: {SWAP}",
    f"if s?[i]!=s?[j]: {SWAP}",
    "t f64[4]\n if t[i]!=t[j]: exchange(&t[i],&t[j])",
    "t f64[4]\n if !(t[i]<=t[j]): exchange(&t[i],&t[j])",
    f"if i<j<s.len:\n  if s[set(&i,j)]>=s[j]: {SWAP}",
    f"if i<=j<s.len:\n  if s[i]>=s[j]: {SWAP}",
    f"if i<j || s[i]>=s[j]: {SWAP}",
    "for i..s.len:\n  if s[i]<=s[0]: swap(&s[i],&s[0])",
    f"if flag || i<j: {SWAP}",
    f"if i<j || !flag: {SWAP}",
    f"if flag && i<=j: {SWAP}",
    f"if i<j && flag:\n  i=j\n  {SWAP}",
    "if j<=k: front(&s[i],s[j..k])",
    "if j==k:\n  k++\n  front(&s[i],s[j..k])",
    "if j==k: front(&s[i],s[j..set(&k,j)])",
    "if j!=k || i<j: front(&s[i],s[j..k])",
    "if j==k: swap(&s[j],&s[k])",
    "if j==k: _=keep(s[j..k],&s[i])",
    "if j<i<k: return\n front(&s[i],s[j..k])",
    "if !(j<=i<k):\n  i=j\n  back(s[j..k],&s[i])",
    "if !(j<=i<set(&k,j)): front(&s[i],s[j..k])",
    "if !(j<=i<k<s.len): front(&s[i],s[j..k])",
    "if !(j<=i<k) && !(a<=i<b): front(&s[i],s[j..k])",
    "if i<=j || k<=i: front(&s[i],s[j..k])",
    "if i<j || i<=k: back(s[j..k],&s[i])",
    "if i<j || set(&i,j)==k: front(&s[i],s[j..k])",
    "if set(&i,j)==k || k<=i: back(s[j..k],&s[i])",
    "if i<j || i>=k:\n  i=j\n  front(&s[i],s[j..k])",
    "if i<=j || i!=j: swap(&s[i],&s[j])",
    "if i<k || k<=j: merge(s[..i],s[j..])",
    "if (i<j || i==j) && (i!=j || k<=i): front(&s[i],s[j..k])",
    "if i<=j: front(&s[i],s[j..])",
    "if i!=j: back(s[j..],&s[i])",
    "if i<j: front(&s[i],s[..j])",
    "if i<s.len: back(s[i..],&s[i])",
    "if j<=i && i<k: front(&s[i],s[j..k])",
    "if i<j:\n  i=j\n  back(s[j..],&s[i])",
    "if i<j: front(&s[i],s[set(&j,i)..])",
    "if i<j: _=keep(s[j..],&s[i])",
    "if 1<=i: front(&s[1],s[i..])",
    "if i==0: swap(&s[0],&s[i])",
    "if i!=2: swap(&s[i],&s[3])",
    "if i!=0:\n  i=0\n  swap(&s[i],&s[0])",
    "if i>3: merge(s[..i],s[3..])",
    "if i<2: merge(s[i..],s[..2])",
    "if s.len>i: swap(&s[i],&s[0])",
    f"if !(i<j): {SWAP}",
    f"if !(i>=j || set(&i,j)!=j): {SWAP}",
    "a==b && a<g else return\n if b>g || a>g: return\n a<=f && a<=e else return\n"
    " if a>d || b==c: return\n b<=c && a!=c else return\n if a>c: return\n swap(&s[b],&s[a])",
    "if i<k:\n  i=j\n  if k<=j && k!=a: swap(&s[i],&s[j])",
    "if i<k:\n  if k<=j && set(&i,j)==j: swap(&s[i],&s[j])",
    "if i<k:\n  if a==b: i=j\n  if k<=j && k!=a: swap(&s[i],&s[j])",
    f"if {PRESSURE}: swap(&s[i],&s[j])",
    f"if {CHAIN} && d!=e: swap(&s[b],&s[d])",
    f"if {CHAIN} && d!=e: swap(&s[e],&s[h])",
    f"if i<=j: {SWAP}",
    f"if i!=k && k<=j: {SWAP}",
    f"i<=j else return\n {SWAP}",
    f"if i<=k<=j: {SWAP}",
    f"if i<k<=j: return\n {SWAP}",
    f"if i<k<set(&i,j): {SWAP}",
    "if i<j: swap(&s[i],&s[i])",
    "t=s\n if i<j: swap(&s[i],&t[i])",
    f"if i<j:\n  i uint=j\n  {SWAP}",
    f"if i<j:\n  s=s[..i]\n  {SWAP}",
    "if i<j: merge(s[..j],s[i..])",
    f"if i!=j: {MERGE}",
    f"if i<j:\n  i=j\n  {SWAP}",
    "t=i\n if t<j:\n  t=j\n  swap(&s[t],&s[j])",
    f"t=k\n if i<t:\n  t=j\n  if t<=j: {SWAP}",
    f"if i<=j:\n  i++\n  {MERGE}",
    f"p=&i\n if i<j:\n  *p=j\n  {SWAP}",
    f"if i<j && set(&i,j)==j: {SWAP}",
    "if i<j: swap(&s[i],&s[set(&i,j)])",
    "if i<=j: merge(s[set(&j,k)..i],s[j..])",
    f"if i<j || k<j: {SWAP}",
    f"if i<j: _=i\n {SWAP}",
    f"if i<j:\n  if k==j: i=j\n  {SWAP}",
    f"while i<j:\n  i++\n  {SWAP}",
    f"if i<j: return\n elif i==j: {SWAP}",
    "if i<j: _=pick(&s[i],&s[j])",
    "if i<j: three(&s[i],&s[j],&s[j])",
    "for t in j..s.len: swap(&s[j],&s[t])",
    "for t in j..s.len if i<=j || i<=k: back(s[..i],&s[t])",
    "for t in j..s.len:\n  j=t+1\n  back(s[..j],&s[t])",
    "for t in j..s.len { back(s[..j],&s[t]); j=t+2 }",
    "for t in j..s.len:\n  defer j=t+2\n  back(s[..j],&s[t])",
    "p=&j\n _=*p\n for t in j..s.len: back(s[..j],&s[t])",
    "if flag: swap(&s[i+0],&s[i])",
    "if flag: swap(&s[2-i],&s[i])",
    "swap(&s[i+1],&s[j+1])",
    "if i!=j: clear(&s?[i],&s?[j])",
    "if i!=j: clear(&s?[i+1],&s?[j+1])",
    "if i<j: swap(&s[i+1],&s[j-1])",
    "if i<=j: swap(&s[i+2],&s[2+j])",
    "if i!=j:\n  j=i\n  swap(&s[i-1],&s[j-1])",
    "if i<s.len: front(&s[i-1],s[i..])",
    "if i<j: swap(&s[i],&s[j-1])",
    "if flag: swap(&s[i-1],&s[i+0xffff_ffff_ffff_ffff])",
    "if i<s.len: back(s[..i],&s[i+0xffff_ffff_ffff_ffff])",
    "if flag: swap(&s[i],&s[set(&i,0)+i])",
    "p=&i\n _=*p\n if flag: swap(&s[i],&s[i+1])",
    "for t..=3: swap(&s[t],&s[3])",
    "for t..j: swap(&s[t],&s[k])",
    "for t..j:\n  j=t\n  swap(&s[t],&s[j])",
    "for t..j:\n  defer j=0\n  swap(&s[t],&s[j])",
    "for t..j { swap(&s[t],&s[j]); j=t }",
    "p=&j\n _=*p\n for t..j: swap(&s[t],&s[j])",
    "for t..s.len:\n  s=s[1..]\n  if s.len<=j: merge(s[..t],s[j..])",
)


RECORD_HEADER = """struct Row: tag byte, key uint
packed struct Packed: tag byte, key uint
struct Empty {}
struct ViewRow: key uint, label str
struct OwnerRow: key uint
OwnerRow.close(): key=0

swap_row(a,b *Row):
 t=*a
 *a=*b
 *b=t
swap_packed(a,b *Packed):
 t=*a
 *a=*b
 *b=t
swap_empty(a,b *Empty):
 t=*a
 *a=*b
 *b=t
touch_view(a,b *ViewRow):
 a.key=1
 b.key=2
touch_owner(a,b *OwnerRow):
 a.key=1
 b.key=2
merge_row(a,b []Row):
 if a.len>0: a[a.len-1].key=7
 if b.len>0: b[0].key=9
front_row(a *Row,b []Row):
 a.key=7
 if b.len>0: b[0].key=9
trusted_row(a,b *Row):
 trust:
  a.key=7
  b.key=9
"""

# Positive cases use two views of the same descriptor and keep bounds checks.
RECORD_ACCEPT = (
    ("s []Row", "if i<j<s.len: swap_row(&s[i],&s[j])"),
    ("s []Row", "if i<=j: merge_row(s[..i],s[j..])"),
    ("s []Row", "if i<j: front_row(&s[i],s[j..])"),
    ("s Packed[4]", "if i!=j: swap_packed(&s[i],&s[j])"),
)
RECORD_REJECT = (
    ("s []Row", "if i<=j: swap_row(&s[i],&s[j])"),
    ("s []Row", "if i<j: merge_row(s[..j],s[i..])"),
    ("s []Row", "if i<j:\n  j=i\n  swap_row(&s[i],&s[j])"),
    ("s []Row", "if i<j: front_row(&s[i],s[i..j])"),
    ("s []Row", "if i<j: trusted_row(&s[i],&s[j])"),
    ("s []Empty", "if i<j: swap_empty(&s[i],&s[j])"),
    ("s []ViewRow", "if i<j: touch_view(&s[i],&s[j])"),
    ("s []OwnerRow", "if i<j: touch_owner(&s[i],&s[j])"),
)


def record_cases(path):
    source = RECORD_HEADER
    expected = []
    for i, (param, body) in enumerate((*RECORD_ACCEPT, *RECORD_REJECT)):
        source += f"row_probe{i}({param},i,j uint):\n {body}\n"
        if i >= len(RECORD_ACCEPT):
            expected.append(("E132", source.count("\n")))
    path.write_text(source)
    return expected


def check(binary, path, expected):
    proc = subprocess.run([binary, "check", "--json", "--safety-cfg-cutover", path],
                          cwd=ROOT, capture_output=True, text=True, timeout=60)
    rows = check_report(json.loads(proc.stdout), proc.returncode, require_solver_work=True)
    actual = sorted((d["code"], d["line"]) for d in rows)
    if actual != expected:
        raise RuntimeError((binary, path.name, actual, expected))
    # Shadow mode must preserve the old result and report the same CFG decisions.
    report, _ = run(binary, path.relative_to(ROOT), expected_ok=False)
    shadow = sorted((d["code"], d["primary"]["line"]) for d in report["findings"])
    if shadow != expected:
        raise RuntimeError((binary, path.name, shadow, expected))
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", required=True, type=Path)
    parser.add_argument("--selfhost", required=True, type=Path)
    args = parser.parse_args()
    bins = args.stage0.resolve(), args.selfhost.resolve()
    if os.path.samefile(*bins):
        parser.error("Stage 0 and Selfhost must be distinct executables")
    (ROOT / "target").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="scfg_rel_", dir=ROOT / "target") as folder:
        for name, cases in (("accept", ACCEPT), ("reject", REJECT)):
            path = Path(folder) / f"{name}.qq"
            source = HEADER
            expected = []
            for i, body in enumerate(cases):
                source += f"probe{i}(s []uint,i,j,k,a,b,c,d,e,f,g,h uint,flag bool):\n {body}\n"
                if name == "reject":
                    expected.append(("E132", source.count("\n")))
            path.write_text(source)
            compare(*(check(binary, path, expected) for binary in bins))
        path = Path(folder) / "records.qq"
        expected = record_cases(path)
        compare(*(check(binary, path, expected) for binary in bins))
    print(f"SCFG scalar guards passed {len(ACCEPT)} positive and {len(REJECT)} negative paired cases")
    print(f"SCFG record guards passed {len(RECORD_ACCEPT)} positive and {len(RECORD_REJECT)} negative paired cases")


if __name__ == "__main__":
    main()

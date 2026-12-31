"""Check string views that share word storage across calls."""


def word_siblings():
    for label, ty, write, effects in (
        ("array", "word[4]", "(*p)[0]=7", ""),
        ("vector", "Vec<word>", "p.push(7)", " uses alloc"),
    ):
        prelude = f"""import std/bytes
import std/vec
struct Row: data {ty},text str
update(p *{ty},s str) byte{effects}:
 {write}
 s[0]
probe(r *Row) byte{effects}:
 update(&r.data,r.text)
"""
        indirect = prelude + f"""bind(r *Row) byte{effects}:
 r.text=bytes.u32_le_view(r.data[..])
 probe(r)
"""
        yield "word_" + label, indirect, [("E132", 8, 2)]
        yield "word_numeric_" + label, prelude.replace("word", "uint"), False
        method = f"""import std/bytes
import std/vec
struct View: text str
struct Source: data {ty}
View.update(p *{ty}) byte{effects}:
 {write}
 text[0]
probe(v *View,x,y *Source) byte{effects}:
 v.text=bytes.u32_le_view(x.data[..])
"""
        yield "word_method_" + label, method + " v.update(&x.data)\n", True
        yield "word_other_" + label, method + " v.update(&y.data)\n", False
    for label, ty, write, actual in (
        ("element", "*word", "*p=1", "&x.data[0]"),
        ("slice", "[]word", "p[0]=1", "x.data[..]"),
    ):
        yield "word_" + label, f"""import std/bytes
struct Source: data word[4]
struct View: text str
View.write(p {ty}) byte:
 {write}
 text[0]
probe(v *View,x *Source) byte:
 v.text=bytes.u32_le_view(x.data[..])
 v.write({actual})
""", True
    for label, types in (("key", "word,uint"), ("value", "uint,word")):
        yield "word_map_" + label, f"""import std/map
struct Frame: text str, tab map.Map<{types}>
copy(s const *str,tab *map.Map<{types}>) byte uses alloc:
 tab.set(0,0)
 (*s)[0]
probe(f *Frame) byte uses alloc:
 copy(&f.text,&f.tab)
""", True

"""Typed JSON and JSONB results for the live SQLite differential runner."""

# The id column is version-dependent. Use one reference build for both text and binary walks.
_COLUMNS = "key, value, type, atom, id, parent, fullkey, path, root"
_SCALAR = """'{"a.b":[{"x":false}]}', '$."a.b"[#-1].x'"""
_TREE = """'{"a":[true,null,{"x.y":"t","empty":[]}],"other":9}', '$.a'"""

CASES: dict[str, tuple[str, ...]] = {
    "json.scalar": (
        """SELECT json_extract('32','$'), json_extract('32.0','$'), json_extract('"32"','$'),
                  json_extract('false','$'), json_extract('null','$')""",
        """SELECT json_type('{"x":null}','$.x'), json_type('{"x":null}','$.missing')""",
    ),
    "json.paths": (
        """SELECT json_extract('{"a.b":[true,2,{"k":null}],"d":1,"d":2}',
                               '$."a.b"[#-1]', '$.d', '$."a.b"[0]', '$.absent')""",
        r"""SELECT json_extract('{"\u0061":0,"a":2}', '$.a'), json_extract('{"a":2}', '$."\u0061"')""",
    ),
    "json.fullkey.each": (
        r"""SELECT key,fullkey,path FROM json_each('{"x0":1,"_x":2,"a_b":3,"x_":4,"0x":5,"":6}') ORDER BY id""",
    ),
    "json.fullkey.tree": (
        r"""SELECT hex(key),fullkey,path FROM json_tree('{"a_b":[{"é":1,"\"":2,"a\u0000b":3}]}') ORDER BY id""",
    ),
    "jsonb.fullkey.each": (
        r"""SELECT key,fullkey,path FROM jsonb_each(jsonb('{"a_b":{"c_d":1,"A9":2}}'),'$.a_b') ORDER BY id""",
    ),
    "jsonb.fullkey.tree": (
        r"""SELECT hex(key),fullkey,path FROM jsonb_tree(jsonb_object('a'||char(0)||'_b',1,'k_1',jsonb('[2]')))
           ORDER BY id""",
    ),
    "json.fullkey.json5": (
        r"""SELECT hex(key),fullkey,path FROM json_tree('{''\x41'':{''a\''b'':1},''q"u'':2}') ORDER BY id""",
    ),
    "jsonb.fullkey.raw": (
        """SELECT hex(key),hex(fullkey),hex(path) FROM jsonb_tree(x'5c3a61006201') ORDER BY id""",
        """SELECT hex(key),hex(fullkey),hex(path) FROM jsonb_each(x'5c3a61225c01') ORDER BY id""",
    ),
    "json.escape": (
        r"""SELECT json_extract('"a\u0000b"','$'), json_extract('"\uD83D\uDE80"','$'),
                   json(' { "k" : "a\/b\u0041" } ')""",
    ),
    "json.operators": (
        """SELECT '["s",false,null]' -> -2, '["s",false,null]' ->> -2, '{"x":[1,2]}' -> 'x' ->> -1""",
    ),
    "json.constructors": (
        """SELECT json_array('[1]',json('[1]'),json_object('x',null,'x',1)),
                  json_object('a','[[1]]' -> 0,'b','[[1]]' ->> 0)""",
        """CREATE TABLE saved(v TEXT)""",
        """INSERT INTO saved VALUES (json('[1]'))""",
        """SELECT json_array(v,json(v)) FROM saved""",
    ),
    "json.json5": (
        r"""SELECT json('/*x*/{a:0x10,b:[+.5,2.,NaN,],s:''\x43'',}'),
                   json_valid('{a:1,}'), json_valid('{a:1,}',2)""",
    ),
    "json.format": (
        """SELECT json_pretty('{"a":[1,2]}','->'), json_pretty('[1]'),
                  json_quote('[1]'), json_quote(json('[1]')), json_quote(jsonb('[1]'))""",
        """SELECT json_array_length('true'), json_array_length('{"a":[]}','$.b'),
                  json_array_length('{"a":[null,false]}','$.a')""",
    ),
    "json.edit": (
        """SELECT json_array_insert('[1,2]','$[1]',9), json_insert('[1,2]','$[1]',9),
                  json_replace('[1,2]','$[1]',9)""",
        """SELECT json_set('{}','$.a',json('[]'),'$.a[#]',1,'$.a[#]',2),
                  json_remove('[0,1,2,3]','$[1]','$[1]')""",
        """SELECT json_patch('{"x":{"a":1,"b":2},"v":[1,2]}','{"x":{"a":null},"v":[9]}')""",
    ),
    "json.each": (
        """SELECT key, value, type, atom FROM json_each('[9223372036854775807,9223372036854775808,1.0]')
           ORDER BY key""",
        f"SELECT {_COLUMNS} FROM json_each({_SCALAR})",
        f"SELECT {_COLUMNS} FROM json_tree({_SCALAR})",
    ),
    "json.tree": (
        f"SELECT {_COLUMNS} FROM json_tree({_TREE}) ORDER BY id",
    ),
    "json.join": (
        """CREATE TABLE docs(id INTEGER PRIMARY KEY, v TEXT)""",
        """INSERT INTO docs VALUES (1,'{"a":[false,null]}'), (2,'{"a":[]}'), (3,'{}')""",
        """SELECT d.id, e.key, e.type, e.value FROM docs AS d LEFT JOIN json_each(d.v,'$.a') AS e ON true
           ORDER BY d.id, e.key""",
    ),
    "json.aggregate": (
        """SELECT json_group_array(json_object('k',key,'v',value) ORDER BY key DESC)
           FROM json_each('{"a":1,"b":"two"}')""",
    ),
    "jsonb.aggregate": (
        """SELECT json_group_object(key,value ORDER BY key), jsonb_group_object(key,value ORDER BY key),
                  jsonb_group_array(value ORDER BY key) FROM json_each('{"z":null,"a":"a"}')""",
    ),
    "jsonb.header": (
        # Payload lengths 11, 12, 255 and 256 require three distinct header widths.
        *(f"""SELECT jsonb('"{'x' * n}"')""" for n in (11, 12, 255, 256)),
        r"""SELECT jsonb('{"a":[true,false,null,-1,1.5],"e":"a\nb"}')""",
    ),
    "jsonb.input": (
        # The same bytes are JSONB integer 455 and UTF-8 text 3455.
        """SELECT json(x'33343535'), json(CAST(x'33343535' AS TEXT)), json_valid(x'33343535',8)""",
        """SELECT jsonb_extract(x'4b13311332','$[0]','$[1]'), jsonb_extract(x'4b13311332','$[0]')""",
    ),
    "jsonb.validation": (
        # A valid outer header with a truncated second integer passes only the superficial check.
        """SELECT json_valid(x'3b133113',4), json_valid(x'3b133113',8), json_error_position(x'3b133113')""",
    ),
    "jsonb.constructors": (
        """SELECT jsonb_object('x',jsonb_array(1,null),'q','[1]'), jsonb_set(jsonb('[0,1]'),'$[#]',2)""",
    ),
    "jsonb.edit": (
        """SELECT jsonb_array_insert('{"xs":[1,3]}','$.xs[1]',2,'$.xs[#-1]',9),
                  jsonb_insert('[1,2]','$[1]',9), jsonb_replace('[1,2]','$[1]',9)""",
        """SELECT jsonb_remove('{"a":[1,2]}','$.a[0]'), jsonb_patch('{"a":[1,2]}','{"a":null}')""",
    ),
    "jsonb.each": (
        """SELECT key, value, type, atom FROM jsonb_each(jsonb('[{"a":1},[2],true,"s"]')) ORDER BY key""",
    ),
    "jsonb.tree": (
        f"SELECT {_COLUMNS} FROM jsonb_tree({_TREE}) ORDER BY id",
    ),
    "json.patch.labels": (
        r"""SELECT json_patch('{"a\u0000b":1,"a":2}','{"a":3}'),
                   json_patch('{"a":1}','{"a\u0000b":2}')""",
    ),
    "jsonb.patch.order": (
        r"""SELECT json(jsonb_patch(jsonb('{"x":1,"y":2}'),jsonb('{"x\u0000shadow":null,"x":7}')))""",
    ),
    "jsonb.patch.walk": (
        """SELECT key,type,value,id,parent,fullkey,path
           FROM jsonb_tree(jsonb_patch(jsonb_object('x',jsonb('[1]'),'keep',2),
                                       jsonb_object('x'||char(0)||'old',null,'x',jsonb('[9]'))),'$.x')
           ORDER BY id""",
    ),
    "json.json5.comments": (
        """SELECT json_valid('// note'||char(8232)||'[1]',2), json_error_position('// note'||char(8232)||'[1]'),
                  json_valid('1//'||char(8233)||'2',2), json_error_position('1//'||char(8233)||'2')""",
    ),
    "jsonb.json5.comments": (
        """SELECT jsonb_extract(jsonb('[1, // gap'||char(8233)||'2]'),'$[#-1]')""",
    ),
    "jsonb.edit.offsets": (
        """SELECT key,id,parent,fullkey,value
           FROM jsonb_tree(jsonb_set('[1,2,3]','$',jsonb('[4,5]'),'$[0]',9)) ORDER BY id""",
    ),
    "jsonb.edit.nested": (
        """SELECT jsonb_extract(jsonb_set('{"a":[1,2,3]}','$.a',jsonb('[4,5]'),'$.a[0]',9),'$.a'),
                  jsonb_set('[1,2,3]','$',jsonb('[4,5]'),'$[#]',6)""",
    ),
    "jsonb.patch.binary_keys": (
        # The first key contains a literal NUL in a JSONB raw text field. An escaped key uses decoded comparison.
        r"""SELECT json_patch(x'6c3a6100621331','{"a":2}'),
                   json_patch(x'6c3a6100621331','{"\u0061":2}'),
                   json_patch('{"a":1}',x'6c3a6100621332'),
                   json_patch('{"\u0061":1}',x'6c3a6100621332')""",
    ),
    "jsonb.path.binary_keys": (
        r"""SELECT json_extract(x'6c3a6100621331','$.a'), json_extract(x'6c3a6100621331','$."\u0061"'),
                   jsonb_set(x'6c3a6100621331','$."\u0061"',4), jsonb_remove(x'6c3a6100621331','$."a\u0000z"')""",
    ),
    "json.patch.sequence": (
        r"""SELECT json_patch('{"a":1,"b":2,"a":3}','{"a\u0000old":null,"\u0061":4}'),
                   json_patch('{"\u0000x":1,"b":2}','{"":null,"\u0000y":3}')""",
    ),
    "jsonb.edit.headers": (
        # Each blob holds [1,2]. The wider length fields change id and parent offsets even for identical JSON.
        *(f"""SELECT jsonb_set(x'{head}13311332','$[1]',9), jsonb_set(x'{head}13311332','$[1]',123),
                     jsonb_remove(x'{head}13311332','$[0]')""" for head in
          ("4b", "cb04", "db0004", "eb00000004", "fb0000000000000004")),
    ),
    "jsonb.patch.headers": (
        # The object {"a":1} has a two-byte payload length. Compare equal-size and resizing patches.
        """SELECT jsonb_patch(x'dc000417611331','{"a":2}'), jsonb_patch(x'dc000417611331','{"a":20}'),
                  jsonb_patch(x'dc000417611331','{"a":null,"a":2}')""",
    ),
    "jsonb.edit.tree": (
        # Growing one integer from 1 to 123 can shrink the inner header by exactly the same number of bytes.
        """SELECT jsonb_set(x'db0007db000413311332','$[0][0]',123)""",
        """SELECT key,type,id,parent,fullkey,value
           FROM jsonb_tree(jsonb_set(x'db0007db000413311332','$[0][0]',7)) ORDER BY id""",
    ),
}

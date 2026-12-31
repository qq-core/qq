"""Package lock effects come from the SDK declarations selected by this compiler."""
import json
import shutil
from pathlib import Path

import pkg_sdk_ownership
from pkg_workspace_cases import expect, no_locks, output

_CLIENT = "import std/http_tls\n"
_FACTORY = _CLIENT + "_make(): http_tls.client()\n"
_ENTRY = _FACTORY + "struct Entry<T>: item T\n"
_CLOSED = _ENTRY + "Entry<T>.close() {}\n"
_BOX = _CLIENT + "struct Leaf<V>: value V\nstruct Boxed<T>: leaf Leaf<T>\n"
_PACK = _FACTORY + "_pack():\n c=_make()\n box.new(c)\n"
_MAYBE = _CLIENT + "_maybe() ?http_tls.Client: http_tls.client()\n"
_ITEM = _CLIENT + "enum Item: Ready(http_tls.Client),Empty\n"
_ID = _FACTORY + "_id<T>(x T) T: x\n"
_METHODS = (_FACTORY + "struct S: i uint\nstruct R: i uint\n"
            "S.recv<T>(x T) T: x\nR.recv<T>(x T): _=&x\n")
_TOML = "import std/toml\n"
_HTTP = "import std/http as wire\nimport std/str as text\n"
_HTTP_LOCAL = _HTTP + "_f()!badhttp|limit:\n b=text.buf_new()\n"
_DECODE = "import std/serde_map\nimport std/owned_map\nimport std/serde\n"
_ROW = _DECODE + "struct Row: x uint\n"
_OUTER = _ROW + "struct Outer: row Row\n"
_PAR = _CLIENT + "import std/par\n"
_ASYNC = _CLIENT + "import std/async\n"
_SLOT = _CLIENT + "_f(s *mem.Uninit<http_tls.Client>): "
_LOCK = _PAR + "_f(l *par.Locked<?http_tls.Client>): "
_SHARED = _PAR + "_f(h *par.Shared<http_tls.Client>): "
_CASES = (
    ("guard_store", _PAR + "_f(g *par.LockGuard<?http_tls.Client>): g.set(none)", "io"),
    ("guard_end", _PAR + "_f(g par.LockGuard<http_tls.Client>): _=&g", "sync"),
    ("guard_borrow", _PAR + "_f(l *par.Locked<http_tls.Client>): _=l.lock()", "sync"),
    ("swap_drop", _LOCK + "_=l.swap(none)", "io sync"),
    ("swap_move", _LOCK + "l.swap(none)", "sync"),
    ("swap_slots", _CLIENT + "_f(v *Vec<http_tls.Client>): v.swap(0,1)", "pure"),
    ("runtime_cancel", _ASYNC + "_f(r *async.Runtime<http_tls.Client>,id async.TaskId): r.cancel(id)", "io"),
    ("runtime_scalar", "import std/async\n_f(r *async.Runtime<uint>,id async.TaskId): r.cancel(id)", "pure"),
    ("turn_cancel", _ASYNC + "_f(t *async.Turn<http_tls.Client>,id async.TaskId): t.cancel(id)", "io"),
    ("oneshot_cancel", _PAR + "_f(h *par.OneShot<http_tls.Client>): h.cancel()", "sync"),
    ("slot_drop", _SLOT + "s.drop_in_place()", "io mem"),
    ("slot_take", _SLOT + "s.take()", "mem"),
    ("slot_discard", _SLOT + "_=s.take()", "io mem"),
    ("slot_end", _CLIENT + "_f(s mem.Uninit<http_tls.Client>): _=&s", "pure"),
    ("clone_move", _SHARED + "\n c=h.clone()\n c", "sync"),
    ("clone_borrow", _SHARED + "_=h.as_ref()", "pure"),
    ("clone_field", _PAR + "struct Holder<T>: h par.Shared<T>\n"
     "_f(v *Holder<http_tls.Client>): _=v.h.clone()", "io sync"),
    ("clone_shadow", _CLIENT + "struct Shared<T>: p *T\nShared<T>.clone() *T: p\n"
     "_f(v *Shared<http_tls.Client>): _=v.clone()", "pure"),
    ("copy_scalar", "import std/collections\nimport std/owned_map\n"
     "_f(d *collections.Deque<uint>,m *map.Map<uint,uint>,s *owned_map.OwnedStrMap<uint>):\n"
     " _=d.to_vec()\n _=m.clone()\n _=s.clone()", "pure"),
    *((f"handle_{name.lower()}_{op}", _CLIENT + f"import std/{mod}\n"
       f"_f(h *{mod}.{name}<http_tls.Client>): _=h.{op}()", "io sync")
      for mod, name, op in (
          ("par", "Shared", "clone"), ("par", "SharedLock", "clone"),
          ("par", "RwLock", "clone"), ("par", "RwLock", "read"), ("par", "RwLock", "write"),
          ("par", "OneShot", "clone"), ("channel", "Sender", "clone"), ("channel", "Receiver", "clone"),
      )),
    ("callback", "apply(f Fn() uint uses io net) uint uses ..f: f()", "io net"),
    ("scoped", "apply(f Fn() uint) uint uses ..f: f()", "pure"),
    ("fixed", "apply(f Fn() uint uses io) uint uses sync ..f: f()", "io sync"),
    ("compare", "import std/sort\n_find(a const []uint): _=sort.bsearch_by(a,|v| 0)", "pure"),
    ("compare_io", "import std/sort\n_compare(v const *uint) int uses io:\n puts(\"compare\")\n 0\n"
     "_find(a const []uint): _=sort.bsearch_by(a,_compare)", "io"),
    ("client", "import std/http_tls as h\n_close(c *h.Client): c.close()", "io"),
    ("stream", "import std/tls_io: Stream\n_close(s *Stream): s.close()", "io"),
    ("reader", "import std/ws_io\nimport std/tls_net\n"
     "_ready(r *ws_io.Reader, c *tls_net.TlsStream) bool!net: r.tls_read_ready(c)?", "net"),
    ("session", 'import std/ws_session\n_send(s *ws_session.Session): s.send_text("hi") !_: {}', "io"),
    ("signal", "import std/signal: take\n_value() int:\n f=take\n f()", "io sync"),
    ("channel", "import std/channel.*\n_recv(r *Receiver<uint>) ?uint: r.try_recv()", "sync"),
    ("cleanup", "import std/http_tls\n_idle(use c http_tls.Client) uint: c.idle()", "io"),
    ("local", _CLIENT + "_f():\n use c=http_tls.client()\n _=c.idle()", "io"),
    ("drop", "import std/http_tls\n_idle(c http_tls.Client) uint: c.idle()", "io"),
    ("factory", 'import std/http_tls\n_read() uint:\n make=http_tls.client\n c=make("")\n c.idle()', "io"),
    ("inferred", _CLIENT + "_make(): http_tls.client()", "pure"),
    ("alias", _CLIENT + "_make():\n c=http_tls.client()\n d=c\n d", "pure"),
    ("discard", _CLIENT + "_drop() void: http_tls.client()", "io"),
    ("one_side", _CLIENT + "_drop(b bool): if b: http_tls.client()", "io"),
    ("both", _CLIENT + "_make(b bool): if b: http_tls.client() else: http_tls.client()", "pure"),
    ("discard_result", _FACTORY + "_drop(): _=_make()", "io"),
    ("forward_result", _FACTORY + "_forward(): _make()", "pure"),
    ("indirect", _FACTORY + "_drop():\n make=_make\n c=make()\n _=0", "io"),
    ("borrow_temp", _FACTORY + "_read() uint: _make().idle()", "io"),
    ("mixed_types", "import std/context\n" + _BOX +
     "struct Pair: a Boxed<context.Context>, b Boxed<http_tls.Client>\n_f(x Pair): _=&x", "io sync"),
    ("nested_view", _BOX + "_f(x Boxed<*http_tls.Client>): _=&x", "pure"),
    ("returned", "import std/http_tls\n_make() http_tls.Client:\n c=http_tls.client()\n c", "pure"),
    ("pass", "import std/http_tls\n_pass(c http_tls.Client) http_tls.Client:\n _=c.idle()\n c", "pure"),
    ("branch", "import std/http_tls\n_select(c http_tls.Client,x bool) http_tls.Client:\n"
     " if x: return http_tls.client()\n c", "io"),
    ("borrow", "import std/http_tls\n_get(c *http_tls.Client) *http_tls.Client: c\n"
     "_f(c *http_tls.Client) uint: _get(c).idle()", "pure"),
    ("nested", "import std/http_tls\nstruct Group<T>: first Vec<T>\n"
     "_f(w Group<http_tls.Client>): _=w.first.len", "io"),
    ("field", "import std/context\n_f(c context.Context): _=c.deadline()", "sync"),
    ("view", "import std/context\n_f(c const *context.Context): _=c.deadline()", "pure"),
    ("elements", "import std/http_tls\n_f(cs vec.Vec<http_tls.Client>): _=cs.len", "io"),
    ("box", _CLIENT + "_f(v box.Box<http_tls.Client>): _=&v", "io"),
    ("cell", _CLIENT + "_f(v cell.Cell<http_tls.Client>): _=&v", "io"),
    ("owned_map", _CLIENT + "_f(v owned_map.OwnedStrMap<http_tls.Client>): _=&v", "io"),
    ("chan", _CLIENT + "_f(v sync.Chan<http_tls.Client>): _=&v", "io sync"),
    ("boxed_view", _CLIENT + "_f(v box.Box<*http_tls.Client>): _=&v", "pure"),
    ("callback_literal", _ENTRY + "_f(cb Fn(Entry<http_tls.Client>)): cb(.{item=_make()})", "io"),
    *((f"callback_{name}_{ty.partition('<')[0]}", _ENTRY + f"_f<{name}>(cb Fn({ty})): cb({name}{{item=_make()}})\n"
       "_run(cb Fn(Entry<http_tls.Client>)): _f<Entry<http_tls.Client>>(cb)", "io")
      for name, ty in (("Entry", "Entry<http_tls.Client>"), ("V", "Entry<http_tls.Client>"), ("V", "V"))),
    ("callback_tuple", _ENTRY + "_f(cb Fn((Entry<http_tls.Client>,uint))): cb((.{_make()},0))", "io"),
    ("custom_close", _CLOSED + "_f(cb Fn(Entry<http_tls.Client>)):\n"
     " e Entry<http_tls.Client> = .{_make()}\n cb(.{_make()})", "pure"),
    ("replace_drop", _CLIENT + "_f(p *?http_tls.Client): _=mem.replace(p,none)", "io"),
    ("replace_field", _CLIENT + "import std/mem as m\nstruct S: c ?http_tls.Client\n"
     "_f(p *S): _=m.replace(val=none,dst=&p.c)", "io"),
    ("replace_return", _CLIENT + "_f(p *?http_tls.Client): mem.replace(p,none)", "pure"),
    ("custom_named", _CLOSED + "_keep(n uint,e Entry<http_tls.Client>): _=&e\n_f(): _keep(e=.{_make()},n=0)", "pure"),
    ("custom_array", _CLOSED + "_f(cb Fn([1]Entry<http_tls.Client>)): cb([.{_make()}])", "pure"),
    ("borrow_clear", _CLIENT + "_f(v *Vec<http_tls.Client>): v.clear()", "io"),
    ("borrow_set", _CLIENT + "_f(v *box.Box<?http_tls.Client>): v.set(none)", "io"),
    ("borrow_truncate", _CLIENT + "import std/vec as store\n"
     "_f(v *store.Vec<http_tls.Client>):\n a=v\n a.truncate(1)", "io"),
    ("borrow_map", _CLIENT + "_f(m *map.Map<uint,http_tls.Client>): _=m.remove(0)", "io"),
    ("borrow_field", _CLIENT + "struct Page<T>: items Vec<T>\n"
     "_f(p *Page<http_tls.Client>): p.items.clear()", "io"),
    ("borrow_parameter", _CLIENT + "_clear<T>(v *Vec<T>): v.clear()\n"
     "_f(p *Vec<http_tls.Client>): _clear(p)", "io"),
    ("borrow_pop", "import std/context\n_f(v *Vec<context.Context>): _=v.pop()", "sync"),
    ("move_pop", _CLIENT + "_f(v *Vec<http_tls.Client>): v.pop()", "pure"),
    ("borrow_view", _CLIENT + "_f(v *Vec<*http_tls.Client>): v.clear()", "pure"),
    ("borrow_read", _CLIENT + "_f(v *Vec<http_tls.Client>):\n v.reserve(1)\n v.ref(0).idle()", "pure"),
    ("own_name", _CLIENT + "struct Vec<T>: v T\nVec<T>.clear() {}\n"
     "_f(v *Vec<http_tls.Client>): v.clear()", "pure"),
    ("own_factory", _CLIENT + "import std/vec as store\n_f(): _=store.new<box.Box<http_tls.Client>>()", "io"),
    ("ref_factory", _CLIENT + "_f():\n make=vec.new<http_tls.Client>\n _=make()", "io"),
    ("owner_use", _CLIENT + "_f():\n use v=vec.new<http_tls.Client>()\n _=v.len", "io"),
    ("view_factory", _CLIENT + "_f(): _=vec.new<*http_tls.Client>()", "pure"),
    ("local_box", _CLIENT + "struct Box<T>: p *T\n_f(c Box<http_tls.Client>): _=&c", "pure"),
    ("argument", "import std/fs\n_size<T>() uint: T.size\n_f(): _=_size<fs.File>()", "io"),
    ("make_box", _FACTORY + "_box(): box.new(_make())\n_f(): _=_box()", "io"),
    ("return_box", _FACTORY + "_box(): box.new(_make())\n_f(): _box()", "pure"),
    ("array", _FACTORY + "_items(): [_make()]\n_f(): _=_items()", "io"),
    ("tuple", _FACTORY + "_f(): _=(_make(),1)", "io"),
    ("unpack", _FACTORY + "_pair(): (_make(),1)\n_f():\n a,b=_pair()\n b", "io"),
    ("keep", _FACTORY + "_pair(): (_make(),1)\n_f():\n a,b=_pair()\n a", "pure"),
    ("other", _FACTORY + "_pair() (http_tls.Client,http_tls.Client): (_make(),_make())\n_f():\n a,b=_pair()\n a", "io"),
    ("consume", _FACTORY + "_sink<T>(x T): _=&x\n_f(): _sink(x=_make())", "io"),
    ("move", _ID + "_f(): _id(_make())", "pure"),
    ("return_wrapped", _FACTORY + "_pack<T>(x T): box.new(x)\n_f(): _pack(_make())", "pure"),
    ("drop_wrapped", _FACTORY + "_pack<T>(x T): box.new(x)\n_f(): _=_pack(_make())", "io"),
    ("pack_drop", _PACK + "_f(): _=_pack()", "io"),
    ("pack_move", _PACK + "_f(): _pack()", "pure"),
    ("pass_local", _ID + "_f():\n c=_make()\n _id(c)", "pure"),
    ("via_local", _ID + "_f():\n c=_make()\n _=_id(c)", "io"),
    ("indirect_drop", _FACTORY + "_sink<T>(x T): _=&x\n_f():\n f=_sink<http_tls.Client>\n f(_make())", "io"),
    ("indirect_move", _ID + "_f():\n f=_id<http_tls.Client>\n f(_make())", "pure"),
    ("method_drop", _METHODS + "_f(r *R): r.recv(_make())", "io"),
    ("method_move", _METHODS + "_f(s *S): s.recv(_make())", "pure"),
    ("recursive", _FACTORY + "_again<T>(x T) T: _again(x)\n_f(): _=_again(_make())", "io"),
    ("arc", _CLIENT + "_f(x par.ArcBox<http_tls.Client>): _=&x", "io"),
    ("arc_lock", _CLIENT + "_f(x par.ArcLockBox<http_tls.Client>): _=&x", "io sync"),
    ("for_job", _CLIENT + "_f(x par.ForJob<http_tls.Client>): _=&x", "io"),
    ("red_job", _CLIENT + "_f(x par.RedJob<http_tls.Client>): _=&x", "io"),
    ("arc_ptr", _CLIENT + "_f(x par.ArcBox<*http_tls.Client>): _=&x", "pure"),
    ("uninit_job", _CLIENT + "_f(x par.VoidJob<http_tls.Client>): _=&x", "pure"),
    ("compare_temp", _MAYBE + "_f() bool: _maybe()==none", "io"),
    ("compare_bound", _MAYBE + "_f() uint:\n for i..(if none!=_maybe(): 1 else: 0): return i\n 0", "io"),
    ("iter_temp", _FACTORY + "struct It: item http_tls.Client\nIt.next() ?uint: none\n"
     "_f():\n for n in It{_make()}: _=n", "io"),
    ("cast_temp", _FACTORY + "_f(): _=_make() as http_tls.Client", "io"),
    ("cast_move", _FACTORY + "_f(): _make() as http_tls.Client", "pure"),
    ("cast_alias", _CLIENT + "_f(c http_tls.Client):\n v=c as ?http_tls.Client\n v", "pure"),
    ("cast_chain", _FACTORY + "_f():\n a,b=(_make(),0)\n c http_tls.Client=a\n v=c as ?http_tls.Client\n v", "pure"),
    ("cast_bits", _MAYBE + "_f(): _=_maybe() as bool", "mem"),
    ("cast_branch", _CLIENT + "_f(b bool,c http_tls.Client):\n if b: return c as http_tls.Client\n c", "pure"),
    ("cast_other", _FACTORY + "_side(): _make() as http_tls.Client\n_f(): _=_make()", "io"),
    ("cast_guard", _MAYBE + "_f():\n v=_maybe() else return http_tls.client()\n v as http_tls.Client", "pure"),
    ("cast_arg", _FACTORY + "_pass<T>(x T) T: x as T\n_f(): _pass(_make())", "pure"),
    ("if_drop", _MAYBE + "_f() uint: if c=_maybe(): c.idle() else: 0", "io"),
    ("elif_drop", _MAYBE + "_f(b bool) uint: if b: 1 elif c=_maybe(): c.idle() else: 0", "io"),
    ("if_move", _MAYBE + "_f() http_tls.Client: if c=_maybe(): c else: http_tls.client()", "pure"),
    ("while_drop", _MAYBE + "_f() uint:\n while c=_maybe(): return c.idle()\n 0", "io"),
    ("while_move", _MAYBE + "_f() http_tls.Client:\n while c=_maybe(): return c\n http_tls.client()", "pure"),
    ("guard_drop", _MAYBE + "_f() uint:\n c=_maybe() else return 0\n c.idle()", "io"),
    ("guard_move", _MAYBE + "_f() http_tls.Client:\n c=_maybe() else return http_tls.client()\n c", "pure"),
    ("match_drop", _ITEM + "_f(next Fn() Item) uint:\n match next():\n  .Ready(c): c.idle()\n  .Empty: 0", "io"),
    ("match_hidden", _ITEM + "_f(next Fn() Item) uint:\n match next():\n  .Ready: 1\n  .Empty: 0", "io"),
    ("match_move", _ITEM + "_f(next Fn() Item) http_tls.Client:\n match next():\n"
     "  .Ready(c): c\n  .Empty: http_tls.client()", "pure"),
    ("slice_drop", _FACTORY + "_items(): [_make()]\n_f() uint: _items()[..].len", "io"),
    ("slice_view", _CLIENT + "_f(items const []http_tls.Client) uint: items[..].len", "pure"),
    ("zero", _CLIENT + "_f():\n c http_tls.Client\n _=c.idle()", "io"),
    ("zero_valid", _CLIENT + "@zero_valid\nstruct Holder: item http_tls.Client\n_f():\n x Holder\n _=&x", "io"),
    ("zero_move", _CLIENT + "_f():\n c http_tls.Client\n c", "pure"),
    ("lambda_owner", _CLIENT + "_f():\n f=|c http_tls.Client| c.idle()\n _=f", "io"),
    ("lambda_return", _CLIENT + "_f():\n f=|c http_tls.Client| c\n _=f", "pure"),
    ("lambda_file", "import std/fs\n_f():\n f=|c fs.File| 1\n _=f", "io"),
    ("mixed", "import std/http_tls\nimport std/ws_io\n"
     "_read(c *http_tls.Client,r ws_io.Reader):\n _=c.idle()\n use b=r\n _=b.buffered()", "pure"),
    ("seeded", "_f():\n use m=map.str_new()\n _=m.len", "io"),
    ("keyed", "_f():\n use m=map.str_new_keyed(1,2)\n _=m.len", "pure"),
    ("owned_set", "import std/owned_set: with_cap\n_f(): with_cap(8)", "io"),
    ("owned_lookup", 'import std/owned_set\n_f(s *owned_set.OwnedStrSet): s.has("key")', "pure"),
    ("toml", _TOML + "_f(s str)!badtoml|limit: _=toml.parse(s)?", "io"),
    ("toml_paths", _TOML + "_f(s str,o *Vec<toml.TypedKv>,b *Buf)!badtoml: "
     "toml.parse_inline_table_paths(s,o,b)?", "io"),
    ("toml_array", _TOML + "_f(s str,o *Vec<str>,b *Buf)!badtoml: toml.parse_str_array(s,o,b)?", "pure"),
    ("yaml", "import std/yaml\n_f(s str)!bad_yaml: _=yaml.parse(s)?", "io"),
    ("template", "import std/template\n_f(): template.ctx_new()", "io"),
    ("cli", "import std/cli\n_f(a const []str): cli.parse(a,0)", "io"),
    ("cli_strict", 'import std/cli\n_f(a *cli.Args): a.validate_strict("q")', "io"),
    ("cli_validate", 'import std/cli\n_f(a *cli.Args): a.validate("q")', "pure"),
    ("html", "import std/html\n_f(t *html.Tag,i *html.Attrs): t.next_attr(i)", "io"),
    ("html_read", 'import std/html\n_f(t *html.Tag): t.attr("k")', "pure"),
    ("xml", "import std/xml\n_f(i *xml.Scanner)!bad_xml: _=i.next()?", "io"),
    ("xml_new", "import std/xml\n_f(s str): xml.scanner(s)", "pure"),
    ("tar", "import std/tar\n_f(s str)!badtar|unsafe|limit: _=tar.parse_str(s,8,1024)?", "io"),
    ("request", _HTTP + "_f(b Buf)!badhttp|limit: _=wire.parse_req_buf(b,0)?", "io"),
    ("empty_request", _HTTP_LOCAL + " _=wire.parse_req_buf(max_body=0,raw=b)?", "pure"),
    ("typed_request", _HTTP + "_f()!badhttp|limit:\n b Buf=text.buf_new()\n _=wire.parse_req_buf(b,0)?", "pure"),
    ("empty_response", _HTTP + "_f()!badhttp|limit: _=wire.parse_resp_buf(text.buf_with_cap(8),0)?", "pure"),
    ("response_write", _HTTP_LOCAL + ' b.push("test")\n _=wire.parse_resp_buf(max_body=1,raw=b)?', "io"),
    ("request_reassign", _HTTP_LOCAL + ' b=text.buf_from("x")\n _=wire.parse_req_buf(b,64)?', "io"),
    ("loop_request", _HTTP_LOCAL + ' for i..2:\n  _=wire.parse_req_buf(raw=b,max_body=0)?\n'
     '  b=text.buf_from("GET / HTTP/1.1\\r\\nHost: x\\r\\n\\r\\n")', "io"),
    ("typed_loop", _HTTP + '_f()!badhttp|limit:\n b Buf=text.buf_new()\n for i..2:\n'
     '  _=wire.parse_resp_buf(b,0)?\n  b=text.buf_from("HTTP/1.1 204 No Content\\r\\n\\r\\n")', "io"),
    ("request_borrow", _HTTP_LOCAL + ' _g(&b)\n _=wire.parse_req_buf(b,64)?\n_g(b *Buf): b.push("a: b")', "io"),
    ("request_reference", _HTTP + "_f(): wire.parse_req_buf", "io"),
    ("plain_record", _OUTER + "_f(s str)!serde.SerdeErr: _=serde_map.from_json_exact<Outer>(s)?", "pure"),
    ("field_scope", _OUTER + "_f<Row>(s str)!serde.SerdeErr: _=serde_map.from_json<Outer>(s)?", "pure"),
    ("plain_into", _ROW + "_f(s str,d *Row)!serde.SerdeErr: serde_map.from_json_into(dst=d,src=s)?", "pure"),
    ("plain_reference", _ROW + "_f(s str)!serde.SerdeErr:\n decode=serde_map.from_json_partial<Row>\n"
     " _=decode(s)?", "pure"),
    ("generic_into", _ROW + "_f<Row>(s str,d *Row)!serde.SerdeErr: serde_map.from_json_into(s,d)?\n"
     "_a(s str,d *owned_map.OwnedStrMap<uint>)!serde.SerdeErr: _f(s,d)?", "io"),
    ("generic_reference", _ROW + "_f<Row>(s str)!serde.SerdeErr:\n decode=serde_map.from_json<Row>\n _=decode(s)?\n"
     "_a(s str)!serde.SerdeErr: _f<owned_map.OwnedStrMap<uint>>(s)?", "io"),
    ("generic_receiver", _ROW + "struct X<Row>: value Row\n"
     "X.parse(s str)!serde.SerdeErr: _=serde_map.from_json<Row>(s)?", "io"),
    ("map_decode", _DECODE + "struct Row: m owned_map.OwnedStrMap<uint>\n"
     "_f(s str)!serde.SerdeErr: _=serde_map.from_json_exact<Row>(s)?", "io"),
    ("map_into", _DECODE + "_f(s str,m *owned_map.OwnedStrMap<uint>)!serde.SerdeErr: "
     "serde_map.from_json_into(s,m)?", "io"),
    ("map_encode", _DECODE + "_f(m *owned_map.OwnedStrMap<uint>): serde_map.to_json_buf(m)", "pure"),
    ("prelude", "_f(b *Buf,p *byte): b.push_hex_bytes(p,0)", "mem"),
    ("shadow", """import std/http_tls
import std/tls_io
import std/ws_io
import std/ws_session
import std/signal.*
struct Local: value uint
Local.close() {}
take() uint: 7
observe(c const *http_tls.Client, t const *tls_io.Stream, r const *ws_io.Reader,
        s const *ws_session.Session) uint:
 local=Local{value=take()}
 local.close()
 if s.closing(): return take()
 c.idle()+t.buffered()+r.buffered()
""", "pure"),
)


def _project(root, manifest, source, peers=None):
    app, pkg = root / "app", root / "fixture"
    app.mkdir(parents=True)
    pkg.mkdir()
    (app / "qq.toml").write_text(manifest)
    (pkg / "qq.toml").write_text('name="fixture"\nversion="1.0.0"\n')
    for name, body in {"lib": source, **(peers or {})}.items():
        (pkg / (name + ".qq")).write_text(body + "\n")
    return dict(QQ_CACHE=str(root / "cache"), QQ_HOME=str(root / "home"))


def _fixture(qq: Path, root: Path, sdk: Path, source: str, effects: str, peers=None, *, check_source=True):
    app = root / "app"
    manifest = app / "qq.toml"
    original = 'name="app"\n'
    grants = ["mem"] if "mem" in effects.split() else []
    if "@zero_valid" in source or "trust" in effects.split():
        grants.append("trust")
    if grants:
        original += f'[allow-unsafe]\nfixture={json.dumps(grants)}\n'
    settings = _project(root, original, source, peers)
    settings["QQ_STD"] = str(sdk)
    if check_source:
        output(qq, app, settings, "check", str(root / "fixture/lib.qq"))

    def run(*args, code=0):
        return json.loads(output(qq, app, settings, *args, "--json", code=code))

    add = ("add", "fixture=path:../fixture", "--allow-effects")
    if effects != "pure":
        expect(run(*add, "pure", code=1), {"ok": False, "err": f"fixture effect_denied:{effects}"})
        no_locks(app)
        expect(manifest.read_text(), original)
    row, = run(*add, effects.replace(" ", ","))["pkgs"]
    expect(row["uses"], effects)
    expect(run("info", "fixture")["uses"], effects)
    return run, app / "qq.lock"


def _ownership(qq: Path, root: Path, std: Path) -> None:
    cases = (
        ("unbound", _FACTORY + "_sink<T>(x T): _=&x\n_f(): _sink((_make(),0))", "io"),
        ("nested_input", _FACTORY + "_sink<T>(x ((T,uint),uint)): _=&x\n_f(): _sink(((_make(),0),0))", "io"),
        ("unbound_move", _ID + "_f(): _id((_make(),0))", "pure"),
        ("overwrite", _CLIENT + "struct S: c ?http_tls.Client\nS.close() {}\n_f(x S): x.c=none", "io"),
        ("closed_read", _CLIENT + "struct S: c ?http_tls.Client\nS.close() {}\n_f(x S): _=&x.c", "pure"),
        ("inferred_input", _CLIENT + "_run(f Fn(http_tls.Client) uint uses alloc io): _=&f\n"
         "_f(): _run(|c| c.idle())", "alloc io"),
        ("inferred_move", _CLIENT + "_f():\n f Fn(http_tls.Client) http_tls.Client=|c| c\n _=f", "pure"),
        ("inferred_borrow", _CLIENT + "_run(f Fn(*http_tls.Client) uint): _=&f\n"
         "_f(): _run(|c| c.idle())", "pure"),
    )
    for tag, source, effects in cases:
        _fixture(qq, root / tag, std, source, effects)
    relay = {"relay": _CLIENT + "struct Box: c ?http_tls.Client\nBox.close() {}\nslot(p *?http_tls.Client) *?http_tls.Client: p"}
    _fixture(qq, root / "peer_field", std, "_f(b relay.Box): b.c=none", "io", relay)
    _fixture(qq, root / "peer_read", std, "_f(b relay.Box): _=&b.c", "pure", relay)
    slot = _CLIENT + "_f(p *?http_tls.Client): trust { *relay.slot(p)=none }"
    _fixture(qq, root / "peer_slot", std, slot, "io mem trust", relay)
    generic = {"relay": "slot<T>(p *?T) *?T: p"}
    _fixture(qq, root / "peer_generic_slot", std, slot, "io mem trust", generic)
    _fixture(qq, root / "peer_nested_slot", std, slot.replace("slot(p)", "slot(relay.slot(p))"), "io mem trust", generic)
    pair = _CLIENT + "struct Pair<A,B>: a ?A, b ?B\nhold<T,U>(p *Pair<T,U>) *Pair<T,U>: p\nslot<T,U>(p *Pair<U,T>): &p.b"
    for types, mask in (("uint,http_tls.Client", "io mem trust"), ("http_tls.Client,uint", "mem trust")):
        relay = pair + f"\nsame(p *Pair<{types}>) *Pair<{types}>: p"
        body = _CLIENT + f"_f(p *relay.Pair<{types}>): trust {{ *relay.slot(relay.hold(relay.same(p)))=none }}"
        _fixture(qq, root / ("peer_pair_" + types), std, body, mask, {"relay": relay})
        local = pair + f"\n_f(p *Pair<{types}>):\n q=slot(p)\n trust {{ *q=none }}"
        _fixture(qq, root / ("local_pair_" + types), std, local, mask)
        method = pair + f"\nPair<A,B>.slot(): &b\n_f(p *Pair<{types}>):\n q=p.slot()\n trust {{ *q=none }}"
        _fixture(qq, root / ("method_pair_" + types), std, method, mask)
        alias = _CLIENT + "slot<T,U>(p *relay.Pair<U,T>) *?T: &p.b\n"
        alias += f"_f(p *relay.Pair<{types}>):\n q=relay.same(p)\n trust {{ *slot(q)=none }}"
        _fixture(qq, root / ("alias_pair_" + types), std, alias, mask, {"relay": relay})
    for typ, op, mask in (("net.UdpSocket", "receive_buffer_size", "net"), ("http.ReqReader", "try_flush", "io")):
        prefix = "import std/" + typ.split(".")[0] + "\n"
        peers = {"relay": prefix + f"pick(x *{typ}) *{typ}: x"}
        source = prefix + f"_f(x,y *{typ},b bool): _=(if b: relay.pick(x) else: relay.pick(y)).{op}() !_: {{}}"
        _fixture(qq, root / op, std, source, mask, peers)

    # Local calls and separately parsed factories must visit every result arm.
    value = "http_tls.client() as ?http_tls.Client"
    for tag, body in (
        ("coalesce", "none ?? http_tls.client()"),
        ("array", f"[none,{value}]"),
        ("branch", f"if b: none else: {value}"),
        ("match", f"match b {{ true: none, false: {value} }}"),
        ("catch", "_fetch() catch {bad: http_tls.client()}"),
        ("trust", "trust {http_tls.client()}"),
    ):
        prefix = _CLIENT
        if tag == "catch":
            prefix += "_fetch() http_tls.Client!bad: fail bad\n"
        mask = "io mem trust" if tag == "trust" else "io"
        source = prefix + f"_make(b bool): {body}\n_f(): _=_make(true)"
        _fixture(qq, root / ("local_" + tag), std, source, mask)
        relay = {"relay": prefix + f"make(b bool) uses alloc: {body}"}
        _fixture(qq, root / ("peer_" + tag), std, "_f(): _=relay.make(true)", "alloc " + mask, relay)

    _fixture(qq, root / "returned_local", std, _CLIENT +
             "_make():\n v=none ?? http_tls.client()\n v\n_f(): _=_make()", "io")

    # A borrowed receiver can return an owning guard through another file.
    receiver = "*par.RwLock<http_tls.Client>"
    relay = {"relay": _PAR + f"pick(x {receiver}) {receiver}: x"}
    for tag, op, mask in (("drop", "_=", "io sync"), ("keep", "", "sync")):
        code = _PAR + f"_f(x {receiver}): {op}relay.pick(x).read()"
        _fixture(qq, root / ("guard_" + tag), std, code, mask, relay)
        generic = _PAR + "pick<T>(i uint,x *par.RwLock<T>) *par.RwLock<T>: x"
        via = code.replace("pick(x)", "pick(x=x,i=0)")
        _fixture(qq, root / ("generic_guard_" + tag), std, via, mask, {"relay": generic})
        _fixture(qq, root / ("inferred_guard_" + tag), std, code, mask, {"relay": _PAR + "pick<T>(x *par.RwLock<T>): x"})
        identity = "pick<T>(x T) T: x"
        _fixture(qq, root / ("identity_guard_" + tag), std, code, mask, {"relay": identity})
        nested = code.replace("pick(x)", "pick(inner.pick(x))")
        _fixture(qq, root / ("nested_guard_" + tag), std, nested, mask,
                 {"relay": "pub import inner: pick", "inner": identity})

    # Calling through a public import and returning a generic wrapper transfer the same input.
    wrapper = {"inner": "pub import std/box: new",
               "relay": "new<T>(x T) box.Box<T> uses alloc:\n y=x\n inner.new(y)"}
    for tag, op, mask in (("move", "", "alloc"), ("drop", "_=", "alloc io")):
        _fixture(qq, root / ("wrapper_" + tag), std, _FACTORY + f"_f(): {op}relay.new(_make())", mask, wrapper)
    _fixture(qq, root / "consumer", std, _FACTORY + "_f(): relay.new(_make())", "io", {"relay": "new<T>(x T) uint: 0"})
    _fixture(qq, root / "public", std, "_f(): _=relay.make()", "alloc io",
             {"inner": "pub import std/box: new", "relay": _CLIENT + "make() uses alloc: inner.new(http_tls.client())"})


def _missing_sdk(qq: Path, root: Path) -> None:
    if qq.stem == "qqc":
        return
    tool = root / "one/two/bin" / qq.name
    tool.parent.mkdir(parents=True)
    shutil.copy(qq, tool)
    app = root / "app"
    original = 'name="app"\n'
    settings = _project(root, original, "_f() int: signal.take()")
    result = output(tool, app, settings, "add", "fixture=path:../fixture", "--json", code=1)
    expect(json.loads(result), {"ok": False, "err": "std_audit:missing_std_dir"})
    expect((app / "qq.toml").read_text(), original)
    no_locks(app)


def check(qq: Path, root: Path, std: Path) -> None:
    _missing_sdk(qq, root / "missing")
    _ownership(qq, root / "ownership", std)
    for name, source, effects in _CASES:
        _fixture(qq, root / name, std, source, effects)
    take = "_sample() int: signal.take()"
    _fixture(qq, root / "implicit", std, take, "io sync")
    _fixture(qq, root / "peer", std, take, "pure", {"signal": "take() int: 1"})
    _fixture(qq, root / "forward", std, "_sample() int: relay.take()", "io sync",
             {"relay": "pub import std/signal: take"})
    factory = "_make(): relay.client()\n_side(): _make() as relay.Client\n_drop(): _=_make()"
    _fixture(qq, root / "relay_owner", std, factory, "io",
             {"relay": "pub import std/http_tls: Client, client"})
    _fixture(qq, root / "relay_plain", std, factory, "pure",
             {"relay": "struct Client: n uint\nclient() Client: Client{0}"})
    relay = {"relay": _CLIENT + "make() http_tls.Client uses alloc: http_tls.client()"}
    _fixture(qq, root / "relay_drop", std, "_f(): _=relay.make()", "alloc io", relay)
    _fixture(qq, root / "relay_return", std, "_f(): relay.make()", "alloc", relay)
    chain = {"relay": "import other as source\nmake() uses alloc: source.build()",
             "other": "import std/http_tls.*\nbuild() uses alloc: client()"}
    _fixture(qq, root / "relay_chain", std, "_f():\n f=relay.make\n _=f()", "alloc io", chain)
    _fixture(qq, root / "boxed_peer", std, "_f(): _=relay.make()", "alloc io",
             {"relay": _CLIENT + "make() uses alloc: box.new(http_tls.client())"})

    pair = _CLIENT + "struct Pair<A,B>: left Vec<A>,right Vec<B>\n"
    for field, effects in (("left", "pure"), ("right", "io")):
        source = pair + f"Pair<A,B>.reset(): {field}.clear()\n_f(p *Pair<uint,http_tls.Client>): p.reset()"
        _fixture(qq, root / ("pair_" + field), std, source, effects)
        helper = pair + "_clear<T>(x *Vec<T>): x.clear()\n"
        source = helper + f"_f(p *Pair<uint,http_tls.Client>): _clear(&p.{field})"
        _fixture(qq, root / ("helper_" + field), std, source, effects)

    use_buf = "import helper.*\n_f(b *Buf,p *byte): b.push_hex_bytes(p,0)"
    _fixture(qq, root / "unrelated", std, use_buf, "mem", {"helper": "struct Row: n uint"})
    _fixture(qq, root / "custom", std, use_buf, "pure",
             {"helper": "struct Buf: x uint\nBuf.push_hex_bytes(p *byte,n uint): _=n"})
    scoped = "import std/http_tls\n_f(v vec.Vec<http_tls.Client>): _=v.len"
    _fixture(qq, root / "local_vec", std, scoped, "pure", {"vec": "struct Vec<T>: len uint"})

    pkg_sdk_ownership.check(qq, root / "selected", std, _fixture)
    sdk = root / "sdk"
    sdk.mkdir()
    (sdk / "ticket.qq").write_text("""struct Ticket: id uint
new() Ticket: Ticket{9}
Ticket.close() uses io: _=id
Ticket.read() uint uses net: id
""")
    (sdk / "bundle.qq").write_text("""struct Pair<A,B>: x A,y *B
struct Bag<T>: value Pair<T,uint>
choose<A,B>() ?Pair<B,A>: none
struct Owned: v Bag<ticket.Ticket>
struct Borrowed: v Pair<uint,ticket.Ticket>
make() ticket.Ticket: ticket.new()
""")
    for name, effects in (("Owned", "io"), ("Borrowed", "pure")):
        _fixture(qq, root / name, sdk, f"import std/bundle\n_f(v bundle.{name}): _=&v", effects)
    for name, args, effects in (("first", "ticket.Ticket,uint", "pure"), ("second", "uint,ticket.Ticket", "io")):
        source = f"import std/ticket\nimport std/bundle\n_f(): _=bundle.choose<{args}>()"
        _fixture(qq, root / name, sdk, source, effects)
    (sdk / "wild.qq").write_text("import std/ticket.*\nmake() Ticket: new()\nstruct Owned: value Ticket\n")
    _fixture(qq, root / "wild_field", sdk, "import std/wild\n_f(v wild.Owned): _=&v", "io")
    for module, tag in (("bundle", "implicit_result"), ("wild", "wild_result")):
        _fixture(qq, root / tag, sdk, f"import std/{module}\n_f(): {module}.make().read()", "io net")
    _fixture(qq, root / "peer_method", sdk, "_f(): relay.make().read()", "io net",
             {"relay": "import std/ticket.*\nmake(): new()"})
    _fixture(qq, root / "peer_borrow", sdk, "import std/ticket\n_f(v *ticket.Ticket): relay.ref(v).read()", "net",
             {"relay": "import std/ticket\nref(v *ticket.Ticket) *ticket.Ticket: v"})

    (sdk / "view.qq").write_text("pub import std/choice: Reader, Writer\n")
    lib = sdk / "choice.qq"
    body = """struct Reader: value uint
struct Writer: value uint
Reader.poll(n uint=0) uint uses sync: value+n
Writer.poll(n uint=0) uint uses io: value+n
"""
    lib.write_text(body)
    source = "import std/view\n_read(r *view.Reader) uint: r.poll()"
    run, lock = _fixture(qq, root / "drift", sdk, source, "sync")
    before = lock.read_bytes()
    lib.write_text(body.replace("uses sync", "uses net"))
    for args in (("list",), ("info", "fixture"), ("pkg-verify",), ("sync", "--locked")):
        expect(run(*args, code=1), {"ok": False, "err": "lock_effects_mismatch:fixture=net"})
        expect(lock.read_bytes(), before)
    for effect in ("absent", "..missing"):
        lib.write_text(body.replace("uses sync", "uses " + effect))
        expect(run("list", code=1), {"ok": False, "err": "unknown_eff:" + effect})
    lib.unlink()
    expect(run("list", code=1), {"ok": False, "err": "std_audit:choice"})
    expect(lock.read_bytes(), before)
    (sdk / "view.qq").write_text("pub import std/more/choice: Reader, Writer\n")
    expect(run("list", code=1), {"ok": False, "err": "std_audit:more/choice"})
    expect(lock.read_bytes(), before)

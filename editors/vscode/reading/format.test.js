const assert = require('node:assert/strict')

module.exports = function checkFormats(read, preview, style) {
  const source = String.raw`import std/str
_signed(n int) str.Buf uses alloc:
 f"{n:x}|{n:04X}|{n:b}|{n:o}|{n:04d}"
_named(format,fmt,fmt1 uint) str.Buf uses alloc:
 f"π:{format:03}:{fmt:04}:{fmt1:x}"
_bytes(c byte) str.Buf uses alloc: f"{c:c} \xff %"
_packet(body bytes,pad []byte,n int) str.Buf uses alloc:
 f"{body}{pad}/{n:c}\xff{n}"
struct Packet: chunk const []byte, caption str
_packet_body(raw bytes) bytes: raw
_byte_results(raw bytes, packet Packet) str.Buf uses alloc:
 f"π{_packet_body(raw)}|{packet.chunk}|{packet.caption}"
struct Wrapped<bytes>: payload bytes
_identity<bytes>(data bytes) bytes: data
_string_results(box Wrapped<str>, label str) str.Buf uses alloc:
 f"{box.payload}:{_identity(label)}"
_letter(n int) str.Buf uses alloc: f"{n:c}"
_generic<bytes>(label bytes) str.Buf uses alloc: f"note={label}"
_adjacent(hi,lo byte) str.Buf uses alloc: f"{hi:c}{lo:c}"
_ascii(code uint) str.Buf uses alloc: f"{65:c}{code & 127:c}"
_span(data []byte) str.Buf uses alloc:
 tail=data[1..]
 rest=tail
 tag=['a','b']
 f"π{data[..]}{rest}{tag[..]}"
_shadow(data []u8) str.Buf uses alloc:
 a=data[1..]
 if data.len>1:
  data str="text"
  return f"{data}:{a}"
 f""
_other(data str,pad []byte) str.Buf uses alloc:
 a=data[1..]
 if data.len>1:
  data []byte=pad
  return f"{data}:{a}"
 f""
_ok(active bool) str.Buf!empty uses alloc:
 if !active: fail empty
 f"{{work}} {active}"
_plain(value uint) str.Buf uses alloc:
 f"{value:04x} {value:04} {value:d}"
`
  for (const eol of ['\n', '\r\n']) {
    checkProjection(source.replaceAll('\n', eol), read, preview, style)
    checkBooleanResults(read, preview, style, eol)
    checkIndexedSlots(read, preview, style, eol)
    if (style !== 2) checkSignedConstants(read, preview, style, eol)
    checkWideLiterals(read, preview, style, eol)
  }
}

function checkProjection(source, read, preview, style) {
  const { sites, ...view } = read(source, style)
  const { text, lines } = view
  assert.ok(!view.paused && !view.mixed, text)
  assert.equal(lines.length, text.split('\n').length)
  assert.equal(preview(source, style).text, text)
  assert.deepEqual(preview(source, style).lines, lines)
  for (const arg of [
    'n:04X', 'format:03', 'fmt:04', 'fmt1:x', 'c:c', 'body}', 'pad}', 'n:c',
    'active}', 'value:04x', 'hi:c', 'lo:c', 'code & 127', 'data[..]', 'rest}', 'label}',
    '_packet_body(raw)', 'raw)}', 'packet.chunk', 'chunk}', 'caption}', 'payload}', '_identity(label)'
  ]) {
    const start = source.indexOf(arg)
    const site = sites.find(s => s.symbol && s.start === start)
    assert.ok(site, arg)
    assert.equal(text.slice(site.at, site.at + site.value.length), site.value)
    assert.equal(lines[text.slice(0, site.at).split('\n').length - 1], source.slice(0, start).split('\n').length)
  }
  assert.ok(!sites.some(s => ['x', '04X', 'π', 'work'].includes(s.value)))
  if (style === 1) {
    assert.match(text, /\{n & 0xffffffffffffffff:04X\}/)
    assert.match(text, /\{n:04d\}/)
    assert.match(text, /\{value:04x\}/)
    assert.ok(text.includes(String.raw`(bytes([c]) + b" \xff %")`), text)
    assert.ok(text.includes(String.raw`bytes(body) + bytes(pad) + b"/" + bytes([n & 255]) + b"\xff" + f"{n}".encode()`), text)
    assert.ok(text.includes('bytes(_packet_body(raw)) + b"|" + bytes(packet.chunk) + b"|" + f"{packet.caption}".encode()'), text)
    assert.ok(text.includes('return f"{box.payload}:{_identity(label)}"'), text)
    assert.ok(text.includes('return f"note={label}"'), text)
    assert.ok(text.includes('(bytes([n & 255]))'), text)
    assert.ok(text.includes('(bytes([hi]) + bytes([lo]))'), text)
    assert.ok(text.includes('f"{65 & 255:c}{(code & 127) & 255:c}"'), text)
    assert.ok(text.includes('bytes(data[:]) + bytes(rest) + bytes(tag[:])'), text)
    assert.ok(text.includes('b":" + bytes(a)'), text)
    assert.ok(text.includes('b":" + f"{a}".encode()'), text)
    assert.match(text, /'true' if active else 'false'/)
  } else if (style === 2) {
    assert.ok(text.includes('new Uint8Array([c, 0x20, 0xff, 0x20, 0x25])'), text)
    assert.ok(text.includes('...body, ...pad, 0x2f, n & 255, 0xff, ...new TextEncoder().encode(`${n}`)'), text)
    assert.ok(text.includes('..._packet_body(raw), 0x7c, ...packet.chunk, 0x7c, ...new TextEncoder().encode(`${packet.caption}`)'), text)
    assert.ok(text.includes('return `${box.payload}:${_identity(label)}`'), text)
    assert.ok(text.includes('return `note=${label}`'), text)
    assert.ok(text.includes('new Uint8Array([n & 255])'), text)
    assert.ok(text.includes('new Uint8Array([hi, lo])'), text)
    assert.ok(text.includes('String.fromCharCode((code & 127) & 255)'), text)
    assert.ok(text.includes('...view(data), ...rest, ...view(tag)'), text)
    assert.ok(text.includes('0x3a, ...a]'), text)
    assert.ok(text.includes('0x3a, ...new TextEncoder().encode(`${a}`)'), text)
    assert.match(text, /\$\{qq\.format\(format, "03"\)\}/)
    assert.match(text, /\$\{format\(n, "04X"\)\}/)
  } else {
    assert.match(text, /^import "errors"\nimport fmt2 "fmt"\n/)
    assert.match(text, /fmt2\.Sprintf\("%x\|%04X\|%b\|%o\|%04d", uint64\(n\), uint64\(n\), uint64\(n\), uint64\(n\), n\)/)
    assert.match(text, /fmt2\.Sprintf\("%s \\xff %%", \[\]byte\{c\}\)/)
    assert.match(text, /fmt2\.Sprintf\("%04x %04d %d", value, value, value\)/)
    assert.ok(text.includes(String.raw`"%s%s/%s\xff%v", body, pad, []byte{byte(n)}, n`), text)
    assert.ok(text.includes('fmt2.Sprintf("π%s|%s|%v", _packet_body(raw), packet.chunk, packet.caption)'), text)
    assert.ok(text.includes('fmt2.Sprintf("%v:%v", box.payload, _identity(label))'), text)
    assert.ok(text.includes('fmt2.Sprintf("note=%v", label)'), text)
    assert.ok(text.includes('fmt2.Sprintf("π%s%s%s", data[:], rest, tag[:])'), text)
    assert.ok(text.includes('fmt2.Sprintf("%v:%s", data, a)'), text)
    assert.ok(text.includes('fmt2.Sprintf("%s:%v", data, a)'), text)
    assert.ok(!sites.some(s => s.value === 'fmt2'))
    const raw = read('_next() uint!read: 1\nf(n uint) bool!read:\n _=f"{n}"\n 0<_next()?<3\n', style)
    assert.ok(raw.mixed, raw.text)
    assert.doesNotMatch(raw.text, /import "fmt"/)
  }
}

function checkBooleanResults(read, preview, style, eol) {
  const slots = Array(40).fill('{_ready(yes)}').join('|')
  const source = String.raw`struct State: active bool, label str
_ready(flag bool) bool: flag
_status(s const *State, yes bool) Buf uses alloc: f"π{s.active}|{_ready(yes)}|{s.label}"
_binary(s State) Buf uses alloc: f"\xff{_ready(s.active)}"
_shadow(_ready fn(uint) uint) Buf uses alloc: f"{_ready(12)}"
_generic<bool>(value bool, s State) Buf uses alloc: f"generic={value}:{s.active}:{_ready(s.active)}"
struct Other: active uint
_identity<State>(value State) State: value
_scalar<bool>(value bool) bool: value
State._inferred() Buf uses alloc:
 other=_identity<Other>(Other{7})
 n=_scalar<uint>(8)
 f"{other.active}:{n}"
State._is_active() bool: active
Other._is_active() uint: active
_method_shadow<State>(value State) Buf uses alloc: f"{value._is_active()}"
_method(s State) Buf uses alloc: f"{s._is_active()}"
_keep<T>(flag bool, _unused T) bool: flag
State._proven() Buf uses alloc:
 answer=self._is_active()
 generic=_keep(false, 11)
 typed State=_identity<State>(State{true, "ok"})
 f"{answer}:{generic}:{typed.active}"
_later() bool: true
State._shadow_later() Buf uses alloc:
 ready=_later()
 if active:
  _later fn() uint=|| 7
  return f"{ready}:{_later()}"
 f""
_wide(yes bool) Buf uses alloc: f"${slots}"
`.replaceAll('\n', eol)
  const { sites, ...view } = read(source, style)
  const { text, lines } = view
  assert.ok(!view.paused && !view.mixed, text)
  assert.deepEqual(preview(source, style), view)
  const offset = source.indexOf('π{') + 'π{'.length
  for (const [marker, name] of [
    ['s.active}', 's'], ['active}', 'active'], ['_ready(yes)', '_ready'], ['yes)}', 'yes'],
    ['s.label}', 's'], ['label}', 'label'], ['_ready(s.active)', '_ready'], ['active)}', 'active']
  ]) {
    const start = source.indexOf(marker, offset)
    const links = sites.filter(site => site.symbol && site.start === start)
    assert.equal(links.length, 1, marker)
    const { at, value } = links[0]
    assert.equal(value, name, marker)
    assert.equal(text.slice(at, at + value.length), value)
    assert.equal(lines[text.slice(0, at).split('\n').length - 1], source.slice(0, start).split('\n').length)
  }
  if (style === 1) {
    for (const part of text.matchAll(/'true' if | else 'false'/g)) {
      assert.ok(sites.every(site => site.at >= part.index + part[0].length || site.at + site.value.length <= part.index))
    }
    assert.ok(text.includes(`f"${Array(40).fill("{'true' if _ready(yes) else 'false'}").join('|')}"`), text)
    assert.ok(text.includes(`f"π{'true' if s.active else 'false'}|{'true' if _ready(yes) else 'false'}|{s.label}"`), text)
    assert.ok(text.includes(String.raw`b"\xff" + f"{'true' if _ready(s.active) else 'false'}".encode()`), text)
    assert.ok(text.includes('f"{_ready(12)}"'), text)
    assert.ok(text.includes('f"{value._is_active()}"'), text)
    assert.ok(text.includes(`f"{'true' if s._is_active() else 'false'}"`), text)
    assert.ok(text.includes(`f"generic={value}:{'true' if s.active else 'false'}:{'true' if _ready(s.active) else 'false'}"`), text)
    assert.ok(text.includes('f"{other.active}:{n}"'), text)
    assert.ok(text.includes(`f"{'true' if ready else 'false'}:{_later()}"`), text)
    assert.ok(text.includes(`f"{'true' if answer else 'false'}:{'true' if generic else 'false'}:{'true' if typed.active else 'false'}"`), text)
  } else if (style === 2) {
    assert.ok(text.includes('`π${s.active}|${_ready(yes)}|${s.label}`'), text)
    assert.ok(text.includes('`generic=${value}:${s.active}:${_ready(s.active)}`'), text)
  } else {
    assert.ok(text.includes('fmt.Sprintf("π%v|%v|%v", s.active, _ready(yes), s.label)'), text)
    assert.ok(text.includes('fmt.Sprintf("generic=%v:%v:%v", value, s.active, _ready(s.active))'), text)
  }
}

function checkSignedConstants(read, preview, style, eol) {
  const source = `import std/str
const NEG int=-5
const LOW i8=-128
const TOP uint=0xffffffffffffffff
const UNTYPED=-257
const ALIAS=NEG + 2
_numbers() str.Buf uses alloc: f"π{NEG:x}{LOW:04X}{ALIAS:o}{1-2:x}{-9 as int:x}{NEG:04d}"
_chars() str.Buf uses alloc: f"{NEG:c}{LOW:c}{TOP:c}{UNTYPED:c}"
_shadow(int64 int, NEG int) str.Buf uses alloc: f"{ALIAS:x}{NEG:x}{int64:x}{ALIAS:c}{NEG:c}"
_type_shadow<int64>(n uint) str.Buf uses alloc: f"{ALIAS:x}{n:x}"
`.replaceAll('\n', eol)
  const { sites, ...view } = read(source, style)
  const { text, lines } = view
  assert.ok(!view.paused && !view.mixed, text)
  assert.deepEqual(preview(source, style), view)
  for (const arg of ['NEG:x', 'LOW:04X', 'UNTYPED:c', 'int64:x', 'ALIAS:c']) {
    const start = source.indexOf(arg)
    const links = sites.filter(site => site.symbol && site.start === start)
    assert.equal(links.length, 1, arg)
    const { at, value } = links[0]
    assert.equal(value, arg.split(':')[0])
    assert.equal(lines[text.slice(0, at).split('\n').length - 1], source.slice(0, start).split('\n').length)
  }
  if (style === 1) {
    assert.ok(text.includes('{(1 - 2) & 0xffffffffffffffff:x}{int(-9) & 0xffffffffffffffff:x}{NEG:04d}'), text)
    assert.ok(text.includes('bytes([NEG & 255]) + bytes([LOW & 255]) + bytes([TOP & 255]) + bytes([UNTYPED & 255])'), text)
  } else {
    assert.ok(text.includes('uint64([1]int64{int64(NEG)}[0]), uint64([1]int64{int64(LOW)}[0]), uint64([1]int64{int64(ALIAS)}[0])'), text)
    assert.ok(text.includes('uint64((1 - 2) & 0xffffffffffffffff), uint64([1]int64{int64(int(-9))}[0]), NEG'), text)
    assert.ok(text.includes('[]byte{byte(int64(NEG) & 255)}, []byte{byte(int64(LOW) & 255)}, []byte{byte(TOP & 255)}, []byte{byte(UNTYPED & 255)}'), text)
    assert.ok(text.includes('uint64([1]int{int(ALIAS)}[0]), uint64(NEG), uint64(int64), []byte{byte(int(ALIAS) & 255)}, []byte{byte(NEG)}'), text)
    assert.ok(text.includes('fmt.Sprintf("%x%x", uint64([1]int{int(ALIAS)}[0]), n)'), text)
  }
}

function checkWideLiterals(read, preview, style, eol) {
  const source = `dec() uses alloc: f"π{9007199254740993}|{18446744073709551615}|{-9223372036854775808}"
near() uses alloc: f"{9007199254740991}|{42}"
wide(active bool) uses alloc: f"{active}:{18446744073709551615:x}"
low() uses alloc: f"{18446744073709551615:c}"
mask() uses alloc: f"{65:c}{9007199254741057:c}"
`.replaceAll('\n', eol)
  const { sites, ...view } = read(source, style)
  assert.ok(!view.paused && !view.mixed, view.text)
  assert.deepEqual(view, preview(source, style))
  if (style === 1) {
    assert.match(view.text, /f"π\{9007199254740993\}\|\{18446744073709551615\}\|\{-9223372036854775808\}"/)
  } else if (style === 2) {
    assert.ok(view.text.includes('${9007199254740993n}|${18446744073709551615n}|${-9223372036854775808n}'))
    assert.ok(view.text.includes('${9007199254740991}|${42}'))
    assert.match(view.text, /format\(18446744073709551615n, "x"\)/)
    assert.match(view.text, /new Uint8Array\(\[Number\(18446744073709551615n & 255n\)\]\)/)
  } else {
    assert.match(view.text, /, 9007199254740993, uint64\(18446744073709551615\), -9223372036854775808\)/)
    assert.match(view.text, /, active, uint64\(18446744073709551615\)\)/)
    assert.match(view.text, /\[\]byte\{byte\(18446744073709551615 & 255\)\}/)
    const fallback = read('probe<uint64>(value uint) uses alloc: f"{0xffffffffffffffff}"\n', style)
    assert.match(fallback.text, /uint\(18446744073709551615\)/)
  }
  const offset = source.indexOf('active}:')
  const link = sites.filter(site => site.start === offset)
  assert.equal(link.length, 1)
  assert.equal(link[0].value, 'active')
  assert.equal(view.lines[view.text.slice(0, link[0].at).split('\n').length - 1], 3)
}

function checkIndexedSlots(read, preview, style, eol) {
  const source = `import std/str
struct Packet: payload bytes[1]
_reuse(chunks bytes[1]) bytes[1]: chunks
_indexed(chunks bytes[1], rows [][]u8, words []str, codes []byte, grid bytes[1][1], packet Packet) str.Buf uses alloc:
 same=chunks[0]
 f"π{chunks[0]}|{rows[0]}|{words[0]}|{codes[0]}|{grid[0][0]}|{packet.payload[0]}|{_reuse(chunks)[0]}|{same}"
_shadow<bytes>(words bytes[1]) str.Buf uses alloc: f"{words[0]}"
_carry<bytes>(words bytes[1]) bytes[1]: words
_generic_result(words str[1]) str.Buf uses alloc: f"{_carry<str>(words)[0]}"
_inferred_result(words str[1]) str.Buf uses alloc:
 copy=_carry<str>(words)
 f"{copy[0]}"
`.replaceAll('\n', eol)
  const { sites, ...view } = read(source, style)
  const { text, lines } = view
  assert.ok(!view.paused && !view.mixed, text)
  assert.deepEqual(preview(source, style), view)
  assert.deepEqual(read(source, style), { ...view, sites })
  for (const [marker, name] of [
    ['chunks[0]}', 'chunks'], ['rows[0]}', 'rows'], ['words[0]}', 'words'], ['codes[0]}', 'codes'],
    ['grid[0][0]}', 'grid'], ['packet.payload[0]}', 'packet'], ['payload[0]}', 'payload'],
    ['_reuse(chunks)[0]', '_reuse'], ['chunks)[0]}', 'chunks'], ['same}', 'same'],
  ]) {
    const start = source.indexOf(marker)
    const links = sites.filter(site => site.symbol && site.start === start)
    assert.equal(links.length, 1, marker)
    const { at, value } = links[0]
    assert.equal(value, name, marker)
    assert.equal(text.slice(at, at + value.length), value)
    assert.equal(lines[text.slice(0, at).split('\n').length - 1], source.slice(0, start).split('\n').length)
  }
  if (style === 1) {
    assert.ok(text.includes('bytes(chunks[0]) + b"|" + bytes(rows[0])'), text)
    assert.ok(text.includes('f"{words[0]}".encode() + b"|" + f"{codes[0]}".encode()'), text)
    const bytes = ['grid[0][0]', 'packet.payload[0]', '_reuse(chunks)[0]', 'same']
    assert.ok(text.includes(bytes.map(value => `bytes(${value})`).join(' + b"|" + ')), text)
    assert.ok(text.includes('return f"{words[0]}"'), text)
  } else if (style === 2) {
    assert.ok(text.includes('0xcf, 0x80, ...chunks[0], 0x7c, ...rows[0]'), text)
    const encoded = ['words[0]', 'codes[0]'].map(value => '...new TextEncoder().encode(`${' + value + '}`)')
    assert.ok(text.includes(encoded.join(', 0x7c, ')), text)
    const bytes = ['...grid[0][0]', '...packet.payload[0]', '..._reuse(chunks)[0]', '...same']
    assert.ok(text.includes(bytes.join(', 0x7c, ')), text)
    assert.ok(text.includes('return `${words[0]}`'), text)
  } else {
    const format = 'fmt.Sprintf("π%s|%s|%v|%v|%s|%s|%s|%s", '
    const args = [
      'chunks[0]', 'rows[0]', 'words[0]', 'codes[0]', 'grid[0][0]', 'packet.payload[0]', '_reuse(chunks)[0]', 'same',
    ]
    assert.ok(text.includes(format + args.join(', ') + ')'), text)
    assert.ok(text.includes('fmt.Sprintf("%v", words[0])'), text)
  }
  const genericRow = source.slice(0, source.indexOf('_generic_result(')).split('\n').length
  const generic = text.split('\n').filter((line, i) => lines[i] === genericRow && line.includes('_carry')).join(' ')
  assert.match(generic, /_carry[^(]*\(words\)\[0\]/)
  assert.doesNotMatch(generic, /Uint8Array|bytes\(|%s/)
  const inferred = text.split('\n').find(line => line.includes('copy[0]'))
  assert.ok(inferred, text)
  assert.doesNotMatch(inferred, /Uint8Array|bytes\(|%s/)

  const signed = 'signed(parts []bytes, i int) str.Buf uses alloc: f"π{parts[i]}!"' + eol
  const { sites: signedSites, ...signedView } = read(signed, style)
  assert.deepEqual(preview(signed, style), signedView)
  assert.equal(!!signedView.mixed, style === 1, signedView.text)
  const part = signedSites.find(site => site.start === signed.indexOf('parts[i]'))
  assert.equal(part?.value, 'parts')
  assert.equal(signedView.lines[signedView.text.slice(0, part.at).split('\n').length - 1], 1)
}

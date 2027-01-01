const assert = require('node:assert/strict')

module.exports = function checkIO(read, style) {
  const source = String.raw`import std/fs: File, open, real_path, walk_dir
import std/bytes as wire
import std/bufio as stream
import std/str
read(path str,err uint) uint!open|read uses io alloc:
 use file=open(path)?
 data=file.read_buf()?
 data.len+err
loop(path str,count uint)!open|read uses io alloc:
 for _..count:
  use file=open(path)?
  _=file.read_buf()?
typed(file *File) uint!read|limit uses io alloc:
 chunk=file.read_limit(128)?
 chunk.len
scan(path str) uint!io uses io alloc:
 p=real_path(path)?
 entries=walk_dir(p.as_str())?
 entries.len()
size(data str) uint!short:
 r=wire.reader(data)
 tag=r.take(2)?
 n=r.u16_be()?
 n+tag.len
summary(r *stream.Reader) uint!read uses io:
 skipped=r.skip_until('\n')?
 skipped
collect(path str) uint!open|read|toolong uses io alloc:
 use input=stream.reader_file(open(path)?)
 use b=str.buf_new()
 input.read_all_into(&b,256)?
 b.len
write(w *stream.Writer,s str)!write uses io alloc:
 w.write_line(s)?
 w.flush()?
`
  const { text, lines, sites, mixed, paused } = read(source, style)
  assert.ok(!mixed && !paused, text)
  assert.equal(lines.length, text.split('\n').length)
  assert.equal(text.match(/open\(path\)/g)?.length, 3)
  const calls = [
    'open(path)', 'read_buf()', 'read_limit(128)', 'real_path(path)', 'walk_dir(p',
    'take(2)', 'u16_be()', 'skip_until(', 'read_all_into(', 'write_line('
  ]
  for (const call of calls) {
    const start = source.indexOf(call)
    const site = sites.find(s => s.symbol && s.start === start)
    assert.ok(site, call)
    assert.equal(lines[text.slice(0, site.at).split('\n').length - 1], source.slice(0, start).split('\n').length)
  }
  if (style !== 3) return
  const forwarded = read(`import std/http
import std/net as socket
struct Client: reader http.ReqReader
Client.flush() !net|timeout|wouldblock uses net io alloc:
 reader.try_flush()?
 self.reader.try_flush()?
 return
port(s const *socket.UdpSocket,r *http.ReqReader) uint!net|timeout|wouldblock uses net io alloc:
 r.try_flush()?
 addr=s.local_addr()?
 addr.port
`, style)
  assert.ok(!forwarded.mixed && !forwarded.paused, forwarded.text)
  assert.match(forwarded.text, /if err := r\.try_flush\(\); err != nil/)
  assert.match(forwarded.text, /addr, err := s\.local_addr\(\)\s+if err != nil/)
  assert.equal(forwarded.text.match(/if err := self\.reader\.try_flush\(\); err != nil/g)?.length, 2)
  const directory = `import std/fs as disk
open_count(path str,file *disk.File) uint!io|unsupported uses io:
 links=file.link_count()?
 file.lock_shared()?
 file.unlock()?
 use dir=disk.open_dir(path)?
 kind=dir.kind("item")?
 if kind==0: dir.mkdir("item")?
 links
`
  const listing = read(directory, style)
  assert.ok(!listing.mixed && !listing.paused, listing.text)
  assert.match(listing.text, /links, err := file\.link_count\(\)\s+if err != nil/)
  assert.match(listing.text, /if err := file\.unlock\(\); err != nil/)
  assert.match(listing.text, /dir, err := disk\.open_dir\(path\)\s+if err != nil/)
  assert.match(listing.text, /kind, err := dir\.kind\("item"\)\s+if err != nil/)
  assert.match(listing.text, /if err := dir\.mkdir\("item"\); err != nil/)
  assert.match(read(directory.replace('std/fs', 'local/fs'), style).text, /links := propagate\(file\.link_count\(\)\)/)
  assert.match(text, /file, err1 := open\(path\)\s+if err1 != nil \{\s+return 0, err1\s+\}\s+defer file\.close\(\)/)
  assert.match(text, /file, err1 := open\(path\)\s+if err1 != nil \{\s+return err1\s+\}\s+onBlockExit\(func\(\) \{ file\.close\(\) \}\)/)
  assert.equal(text.match(/file\.close\(\)/g)?.length, 2)
  for (const [i, line] of text.split('\n').entries()) {
    if (!line.includes('file, err1 := open(path)')) continue
    assert.equal(source.split('\n')[lines[i] - 1].trim(), 'use file=open(path)?')
    assert.deepEqual(lines.slice(i, i + 5), Array(5).fill(lines[i]))
  }
  const results = [
    'file.read_limit(128)', 'real_path(path)', 'walk_dir(p.as_str())',
    'r.take(2)', 'r.u16_be()', "r.skip_until('\\n')"
  ]
  for (const call of results) {
    assert.ok(text.includes(', err1 := ' + call + '\n\tif err1 != nil'), text)
  }
  assert.match(text, /input := stream\.reader_file\(propagate\(open\(path\)\)\)\s+defer input\.close\(\)/)
  assert.match(text, /if err1 := input\.read_all_into\(&b, 256\); err1 != nil/)
  assert.match(text, /if err1 := w\.write_line\(s\); err1 != nil/)
  assert.equal(text.match(/propagate\(/g)?.length, 1)
  const discard = sites.find(s => s.start === source.indexOf('_=file'))
  assert.ok(discard?.symbol && discard.at === text.indexOf('_, err1 := file.read_buf()'))
  const drops = `import std/bufio as stream
pair(n uint) (uint,uint)!short:
 if n==0: fail short
 (n,n)
drops(w *stream.Writer,n uint)!write|short uses io alloc:
 _=pair(n)?
 _,_=pair(n)?
 _=w.write_line("ok")?
 w.flush()?
`
  const projected = read(drops, style)
  assert.equal(projected.text.match(/if _, _, err := pair/g)?.length, 2)
  assert.match(projected.text, /if err := w\.write_line\("ok"\); err != nil/)
  const first = drops.indexOf('_=pair'), both = drops.indexOf('_,_=pair')
  const at = projected.text.indexOf('_, _, err'), next = projected.text.lastIndexOf('_, _, err')
  assert.deepEqual(projected.sites.filter(s => s.value === '_').map(s => [s.start, s.at]), [
    [first, at], [both, next], [both + 2, next + 3]
  ])
  const generic = source.replace('typed(file', 'typed<File>(file')
  assert.match(read(generic, style).text, /chunk := propagate\(file\.read_limit\(128\)\)/)
  const inferred = read(`import std/fs: File
struct Box: value uint
Box.read_buf() uint: value
identity<File>(x File) File: x
read(x Box) uint!read:
 a=identity<Box>(x)
 data=a.read_buf()?
 data
`, style)
  assert.match(inferred.text, /data := propagate\(a\.read_buf\(\)\)/)
  const chain = `import std/stats
import std/math3d
merge(a,b,c stats.Stats,other ?uint)!overflow:
 two=a.merge(b)?
 if a=other:
  _=two.merge(c)?
  _=a+1
unit(a,b math3d.Vec3)!bad_vector:
 delta=a.sub(b)
 _=delta.normalized()?
 _=a.add(b).normalized()?
 m=math3d.identity()
 t=m.transform_vector(a)
 _=t.normalized()?
`
  const result = read(chain, style)
  assert.ok(!result.mixed && !result.paused, result.text)
  const localChain = read(chain.replaceAll('std/', 'local/'), style)
  for (const call of ['two.merge(c)', 'delta.normalized()', 'a.add(b).normalized()', 't.normalized()']) {
    assert.ok(result.text.includes('_, err := ' + call + '; err != nil'), result.text)
    assert.ok(localChain.text.includes('propagate(' + call + ')'), localChain.text)
  }
  const sameName = `import std/stats as self
struct Custom: n uint
Custom.new() Custom: Custom{1}
Custom.merge() (uint,uint)!bad:
 if n==0: fail bad
 (n,n)
Custom.run()!bad:
 a=self.new()
 _=a.merge()?
 _=self.new().merge()?
`
  const methods = read(sameName, style)
  assert.ok(!methods.paused && !methods.mixed, methods.text)
  assert.match(methods.text, /if _, _, err := a\.merge\(\); err != nil/)
  assert.match(methods.text, /if _, _, err := self\.new\(\)\.merge\(\); err != nil/)
  const hidden = read(sameName.replace('new() Custom:', 'new():'), style)
  assert.doesNotMatch(hidden.text, /if _, err := .*\.merge\(/)
  const sibling = source.replaceAll('std/', 'local/')
  assert.match(read(sibling, style).text, /tag := propagate\(r\.take\(2\)\)/)
}

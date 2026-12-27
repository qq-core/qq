const assert = require('node:assert/strict')

module.exports = function (project, style) {
  checkTrim(project, style)
  checkPredicateRows(project, style)
  const source = `import std/str
check(needle str) bool:
 s="café 🚲"
 str.starts_with(s,"c")&&str.ends_with(s,"🚲")&&str.contains(s,needle)
trimmed(x str) bool:
 t=str.trim(x)
 str.contains(t,"?")
flag() bool uses io:
 a=arg(0)
 str.starts_with(a,"--")
`
  const { text, sites } = project(source)
  assert.ok(text.includes([
    's.startswith("c") and s.endswith("🚲") and (needle in s)',
    's.startsWith("c") && s.endsWith("🚲") && s.includes(needle)',
    'strings.HasPrefix(s, "c") && strings.HasSuffix(s, "🚲") && strings.Contains(s, needle)'
  ][style - 1]), text)
  assert.match(text, [/return "\?" in t/, /return t\.includes\("\?"\)/, /return strings\.Contains\(t, "\?"\)/][style - 1])
  assert.match(text, [/a\.startswith\("--"\)/, /a\.startsWith\("--"\)/, /strings\.HasPrefix\(a, "--"\)/][style - 1])
  const needle = sites.find(s => s.start === source.lastIndexOf('needle'))
  assert.equal(needle?.at, text.lastIndexOf('needle'))
  const raw = project(String.raw`import std/str
binary() bool:
 s str="\xb1"
 str.contains("ñ",s)
`)
  assert.match(raw.text, /str\.contains\("ñ", s\)/)
  const bytes = project(String.raw`import std/str
alias() bool:
 s str="\xb1"
 t str=s
 str.contains("ñ",t)
part() bool:
 t=str.trim("\xc3")
 str.starts_with("ñ",t)
suffix() bool:
 s str="ok"
 s="\xb1"
 t=str.trim_right(s)
 str.ends_with("ñ",t)
`)
  for (const name of ['contains', 'starts_with', 'ends_with']) assert.ok(bytes.text.includes('str.' + name + '('))
  const embedded = project(`import std/str
probe(s,n str) str.Buf uses alloc: f"{strings.pick(s)} {str.contains(s,n)}"
`)
  if (style === 1) assert.ok(embedded.text.includes("{'true' if n in s else 'false'}"), embedded.text)
  if (style !== 3) return
  assert.match(embedded.text, /^import fmt|^import "fmt"/)
  assert.match(embedded.text, /import strings1 "strings"/)
  assert.match(embedded.text, /strings\.pick\(s\), strings1\.Contains\(s, n\)/)
  assert.equal(text.match(/^import "strings"$/gm)?.length, 1)
  assert.doesNotMatch(text, /^import "fmt"$/m)
  assert.doesNotMatch(raw.text, /^import "strings"$/m)

  const both = project(`import std/str
test_name(strings,strings1,fmt str) bool: str.contains(strings,fmt)
show(n uint) str.Buf uses alloc: f"{n}"
`)
  assert.match(both.text, /^import fmt1 "fmt"\nimport strings2 "strings"/)
  assert.match(both.text, /strings2\.Contains\(strings, fmt\)/)
  assert.match(both.text, /fmt1\.Sprintf\("%v", n\)/)
  const conflict = project('import std/str\nimport strings as custom\nx(s str) bool: str.contains(s,"x")\n')
  assert.match(conflict.text, /return str\.contains\(s, "x"\)/)
  assert.doesNotMatch(conflict.text, /^import "strings"$/m)
}

function checkTrim(project, style) {
  const source = String.raw`import std/str as text
// Both ends λ
clean(s str) str: text.trim(s)
left(s str) str: text.trim_left(s)
right(s str) str: text.trim_right(s)
byte_string() str: text.trim("\t\xff \n")
grouped(s str) str:
 text.trim(
  s
 )
struct Cleaner: n uint
Cleaner.trim(s str) str: s
custom(text Cleaner, s str) str: text.trim(s)
`
  const row = (s, at) => s.slice(0, at).split('\n').length
  const names = ['trim', 'trim_left', 'trim_right']
  const cutset = String.raw`" \t\r\n"`
  const expected = [
    ['strip', 'lstrip', 'rstrip'].map(name => `s.${name}(${cutset})`),
    [String.raw`/^[ \t\r\n]+|[ \t\r\n]+$/g`, String.raw`/^[ \t\r\n]+/`, String.raw`/[ \t\r\n]+$/`]
      .map(pattern => `s.replace(${pattern}, "")`),
    ['Trim', 'TrimLeft', 'TrimRight'].map(name => `strings.${name}(s, ${cutset})`)
  ][style - 1]
  for (const ending of ['\n', '\r\n']) {
    const input = source.replaceAll('\n', ending)
    const view = project(input)
    for (const [i, name] of names.entries()) {
      assert.ok(view.text.includes(expected[i]), view.text)
      const start = input.indexOf(`text.${name}(s)`) + 5
      for (const offset of [start, start + name.length + 1]) {
        const sites = view.sites.filter(site => site.start === offset)
        assert.equal(sites.length, 1, [name, offset])
        assert.equal(row(input, offset), view.lines[row(view.text, sites[0].at) - 1], name)
      }
    }
    assert.match(view.text, /text\.trim\(\n/)
    assert.match(view.text, /text\.trim\(s\)/)
    const bytes = String.raw`"\t\xff \n"`
    assert.ok(view.text.includes(style === 3 ? `strings.Trim(${bytes}, ${cutset})` : `text.trim(${bytes})`))
  }
}

function checkPredicateRows(project, style) {
  const fixture = `// Keep these argument rows distinct. π🐈
import std/str as text
has(hay,needle str) bool:
 text.contains(
  hay, // left operand
  needle // right operand
 )
lacks(hay,needle str) bool:
 !text.contains(hay,
  needle)
leading(hay,needle str) bool:
 text.starts_with(hay,
  needle)
trailing(hay,needle str) bool: text.ends_with(hay,needle)
struct Matcher: calls uint
Matcher.contains(hay,needle str) bool: calls>0
shadow(text Matcher, hay,needle str) bool:
 text.contains(hay,
  needle)
`
  const row = (text, at) => text.slice(0, at).split('\n').length
  for (const input of [fixture, fixture.replaceAll('\n', '\r\n')]) {
    const { text, lines, sites } = project(input)
    assert.match(text, /text\.contains\(\n/)
    assert.match(text, /text\.starts_with\(\n/)
    assert.match(text, style === 1 ? /not text\.contains\(/ : /!text\.contains\(/)
    assert.match(text, [/hay\.endswith\(needle\)/, /hay\.endsWith\(needle\)/, /strings\.HasSuffix\(hay, needle\)/][style - 1])
    const continued = [...input.matchAll(/text\.(?:contains|starts_with)\([^)]*\)/g)].filter(call => call[0].includes('\n'))
    assert.equal(continued.length, 4)
    for (const call of continued) {
      for (const word of call[0].matchAll(/\b(?:text|contains|starts_with|hay|needle)\b/g)) {
        const from = call.index + word.index
        const links = sites.filter(site => site.start === from)
        assert.equal(links.length, 1, [word[0], from, text].join('\n'))
        assert.equal(links[0].value, word[0])
        assert.equal(lines[row(text, links[0].at) - 1], row(input, from), word[0])
      }
    }
    for (const comment of ['left operand', 'right operand']) {
      assert.equal(text.split(comment).length, 2)
      assert.equal(lines[row(text, text.indexOf(comment)) - 1], row(input, input.indexOf(comment)), comment)
    }
  }
}

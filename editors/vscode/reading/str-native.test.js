const assert = require('node:assert/strict')

module.exports = function (project, style) {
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

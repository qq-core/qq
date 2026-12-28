-- nvim --headless --clean -l editors/nvim/test/indent.lua
local api = vim.api
vim.opt.runtimepath:prepend(vim.fn.fnamemodify(debug.getinfo(1, 'S').source:sub(2), ':p:h:h'))
vim.cmd('filetype plugin indent on')
vim.cmd('runtime ftdetect/qq.lua')
require('qq').setup({ lsp = false, dap = false, treesitter = false })
vim.cmd.edit(vim.fn.fnameescape(vim.fn.tempname() .. '.qq'))
assert(vim.bo.filetype == 'qq' and vim.bo.shiftwidth == 1 and vim.bo.expandtab)

local function check(expected)
  local actual = api.nvim_buf_get_lines(0, 0, -1, false)
  assert(vim.deep_equal(actual, expected), 'expected ' .. vim.inspect(expected) .. ', got ' .. vim.inspect(actual))
end

-- Exercise indentkeys as well as indentexpr. Quoted slashes, brackets and
-- keywords must not change how the next real branch or delimiter lines up.
local function type_lines(expected)
  api.nvim_buf_set_lines(0, 0, -1, false, { '' })
  local keys = table.concat(vim.tbl_map(vim.trim, expected), '<CR>')
  api.nvim_feedkeys(vim.keycode('i' .. keys .. '<Esc>'), 'nx', false)
  check(expected)
end

type_lines({
  'main():',
  ' if ready: // choose',
  '  puts("if")',
  ' elif other:',
  '  put( // ]',
  [[   "http://example", '}']],
  '  )',
  ' else:',
  '  data = [',
  '   1, 2',
  '  ]',
})
type_lines({ 'value() uint:', ' n :=', '  if ok: 2', '  elif slow: 1', '  else: 0' })
-- The next clause can close more than one suite, including a catch list
-- whose last arm ends with a brace on a line of its own.
type_lines({
  'recover(flag bool) uint:',
  ' if flag:',
  '  return read() catch:',
  '   limit: 1',
  '   _: {return 0} // if',
  ' elif !flag:',
  '  return read() catch:',
  '   limit: 1',
  '   _: {',
  '    return 2',
  '   }',
  ' else:',
  '  return 4',
})
type_lines({
  'check(a bool,b bool):',
  ' if a:',
  '  if b:',
  '   return',
  '  else:',
  '   for i..3 if i>0:',
  '    return',
  ' else:',
  '  return',
})
type_lines({ 'value(a bool,b bool) uint:', ' if a: return if b: 1 else: 2', ' else: return 0' })
type_lines({
  'validate(flag bool,x uint)!bad:',
  ' if flag: x>0 else bad',
  ' elif x>2: x<8 else return',
  ' else: x==0 else bad',
})
-- Each new group in a split condition still belongs to the same if.
local condition = {
  'either(a bool,b bool,c bool,d bool) uint:',
  ' if (a&&',
  '  b)||(',
  '  c&&d):',
  '  return 1',
}
type_lines(condition)
vim.bo.shiftwidth = 4
type_lines({ 'main() {', '    if ok {', '        puts("a")', '    } else {', '        puts("b")', '    }', '}' })
vim.bo.shiftwidth = 1

-- Empty structs, split signatures and raw literals defeat a rule that just
-- adds one space after a colon. Explicit nested dedents carry meaning.
local source = {
  'struct Empty:',
  'show(first uint,',
  ' second uint) uses io:',
  ' if first>0:',
  '  if second>0: puts("yes")',
  ' else:',
  '  puts(r"abc',
  '   ): //',
  '")',
  ' puts("done")',
}
local function reindent(lines)
  api.nvim_buf_set_lines(0, 0, -1, false, lines)
  vim.cmd('silent normal! gg=G')
  check(lines)
end
reindent(source)

-- A quote with too few hashes is still raw text, as are the braces after it.
type_lines({
  'main() uses alloc io {',
  ' if true {',
  '  text=r##"first "#',
  ') } //',
  'last"##',
  '  puts(f"{text}")',
  ' }',
  '}',
})
reindent({
  'main() uses io:',
  ' puts(r##"first "#',
  '   ) //',
  '',
  'last"##)',
  ' return',
})

-- While typing, a hash after a name or inside a field must not hide a continuation.
for _, name in ipairs({ 'obj.r', 'word_r', '1r' }) do
  type_lines({ 'main() {', ' _=' .. name .. '#"x"', ' return' })
end
type_lines({ 'main() {', ' _=f"{(r#"x"', '  value' })

-- A quote inside a format field can hide a brace or a comment marker.
-- Only the field's own delimiters can open a continuation.
local formatted = {
  'main() uses alloc io {',
  ' puts(f"{str.eq("{", "ok")}")',
  ' _=f"{{ {str.eq(',
  [[  \"}\", \"//\"]],
  ' )} }}"',
  ' assert(true)',
  '}',
}
type_lines(formatted)
reindent(formatted)
type_lines({
  'main() uses alloc io {',
  ' if true {',
  '  puts(f"{1 // ignore [ and "}" here }")',
  ' }',
  '}',
})
-- The field scanner pairs the escaped delimiters. The decoded expression
-- can close its first string earlier and open a real continuation.
for _, prefix in ipairs({ '', 'f' }) do
  type_lines({
    'main() uses alloc io:',
    [[ t=f"{]] .. prefix .. [[\"x" == (]],
    [[  "x\")}"]],
    ' puts(t.as_str())',
  })
  type_lines({
    'main() uses alloc io:',
    ' if true:',
    [[  t=f"{]] .. prefix .. [[\"x" == if true {]],
    [[   "a"]],
    [[  } else: "x\"}"]],
    '  puts(t.as_str())',
    ' else:',
    '  return',
  })
end
type_lines({
  'main() uses alloc io:',
  [[ t=f"{(f\"x" ==]],
  [[  "x\")}"]],
  ' puts(t.as_str())',
})
-- In a decoded expression an opening delimiter can close a string.
type_lines({
  'main() uses alloc:',
  [[ _=f"{\"x" == \"x" && "a\" == if true {]],
  [[  "a"]],
  [[ } else: "b\"}"]],
})
-- Each enclosing field removes one backslash before this inner literal.
type_lines({
  'main() uses alloc:',
  [[ _=f"{f\"{"a\" == f\\"{if true {]],
  '  1',
  [[ } else: 2}" && \"b\\" == "x"}\"}"]],
})
type_lines({
  'main() uses alloc:',
  [[ _=f"{f\"{"a\" == r\\"b]],
  [[foo" && \"b\\" == "x"}\"}"]],
})
-- The spaces before the parenthesis belong to the raw string.
reindent({
  'main() uses alloc:',
  [[ _=f"{f\"{("a\" ==]],
  [[  (r\\"b]],
  [[    )foo") && \"b\\" == "x")}\"}"]],
})
-- Words in strings and comments cannot introduce an empty struct.
for _, value in ipairs({ '"struct"', 'f"struct {1}"', 'f"{1 // struct }"' }) do
  type_lines({ 'main() uses alloc:', ' if true:', '  _=' .. value, ' else:', '  return' })
end
type_lines({ 'main() uses alloc:', ' if true:', '  _=f"{1', '  // struct }"', ' else:', '  return' })
-- Comment text can open or close a quote or brace in a field. The
-- enclosing if and function must still close at their original columns.
for _, pair in ipairs({ { '{', '}' }, { [[\"]], [[} \"]] }, { '"', '} "' } }) do
  type_lines({
    'main() uses alloc io {',
    ' if true {',
    '  puts(f"{1',
    '  // ' .. pair[1],
    '  // ' .. pair[2],
    '}")',
    ' }',
    '}',
  })
end
-- A comment can span the closing parenthesis in the field scan. The
-- expression parser still sees it on the second line.
for _, pair in ipairs({ { '{', '}' }, { '"', '"' }, { [[\"]], [[\"]] }, { "'", "'" } }) do
  type_lines({
    'main() uses alloc io {',
    ' if true {',
    '  puts(f"{(1 // ' .. pair[1],
    '   +2) // ' .. pair[2],
    '}")',
    ' }',
    '}',
  })
end
-- A brace in a comment does not close the inner if.
local branch = {
  'main() uses alloc io {',
  ' if true {',
  '  puts(f"{if true {',
  '   1 // }',
  '   // {',
  '  } else: 2}")',
  ' }',
  '}',
}
type_lines(branch)
reindent(branch)
-- A partial edit outside a field must not hide the next opening brace.
type_lines({ 'main() {', [[ x=\"part]], ' if ok {', '  return', ' }', '}' })

-- A missing inner brace must not leave the next line in a closed field.
type_lines({ 'main() {', [[ _=f"{f"{a"}"]], ' if ok {', '  return', ' }', '}' })

-- The three spaces before the brace are bytes in the raw string.
reindent({
  'main() uses alloc io:',
  [[ puts(f"{r\"abc]],
  [[   }xyz\"}")]],
  ' _=f"abc {',
  '  1',
  '} tail"',
})
reindent({
  'nested(a bool,b bool):',
  ' if a {if b {',
  '  return',
  '  } else {return}}',
})
type_lines({
  'show(ok bool) uses alloc:',
  ' if ok:',
  '  _=f"{str.eq("if", r"[")}"',
  ' else:',
  '  return',
})

-- The first else belongs to the expression inside the field. Leading
-- spaces on the next line of a raw literal would change its value.
type_lines({
  'message(ok bool) uses alloc:',
  ' if ok:',
  '  _=f"{if ok:',
  '   "yes"',
  'else:',
  '   "no"}"',
  '  _=f"{r"head',
  'tail"}"',
  ' else:',
  '  return',
})

-- Reindentation must keep the carets under the return type.
table.insert(condition, 2, '//                                  ^^^^ return type')
reindent(condition)
for _, file in ipairs(arg) do reindent(vim.fn.readfile(file)) end

vim.bo.filetype = 'text'
assert(vim.fn.exists(':QqRun') == 0 and not vim.bo.indentexpr:find('qq'))
print('qq indentation passed')

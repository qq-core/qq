local M = {}
local buffers = {}
local closing = { ['['] = ']', ['{'] = '}', ['('] = ')' }

-- The lexer finds a field's end before it parses the expression. Quotes
-- and braces in comments count here, but cannot close a code block.
local function scan_field(fields, text, i, group, depth, quote)
  local outer = fields[#fields]
  local limit = outer and outer.tail and #text - outer.tail
  local parts, start = nil, 1
  while true do
    i = text:find("[{}'\"\\]", i)
    -- While typing, an unfinished nested field can run into its parent's end.
    if limit and (not i or i >= limit) then return text end
    if not i then
      fields[#fields + 1] = { group = group, depth = depth, quote = quote }
      break
    end
    local ch = text:sub(i, i)
    if ch == '\\' and (not quote or quote == '\\"') and text:sub(i + 1, i + 1) == '"' then
      -- Decode only delimiter escapes. A nested field sees the resulting text.
      parts = parts or {}
      parts[#parts + 1] = text:sub(start, i - 1)
      start, i = i + 1, i + 1
      quote = not quote and '\\"' or nil
    elseif quote then
      if ch == '\\' then i = i + 1
      elseif ch == quote then quote = nil end
    elseif ch == '"' or ch == "'" then
      quote = ch
    elseif ch == '{' then
      depth = depth + 1
    elseif ch == '}' then
      if depth == 1 then
        -- Decoding an inner field can shorten this line before the closing brace.
        fields[#fields + 1] = { group = group, tail = #text - i }
        break
      end
      depth = depth - 1
    end
    i = i + 1
  end
  if not parts then return text end
  parts[#parts + 1] = text:sub(start)
  return table.concat(parts)
end

-- Keep the opening row of a split signature or raw literal. Its last
-- physical line doesn't tell us how far to indent the next statement.
local function scan(text, row, prev)
  local raw = prev and prev.raw
  local stack = prev and prev.stack
  local first = raw and prev.row or row
  local quote, pending, i = prev and prev.quote, raw and prev.pending or 0, 1
  local fields, empty_struct
  if prev and prev.fields then
    fields = {}
    for _, field in ipairs(prev.fields) do
      text = scan_field(fields, text, i, field.group, field.depth, field.quote)
    end
  end
  while i <= #text do
    local field = fields and fields[#fields]
    local ch = text:sub(i, i)
    local formatted = quote == 'f"'
    local last = field and field.tail and #text - field.tail
    if i == last then
      local group = field.group
      first, pending = math.min(first, group.row), group.pending
      quote, stack, raw = group.quote, group.outer, nil
      fields[#fields] = nil
      if #fields == 0 then fields = nil end
    elseif raw then
      local _, finish = text:find(raw, i, true)
      if last and (not finish or finish > last) then
        i = last - 1
      elseif finish then
        i, raw = finish, nil
      else
        break
      end
    elseif quote and ch == '\\' then
      if last ~= i + 1 then i = i + 1 end
    elseif formatted and text:sub(i, i + 1) == '{{' then
      i = i + 1
    elseif closing[ch] and (not quote or (formatted and ch == '{')) then
      -- A format field suspends its outer string. Its expression can have
      -- strings, nested groups and line breaks of its own.
      stack = { close = closing[ch], row = first, outer = stack, pending = pending, quote = quote }
      if formatted then
        fields = fields or {}
        text = scan_field(fields, text, i + 1, stack, 1)
      end
      quote = nil
    elseif quote then
      if ch == quote or (formatted and ch == '"') then quote = nil end
    elseif ch == '/' and text:sub(i + 1, i + 1) == '/' then
      if not last then
        text = text:sub(1, i - 1)
        break
      end
      i = last - 1
    elseif ch == 'r' then
      -- A selector ending in .r and an interpolation cannot open a hash-delimited string.
      local hashes = text:match('^%f[%w_]r(#*)"', i)
      if hashes and (hashes == '' or not field and text:sub(i - 1, i - 1) ~= '.') then
        raw = '"' .. hashes
        i = i + #raw
      end
    elseif ch == 'f' and text:find('^%f[%w_]f"', i) then
      quote, i = 'f"', i + 1
    elseif ch == '"' or ch == "'" then
      quote = ch
    elseif ch == 's' and not field and text:find('^%f[%w_]struct%f[^%w_]', i) then
      empty_struct = true
    elseif ch == 'i' or ch == 'e' then
      -- An inline "else:" can close an inner if while the outer if stays open.
      -- Guards like "else return" and "else io" close neither.
      local word = text:match('^%f[%w_][%w_]+', i)
      if word == 'if' or (word == 'elif' and pending == 0) then
        pending = pending + 1
      elseif word == 'else' and pending > 0 and text:find('^%s*[:{]', i + #word) then
        pending = pending - 1
      end
    elseif stack and not stack.quote and ch == stack.close then
      -- A row like "b)||(" continues the group that just closed.
      first, pending = math.min(first, stack.row), stack.pending
      stack = stack.outer
    end
    i = i + 1
  end
  if not fields then quote = nil end
  if not raw and not text:find('%S') then
    if not fields then return prev end
    -- Preserve indentation across a comment while advancing the field scan.
    local state = vim.tbl_extend('force', {}, prev)
    state.fields, state.quote = fields, quote
    return state
  end
  local code = vim.trim(text)
  return {
    row = first,
    quote = quote,
    fields = fields,
    raw = raw,
    stack = stack,
    open = (stack and not stack.quote and stack.row == first) or code:find(':$') or code:find('[^=<>!]=$'),
    empty_struct = empty_struct,
    pending = pending,
  }
end

-- Cache just the prefix preceding the edit. Reindenting a file then only
-- scans each line once, including comments and multi-line raw literals.
local function preceding(row)
  local buf = vim.api.nvim_get_current_buf()
  local state = buffers[buf]
  if not state then
    state = { count = 0 }
    buffers[buf] = state
    vim.api.nvim_buf_attach(buf, false, {
      on_lines = function(_, _, _, first) state.count = math.min(first, state.count) end,
      on_reload = function() state.count = 0 end,
      on_detach = function() buffers[buf] = nil end,
    })
  end
  for i = state.count + 1, row - 1 do
    state[i] = scan(vim.fn.getline(i), i, state[i - 1])
    state.count = i
  end
  return state[row - 1], state
end

-- An else can follow several nested suites, such as a catch list in a
-- return. Skip siblings at each level to find the nearest enclosing if.
local function clause_indent(prev, state, base, step)
  local fallback = math.max(0, base - step)
  while true do
    -- The compiler lexes each format field as a separate expression.
    -- Its first line starts at column zero even inside an indented call.
    if prev.stack and prev.stack.quote and prev.stack.row == prev.row then return 0 end
    -- A loop filter uses if but cannot take an else.
    if prev.pending > 0 and not vim.fn.getline(prev.row):find('^%s*for%f[^%w_]') then return base end
    if base == 0 then return fallback end
    local indent
    repeat
      prev = state[prev.row - 1]
      if not prev then return fallback end
      indent = vim.fn.indent(prev.row)
    until indent < base
    if not prev.open then return fallback end
    base = indent
  end
end

function M.get(row)
  local line = vim.trim(vim.fn.getline(row))
  if line:sub(1, 2) == '//' then return -1 end
  local prev, state = preceding(row)
  if not prev then return 0 end
  -- Don't insert spaces into a raw string on Enter or remove them on =.
  if prev.raw then return line == '' and vim.fn.mode() == 'i' and 0 or -1 end

  local step, base = vim.fn.shiftwidth(), vim.fn.indent(prev.row)
  local close = line:sub(1, 1)
  local group = prev.stack
  local field = group and group.quote
  if field and vim.fn.mode() ~= 'i' then return -1 end
  if group and close == group.close then
    if field then return 0 end
    -- Two groups opened on one line can have different alignments.
    if group.outer and group.outer.row == group.row and vim.fn.mode() ~= 'i' then return -1 end
    return vim.fn.indent(group.row)
  end
  -- Preserve existing dedents and hand-aligned continuations during =.
  -- Reindenting a nested branch can change which 'if' owns the 'else'.
  if line ~= '' and (vim.fn.indent(row) ~= base or prev.empty_struct or (group and not field)) then return -1 end
  if line == 'else' or line == 'elif' then
    return clause_indent(prev, state, base, step)
  end
  if field and prev.open then base = math.max(base, vim.fn.indent(group.row)) end
  return prev.open and base + step or base
end

return M

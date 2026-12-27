local M = {}
local buffers = {}
local closing = { ['['] = ']', ['{'] = '}', ['('] = ')' }

-- Keep the opening row of a split signature or raw literal. Its last
-- physical line doesn't tell us how far to indent the next statement.
local function scan(text, row, prev)
  local raw = prev and prev.raw
  local stack = prev and prev.stack
  local first = raw or row
  local quote, pending, i = nil, raw and prev.pending or 0, 1
  while i <= #text do
    local ch = text:sub(i, i)
    local formatted = quote == 'f"' or quote == 'f\\"'
    if raw then
      if ch == '"' then raw = nil end
    elseif quote and ch == '\\' then
      if quote:sub(-2) == '\\"' and text:sub(i + 1, i + 1) == '"' then quote = nil end
      i = i + 1
    elseif formatted and text:sub(i, i + 1) == '{{' then
      i = i + 1
    elseif closing[ch] and (not quote or (formatted and ch == '{')) then
      -- A format field suspends its outer string. Its expression can have
      -- strings, nested groups and line breaks of its own.
      stack = { close = closing[ch], row = first, outer = stack, pending = pending, quote = quote }
      quote = nil
    elseif quote then
      if ch == quote or (quote == 'f"' and ch == '"') then quote = nil end
    elseif ch == '/' and text:sub(i + 1, i + 1) == '/' then
      text = text:sub(1, i - 1)
      break
    elseif ch == 'r' or ch == 'f' then
      local prefix = text:match('^%f[%w_][rf]\\?"', i)
      if prefix then
        if ch == 'r' then raw = row else quote = prefix end
        i = i + #prefix - 1
      end
    elseif ch == '\\' and text:sub(i + 1, i + 1) == '"' then
      quote = '\\"'
      i = i + 1
    elseif ch == '"' or ch == "'" then
      quote = ch
    elseif ch == 'i' or ch == 'e' then
      -- An inline "else:" can close an inner if while the outer if stays open.
      -- Guards like "else return" and "else io" close neither.
      local word = text:match('^%f[%w_][%w_]+', i)
      if word == 'if' or (word == 'elif' and pending == 0) then
        pending = pending + 1
      elseif word == 'else' and pending > 0 and text:find('^%s*[:{]', i + #word) then
        pending = pending - 1
      end
    elseif stack and ch == stack.close then
      -- A row like "b)||(" continues the group that just closed.
      first, pending = math.min(first, stack.row), stack.pending
      quote, stack = stack.quote, stack.outer
    end
    i = i + 1
  end
  if not raw and not text:find('%S') then return prev end
  local code = vim.trim(text)
  return {
    row = first,
    raw = raw,
    stack = stack,
    open = (stack and not stack.quote and stack.row == first) or code:find(':$') or code:find('[^=<>!]=$'),
    empty_struct = code:find('%f[%w_]struct%f[^%w_]'),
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

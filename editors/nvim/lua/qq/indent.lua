local M = {}
local buffers = {}
local closing = { ['['] = ']', ['{'] = '}', ['('] = ')' }

-- Keep the opening row of a split signature or raw literal. Its last
-- physical line doesn't tell us how far to indent the next statement.
local function scan(text, row, prev)
  local raw = prev and prev.raw
  local stack = prev and prev.stack
  local first = raw or row
  local quote, inline, i = nil, false, 1
  while i <= #text do
    local ch = text:sub(i, i)
    if raw then
      if ch == '"' then raw = nil end
    elseif quote then
      if ch == '\\' then
        i = i + 1
      elseif ch == quote then
        quote = nil
      end
    elseif ch == '/' and text:sub(i + 1, i + 1) == '/' then
      text = text:sub(1, i - 1)
      break
    elseif ch == 'r' and text:sub(i + 1, i + 1) == '"' then
      raw = row
      i = i + 1
    elseif ch == '"' or ch == "'" then
      quote = ch
    elseif ch == 'i' and text:find('^%f[%w_]if%f[^%w_]', i) then
      inline = true
    elseif closing[ch] then
      -- A row like "b)||(" continues the group that just closed.
      stack = { close = closing[ch], row = first, outer = stack }
    elseif stack and ch == stack.close then
      first, stack = math.min(first, stack.row), stack.outer
    end
    i = i + 1
  end
  if not raw and not text:find('%S') then return prev end
  local code = vim.trim(text)
  return {
    row = first,
    raw = raw,
    stack = stack,
    open = (stack and stack.row == first) or code:find(':$') or code:find('[^=<>!]=$'),
    empty_struct = code:find('%f[%w_]struct%f[^%w_]'),
    inline = inline or code:find('^}') or code:find('^elif%f[^%w_]'),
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
  return state[row - 1]
end

function M.get(row)
  local line = vim.trim(vim.fn.getline(row))
  if line:sub(1, 2) == '//' then return -1 end
  local prev = preceding(row)
  if not prev then return 0 end
  if prev.raw then return -1 end

  local step, base = vim.fn.shiftwidth(), vim.fn.indent(prev.row)
  local close = line:sub(1, 1)
  if prev.stack and close == prev.stack.close then return vim.fn.indent(prev.stack.row) end
  -- Preserve existing dedents and hand-aligned continuations during =.
  -- Reindenting a nested branch can change which 'if' owns the 'else'.
  if line ~= '' and (vim.fn.indent(row) ~= base or prev.stack or prev.empty_struct) then return -1 end
  if line == 'else' or line == 'elif' then
    return prev.inline and base or math.max(0, base - step)
  end
  return prev.open and base + step or base
end

return M

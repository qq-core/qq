-- nvim --headless --clean -l editors/nvim/test/commands.lua
local api = vim.api
vim.opt.runtimepath:prepend(vim.fn.fnamemodify(debug.getinfo(1, 'S').source:sub(2), ':p:h:h'))
vim.cmd('filetype plugin indent on')
vim.cmd('runtime ftdetect/qq.lua')
require('qq').setup({ lsp = false })

local dir = vim.fn.tempname() .. ' qq'
local main, helper = dir .. '/main.qq', dir .. '/helper.qq'
local function test()
  vim.fn.mkdir(dir)
  vim.fn.writefile({ 'import helper', 'main() uint: helper.twice(3)' }, main)
  vim.fn.writefile({ 'pub twice(n uint) uint:', ' mistaken(n)' }, helper)
  vim.cmd.edit(vim.fn.fnameescape(main))
  local owner = api.nvim_get_current_win()
  vim.cmd.vsplit()
  local other = api.nvim_get_current_win()
  vim.cmd('silent lvimgrep /main/j %')
  local search = vim.fn.getloclist(other)

  -- Both splits show the same buffer while the command runs.
  api.nvim_set_current_win(owner)
  vim.cmd.QqCheck()
  api.nvim_set_current_win(other)
  assert(vim.wait(5000, function()
    return #vim.fn.getloclist(owner) > 0 or vim.bo.buftype == 'quickfix'
  end), 'qq check did not return')
  assert(api.nvim_get_current_win() == other and #api.nvim_list_wins() == 2, 'qq check moved focus')
  assert(vim.deep_equal(search, vim.fn.getloclist(other)), 'qq check replaced a search in another split')
  local item = assert(vim.fn.getloclist(owner)[1])
  local path_opts = { expand_env = false }
  assert(vim.fs.normalize(api.nvim_buf_get_name(item.bufnr), path_opts) == vim.fs.normalize(helper, path_opts),
    'wrong qq diagnostic file')
  assert(item.lnum == 2 and item.col == 2, 'wrong qq diagnostic position')

  local message
  vim.notify = function(text) message = text end
  api.nvim_set_current_win(owner)
  vim.cmd('QqView js')
  api.nvim_set_current_win(other)
  assert(vim.wait(5000, function() return message or #api.nvim_list_wins() > 2 end), 'qq view did not return')
  assert(api.nvim_get_current_win() == other and #api.nvim_list_wins() == 2, 'qq view opened in another split')
  assert(message:find('ignoring view result', 1, true), message)

  -- Return the first check last. Each split owns its own location list.
  local pending = {}
  vim.system = function(_, _, callback) pending[#pending + 1] = callback end
  api.nvim_set_current_win(owner)
  vim.cmd.QqCheck()
  vim.cmd.QqCheck()
  api.nvim_set_current_win(other)
  vim.cmd.QqCheck()
  api.nvim_set_current_win(owner)
  local function reply(index, data)
    pending[index]({ signal = 0, code = data.ok and 0 or 1, stdout = vim.json.encode(data) })
  end
  local warning = { file = helper, line = 2, col = 2, msg = 'check the return value', level = 'warning' }
  reply(3, { ok = true, warnings = { warning } })
  reply(2, { ok = true })
  reply(1, { ok = false, errors = { { file = helper, line = 2, col = 2, msg = 'old error' } } })
  local drained = false
  vim.schedule(function() drained = true end)
  assert(vim.wait(5000, function() return drained end))
  assert(#vim.fn.getloclist(owner) == 0 and api.nvim_get_current_win() == owner, 'stale check result')
  local issue = assert(vim.fn.getloclist(other)[1], 'missing warning in the second split')
  assert(issue.type == 'W' and issue.text:find(warning.msg, 1, true))
end

local notify, system = vim.notify, vim.system
local ok, err = pcall(test)
vim.notify, vim.system = notify, system
vim.fn.delete(dir, 'rf')
assert(ok, err)
print('qq split commands passed')

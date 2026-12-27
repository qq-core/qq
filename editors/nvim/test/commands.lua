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
  assert(api.nvim_buf_get_name(item.bufnr) == helper and item.lnum == 2 and item.col == 2)

  local message
  vim.notify = function(text) message = text end
  api.nvim_set_current_win(owner)
  vim.cmd('QqView js')
  api.nvim_set_current_win(other)
  assert(vim.wait(5000, function() return message or #api.nvim_list_wins() > 2 end), 'qq view did not return')
  assert(api.nvim_get_current_win() == other and #api.nvim_list_wins() == 2, 'qq view opened in another split')
  assert(message:find('ignoring view result', 1, true), message)
end

local notify = vim.notify
local ok, err = pcall(test)
vim.notify = notify
vim.fn.delete(dir, 'rf')
assert(ok, err)
print('qq split commands passed')

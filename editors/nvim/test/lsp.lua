-- nvim --headless --clean -l editors/nvim/test/lsp.lua
local api = vim.api
vim.opt.runtimepath:prepend(vim.fn.fnamemodify(debug.getinfo(1, 'S').source:sub(2), ':p:h:h'))
vim.cmd('filetype plugin indent on')
vim.cmd('runtime ftdetect/qq.lua')
local dir = vim.fn.tempname() .. ' qq'
local src = dir .. '/main.qq'
local lines = { 'double(n uint) uint: n+n', 'main() uint: double(2)' }
assert(vim.fn.mkdir(dir, 'p') == 1)
vim.fn.writefile(lines, src)

local function test()
  vim.cmd.edit(vim.fn.fnameescape(src))
  local client
  assert(vim.wait(10000, function()
    client = vim.lsp.get_clients({ name = 'qq', bufnr = 0 })[1]
    return client and client.initialized
  end), 'qq lsp did not start')

  -- Both rename and quick fixes require versioned workspace edits.
  assert(client:supports_method('textDocument/rename') and client:supports_method('textDocument/codeAction'))
  local params = {
    textDocument = vim.lsp.util.make_text_document_params(),
    position = { line = 0, character = 1 },
    newName = 'twice',
  }
  local reply = assert(client:request_sync('textDocument/rename', params, 5000, 0))
  assert(reply.result, vim.inspect(reply))
  vim.lsp.util.apply_workspace_edit(reply.result, client.offset_encoding)
  assert(vim.fn.getline(1) == 'twice(n uint) uint: n+n' and vim.fn.getline(2) == 'main() uint: twice(2)')

  api.nvim_buf_set_lines(0, 1, -1, false, { 'main() uint:', '     twice(2)' })
  vim.cmd.QqFmt()
  assert(vim.fn.getline(3) == ' twice(2)')
  assert(vim.deep_equal(vim.fn.readfile(src), lines), 'a buffer edit wrote the source file')
end

local ok, err = pcall(test)
vim.fn.delete(dir, 'rf')
assert(ok, err)
print('qq language server passed')

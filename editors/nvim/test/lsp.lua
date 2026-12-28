-- nvim --headless --clean -l editors/nvim/test/lsp.lua
local api = vim.api
vim.opt.runtimepath:prepend(vim.fn.fnamemodify(debug.getinfo(1, 'S').source:sub(2), ':p:h:h'))
vim.cmd('filetype plugin indent on')
vim.cmd('runtime ftdetect/qq.lua')
local dir = vim.fn.tempname() .. ' qq'
local src = dir .. '/main.qq'
local lines = { 'double(n uint) uint: n+n', 'main() uint: double(2)' }
assert(vim.fn.mkdir(dir .. '/src', 'p') == 1)
vim.fn.writefile({ 'name = "first"' }, dir .. '/qq.toml')
vim.fn.writefile(lines, src)

local function attached(root)
  local client
  assert(vim.wait(10000, function()
    client = vim.lsp.get_clients({ name = 'qq', bufnr = 0 })[1]
    return client and client.initialized
  end), 'qq lsp did not start')

  assert(client.id == vim.b.qq_lsp_id, 'wrong qq client')
  local path_opts = { expand_env = false }
  assert(vim.fs.normalize(client.config.root_dir, path_opts) == vim.fs.normalize(root, path_opts), 'wrong qq workspace')
  return client
end

local function save_as(path)
  vim.cmd.saveas({ args = { vim.fn.fnameescape(path) }, mods = { silent = true } })
end

local function test()
  vim.cmd.edit(vim.fn.fnameescape(src))
  local first = api.nvim_get_current_buf()
  local client = attached(dir)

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

  -- With the filetype already set, :write names the buffer without another FileType event.
  vim.cmd('hide enew')
  vim.bo.filetype = 'qq'
  api.nvim_buf_set_lines(0, 0, -1, false, lines)
  vim.cmd.write({ args = { vim.fn.fnameescape(dir .. '/draft.qq') }, mods = { silent = true } })
  assert(vim.b.qq_lsp_id == client.id, 'first write did not join the workspace')
  local detached = false
  api.nvim_create_autocmd('LspDetach', { buffer = 0, callback = function() detached = true end })
  save_as(dir .. '/src/renamed.qq')
  assert(not detached and attached(dir).id == client.id, 'a rename detached the workspace client')

  local other = dir .. '/other'
  vim.fn.mkdir(other)
  vim.fn.writefile({ 'name = "second"' }, other .. '/qq.toml')
  save_as(other .. '/moved.qq')
  local moved = attached(other)
  assert(moved.id ~= client.id and not vim.lsp.buf_is_attached(0, client.id))
  assert(vim.lsp.buf_is_attached(first, client.id), 'moving a buffer detached a sibling')

  -- A second :saveas can leave a diagnostic from the first workspace after the edit is fixed.
  vim.fn.setline(2, 'main() uint: doublz(2)')
  save_as(other .. '/checked.qq')
  local ns = vim.lsp.diagnostic.get_namespace(moved.id)
  assert(vim.wait(5000, function() return #vim.diagnostic.get(0, { namespace = ns }) == 1 end))
  vim.fn.setline(2, lines[2])
  assert(vim.wait(5000, function() return #vim.diagnostic.get(0) == 0 end), 'stale diagnostic from another workspace')
  vim.cmd('silent write')

  vim.lsp.buf_detach_client(0, moved.id)
  save_as(dir .. '/detached.qq')
  assert(not vim.b.qq_lsp_id, 'saving restarted a detached client')

  -- Format unsaved edits through an externally configured qq language server.
  local external = assert(vim.lsp.start({ name = 'qq_ls', cmd = { 'qq', 'lsp' }, root_dir = dir }))
  assert(vim.wait(5000, function()
    local server = vim.lsp.get_client_by_id(external)
    return server and server.initialized
  end))
  api.nvim_buf_set_lines(0, 1, -1, false, { 'main() uint:', '     double(2)' })
  vim.cmd.QqFmt()
  assert(vim.fn.getline(3) == ' double(2)', 'QqFmt ignored a user-managed qq server')
  assert(vim.deep_equal(vim.fn.readfile(dir .. '/detached.qq'), lines))
  vim.lsp.buf_detach_client(0, external)

  vim.bo.filetype = 'qq'
  assert(vim.b.qq_lsp_id == client.id)
  vim.bo.filetype = 'text'
  assert(not vim.lsp.buf_is_attached(0, client.id))
  save_as(other .. '/plain.txt')
  assert(not vim.b.qq_lsp_id, 'stale save handler after changing filetype')
end

local ok, err = pcall(test)
vim.fn.delete(dir, 'rf')
assert(ok, err)
print('qq language server passed')

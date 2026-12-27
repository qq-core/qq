local M = {}

function M.start(cmd, root)
  -- Let users who already run qq through vim.lsp.enable keep their client.
  if #vim.lsp.get_clients({ bufnr = 0, name = 'qq' }) > 0 then return end
  vim.b.qq_lsp_id = vim.lsp.start({
    name = 'qq',
    cmd = { cmd, 'lsp' },
    root_dir = root,
    cmd_cwd = root,
    -- Neovim 0.11 and 0.12 apply versioned edits but omit this flag.
    -- qq needs it to offer rename and quick fixes.
    capabilities = { workspace = { workspaceEdit = { documentChanges = true } } },
  })
end

function M.stop()
  local id = vim.b.qq_lsp_id
  if id and vim.lsp.buf_is_attached(0, id) then
    vim.lsp.buf_detach_client(0, id)
  end
  vim.b.qq_lsp_id = nil
end

function M.format()
  local clients = vim.lsp.get_clients({ name = 'qq', bufnr = 0, method = 'textDocument/formatting' })
  if not clients[1] then return false end
  vim.lsp.buf.format({ id = clients[1].id, timeout_ms = 5000 })
  return true
end

return M

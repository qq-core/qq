local api = vim.api
local M = {}
local group = api.nvim_create_augroup('qq.lsp', { clear = false })

local function clear(buf)
  api.nvim_clear_autocmds({ group = group, buffer = buf })
  vim.b[buf].qq_lsp_id = nil
end

-- Neovim 0.12 can send :saveas to clients attached to other projects.
-- Keep clears and diagnostics for files without their own qq client.
local function publish(err, result, ctx, ...)
  if result and #result.diagnostics > 0 then
    local owner = vim.b[vim.uri_to_bufnr(result.uri)].qq_lsp_id
    if owner and owner ~= ctx.client_id then return end
  end
  return vim.lsp.handlers[ctx.method](err, result, ctx, ...)
end

function M.start(cmd, root)
  -- Leave user-managed clients alone, even during initialization.
  if vim.lsp.is_enabled and vim.lsp.is_enabled('qq') then return end
  if #vim.lsp.get_clients({ bufnr = 0, name = 'qq', _uninitialized = true }) > 0 then return end
  local path = api.nvim_buf_get_name(0)
  local dir = root()
  local id = vim.lsp.start({
    name = 'qq',
    cmd = { cmd, 'lsp' },
    root_dir = dir,
    cmd_cwd = dir,
    handlers = { ['textDocument/publishDiagnostics'] = publish },
    -- Neovim 0.11 and 0.12 apply versioned edits but omit this flag.
    -- qq needs it to offer rename and quick fixes.
    capabilities = { workspace = { workspaceEdit = { documentChanges = true } } },
  })
  if not id then return end
  vim.b.qq_lsp_id = id

  -- Run after Neovim has sent didClose for the old name.
  api.nvim_create_autocmd({ 'BufWritePost', 'LspDetach' }, {
    group = group, buffer = 0,
    callback = function(ev)
      if ev.event == 'LspDetach' then
        if ev.data.client_id == id then clear(ev.buf) end
        return
      end
      local saved = api.nvim_buf_get_name(0)
      if saved == path then return end
      path = saved
      if root() == dir then return end
      M.stop()
      M.start(cmd, root)
    end,
  })
end

function M.stop()
  local id = vim.b.qq_lsp_id
  clear(0)
  if id and vim.lsp.buf_is_attached(0, id) then
    vim.lsp.buf_detach_client(0, id)
  end
end

function M.format()
  -- A user-managed client can register qq lsp under another name.
  for _, client in ipairs(vim.lsp.get_clients({ bufnr = 0, method = 'textDocument/formatting' })) do
    if client.name == 'qq' or (client.server_info or {}).name == 'qqc-lsp' then
      vim.lsp.buf.format({ id = client.id, timeout_ms = 5000 })
      return true
    end
  end
  return false
end

return M

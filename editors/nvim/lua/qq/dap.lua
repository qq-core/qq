local M = {}

function M.setup(cmd, root)
  local ok, dap = pcall(require, 'dap')
  if not ok then return end
  dap.adapters.qq = dap.adapters.qq or {
    type = 'executable',
    command = cmd,
    args = { 'dap' },
  }
  dap.configurations.qq = dap.configurations.qq or {
    {
      name = 'Launch qq file',
      type = 'qq',
      request = 'launch',
      program = '${file}',
      cwd = root,
    },
  }
end

return M

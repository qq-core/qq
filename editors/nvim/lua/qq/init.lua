local api = vim.api
local M = {}
local opts = { cmd = 'qq', lsp = true, dap = true, treesitter = true }

function M.setup(config)
  opts = vim.tbl_extend('force', opts, config or {})
end

-- Resolve this at launch, even when an adapter is shared across projects.
local function root()
  return vim.fs.root(0, 'qq.toml') or vim.fs.root(0, '.git') or vim.fs.dirname(api.nvim_buf_get_name(0))
end

local function warn(message)
  vim.notify('qq: ' .. message, vim.log.levels.WARN)
end

local function terminal(argv)
  local cwd = root()
  vim.cmd('botright new')
  vim.bo.bufhidden = 'wipe'
  if vim.fn.jobstart(argv, { term = true, cwd = cwd }) <= 0 then
    vim.cmd.close()
    warn('could not start ' .. argv[1])
  end
end

local function lines(text)
  return vim.split(text:gsub('\n$', ''), '\n', { plain = true })
end

local function show_check(result, win)
  local ok, data = pcall(vim.json.decode, result.stdout)
  if not ok or type(data) ~= 'table' then return warn(result.stderr) end
  local items = {}
  local diagnostics = vim.list_extend(data.errors or {}, data.warnings or {})
  for _, error in ipairs(diagnostics) do
    items[#items + 1] = {
      filename = error.file,
      lnum = error.line,
      col = error.col,
      text = (error.code or '') .. ' ' .. error.msg,
      type = error.level == 'warning' and 'W' or 'E',
    }
  end
  vim.fn.setloclist(win, {}, ' ', { title = 'qq check', items = items })
  if #items > 0 then
    if api.nvim_get_current_win() == win then vim.cmd.lopen() end
  elseif data.ok then
    vim.notify('qq check passed')
  else
    warn(result.stderr)
  end
end

local styles = { python = 'python', js = 'typescript', go = 'go' }

local function show_view(text, style)
  vim.cmd('rightbelow vnew')
  vim.bo.buftype = 'nofile'
  vim.bo.bufhidden = 'wipe'
  vim.bo.swapfile = false
  vim.bo.modeline = false
  api.nvim_buf_set_lines(0, 0, -1, false, lines(text))
  vim.bo.modifiable = false
  vim.bo.readonly = true
  -- Set only the syntax so the view won't launch another language server.
  vim.bo.syntax = styles[style]
  vim.keymap.set('n', 'q', '<cmd>close<cr>', { buffer = true, silent = true })
end

-- An imported file can change between checks without changing this buffer.
local pending_checks = {}

local function collect(argv, handle)
  local win = api.nvim_get_current_win()
  local buf, tick = api.nvim_get_current_buf(), api.nvim_buf_get_changedtick(0)
  if argv[2] == 'check' then pending_checks[win] = argv end
  vim.system(argv, { cwd = root(), text = true }, vim.schedule_wrap(function(result)
    if argv[2] == 'check' then
      if pending_checks[win] ~= argv then return end
      pending_checks[win] = nil
    end
    if not api.nvim_win_is_valid(win) or api.nvim_win_get_buf(win) ~= buf
      or api.nvim_buf_get_changedtick(buf) ~= tick or api.nvim_buf_get_name(buf) ~= argv[#argv]
      or vim.bo[buf].filetype ~= 'qq' then
      return warn('buffer changed, ignoring ' .. argv[2] .. ' result')
    end
    if argv[2] ~= 'check' and api.nvim_get_current_win() ~= win then
      return warn('window changed, ignoring ' .. argv[2] .. ' result')
    end
    if result.signal ~= 0 then return warn(argv[2] .. ' interrupted') end
    if argv[2] ~= 'check' and result.code ~= 0 then return warn(result.stderr) end
    handle(result, win)
  end))
end

local function invoke(command, args)
  if command == 'fmt' then
    if not vim.bo.modifiable then return warn('the buffer is read-only') end
    if require('qq.lsp').format() then return end
  end
  local cmd = vim.fn.exepath(opts.cmd)
  if cmd == '' then return warn('executable not found: ' .. opts.cmd) end
  local path = api.nvim_buf_get_name(0)
  if vim.bo.modified or vim.fn.filereadable(path) ~= 1 then
    return warn('write the file before running qq ' .. command)
  end
  if command == 'run' then
    local argv = { cmd, 'run', path }
    if #args.fargs > 0 then
      table.insert(argv, '--')
      vim.list_extend(argv, args.fargs)
    end
    terminal(argv)
  elseif command == 'test' then
    local argv = { cmd, 'test', path }
    if args.args ~= '' then vim.list_extend(argv, { '-k', args.args }) end
    terminal(argv)
  elseif command == 'check' then
    collect({ cmd, 'check', '--json', path }, show_check)
  elseif command == 'fmt' then
    collect({ cmd, 'fmt', path }, function(result)
      local formatted = lines(result.stdout)
      if vim.deep_equal(formatted, api.nvim_buf_get_lines(0, 0, -1, false)) then return end
      local view = vim.fn.winsaveview()
      api.nvim_buf_set_lines(0, 0, -1, false, formatted)
      vim.fn.winrestview(view)
    end)
  elseif command == 'view' then
    local style = args.args == '' and 'python' or args.args
    if not styles[style] then return warn('choose python, js or go') end
    collect({ cmd, 'view', '--style', style, path }, function(result)
      show_view(result.stdout, style)
    end)
  end
end

local commands = {
  Run = { nargs = '*', desc = 'Run the saved qq file with optional arguments' },
  Test = { nargs = '?', desc = 'Test the saved qq file with an optional filter' },
  Fmt = { desc = 'Format the qq buffer' },
  Check = { desc = 'Check the saved qq file' },
  View = {
    nargs = '?',
    desc = 'Open a read-only Python, JavaScript or Go view',
    complete = function() return { 'python', 'js', 'go' } end,
  },
}

local function start_parser()
  if vim.treesitter.language.add('qq') then
    vim.treesitter.start()
    vim.b.qq_treesitter = true
  end
end

-- Naming a buffer with :write clears its buffer-local autocmds before BufWritePost.
api.nvim_create_autocmd('BufWritePost', {
  group = api.nvim_create_augroup('qq.first_write', {}),
  callback = function()
    local cmd = vim.b.qq_lsp_pending
    if cmd then
      vim.b.qq_lsp_pending = nil
      if opts.lsp then require('qq.lsp').start(cmd, root) end
    end
  end,
})

function M.attach()
  for name, spec in pairs(commands) do
    api.nvim_buf_create_user_command(0, 'Qq' .. name, function(args) invoke(name:lower(), args) end, spec)
  end
  if opts.treesitter then
    local ok, err = pcall(start_parser)
    if not ok then warn(err) end
  end
  local cmd = vim.fn.exepath(opts.cmd)
  if cmd == '' then return end
  if opts.dap then require('qq.dap').setup(cmd, root) end
  if opts.lsp then
    if api.nvim_buf_get_name(0) == '' then
      vim.b.qq_lsp_pending = cmd
    else
      require('qq.lsp').start(cmd, root)
    end
  end
end

function M.detach()
  vim.b.qq_lsp_pending = nil
  for name in pairs(commands) do
    pcall(api.nvim_buf_del_user_command, 0, 'Qq' .. name)
  end
  if vim.b.qq_treesitter then
    vim.treesitter.stop()
    vim.b.qq_treesitter = nil
  end
  require('qq.lsp').stop()
end

return M

if vim.b.did_ftplugin or vim.bo.buftype ~= '' then return end
vim.b.did_ftplugin = 1

vim.bo.expandtab = true
vim.bo.shiftwidth = 1
vim.bo.softtabstop = -1
vim.bo.commentstring = '// %s'
vim.bo.comments = ':///,://'
vim.opt_local.formatoptions:append({ 'r', 'o' })

vim.b.undo_ftplugin = [[setlocal expandtab< shiftwidth< softtabstop< commentstring< comments< formatoptions<
lua require('qq').detach()]]
require('qq').attach()

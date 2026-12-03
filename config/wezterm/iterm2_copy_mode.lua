-- iTerm2-style keyboard copy mode for WezTerm, matching tmux/copy-mode.conf.
--
-- iTerm2 enters copy mode with Shift-Cmd-C and copies with Cmd-C. On a PC
-- keyboard the key next to the space bar is Alt, so on Linux these become
-- Alt-Shift-C and Alt-C; on macOS they stay Shift-Cmd-C and Cmd-C.
--
-- The same key works inside and outside tmux: when the pane's foreground
-- program is tmux, the key goes through to tmux, whose copy mode has the
-- scrollback (tmux/copy-mode.conf); otherwise WezTerm's own copy mode opens.
--
-- WezTerm always draws its copy mode cursor as a steady block, so copy mode
-- shows itself by colour instead: the cursor turns orange until it closes.
--
-- Usage, after the rest of the config has set config.colors and config.keys:
--   require('iterm2_copy_mode').apply(config)

local wezterm = require 'wezterm'
local act = wezterm.action

local M = {}

M.cursor_colour = '#ff8700'

local function in_tmux(pane)
  local name = pane:get_foreground_process_name() or ''
  return name:match('[^/\\]+$') == 'tmux'
end

-- Recolour (on) or restore (off) the cursor of a window. The flag lives in
-- wezterm.GLOBAL so that it survives config reloads.
local function set_cursor(window, base_colors, on)
  local flag = 'iterm2_copy_mode_cursor_' .. tostring(window:window_id())
  if (wezterm.GLOBAL[flag] == true) == on then
    return
  end
  local overrides = window:get_config_overrides() or {}
  if on then
    local colors = {}
    for k, v in pairs(base_colors or {}) do
      colors[k] = v
    end
    colors.cursor_bg = M.cursor_colour
    colors.cursor_border = M.cursor_colour
    colors.cursor_fg = '#ffffff'
    overrides.colors = colors
  else
    overrides.colors = nil
  end
  window:set_config_overrides(overrides)
  wezterm.GLOBAL[flag] = on
end

-- wezterm.gui.default_key_tables() names keys as 'mapped:y', 'mapped: ' and so
-- on, while a config names them 'y' and 'Space'; compare them the same way.
local key_aliases = { [' '] = 'Space', ['\t'] = 'Tab', ['\r'] = 'Enter', ['\27'] = 'Escape' }

local function key_id(k)
  local key = k.key:gsub('^mapped:', '')
  return (k.mods or 'NONE') .. ':' .. (key_aliases[key] or key)
end

-- defaults with every key that overrides also binds replaced, plus the rest
-- of overrides appended.
local function merge(defaults, overrides)
  local pending, out = {}, {}
  for _, k in ipairs(overrides) do
    pending[key_id(k)] = k
  end
  for _, k in ipairs(defaults) do
    local id = key_id(k)
    if pending[id] then
      table.insert(out, pending[id])
      pending[id] = nil
    else
      table.insert(out, k)
    end
  end
  for _, k in ipairs(overrides) do
    if pending[key_id(k)] then
      table.insert(out, k)
    end
  end
  return out
end

function M.apply(config)
  local mod = wezterm.target_triple:find('darwin') and 'CMD' or 'ALT'
  local base_colors = config.colors

  local function closing(action)
    return act.Multiple {
      wezterm.action_callback(function(window, _)
        set_cursor(window, base_colors, false)
      end),
      action,
    }
  end

  local close = closing(act.Multiple { act.ScrollToBottom, act.CopyMode 'Close' })
  local copy_and_close = closing(act.Multiple {
    act.CopyTo 'ClipboardAndPrimarySelection',
    act.ScrollToBottom,
    act.CopyMode 'Close',
  })

  -- Space and v toggle a character selection, as in iTerm2.
  local function toggle_selection(mode)
    return wezterm.action_callback(function(window, pane)
      local selected = window:get_selection_text_for_pane(pane)
      if selected ~= nil and selected ~= '' then
        window:perform_action(act.Multiple { act.ClearSelection, act.CopyMode 'ClearSelectionMode' }, pane)
      else
        window:perform_action(act.CopyMode { SetSelectionMode = mode }, pane)
      end
    end)
  end

  local enter = wezterm.action_callback(function(window, pane)
    if in_tmux(pane) then
      -- tmux binds Alt-Shift-C (M-C) to its own copy mode.
      window:perform_action(act.SendString '\x1bC', pane)
    else
      set_cursor(window, base_colors, true)
      window:perform_action(act.ActivateCopyMode, pane)
    end
  end)

  config.keys = config.keys or {}
  table.insert(config.keys, { mods = mod .. '|SHIFT', key = 'C', action = enter })
  table.insert(config.keys, { mods = mod, key = 'C', action = enter })

  -- WezTerm's default copy mode keys already follow iTerm2 for moving and
  -- selecting; these add or change the rest.
  local overrides = {
    { mods = mod .. '|SHIFT', key = 'C', action = close },
    { mods = mod, key = 'C', action = close },
    { mods = 'NONE', key = 'Escape', action = close },
    { mods = 'NONE', key = 'q', action = close },
    { mods = 'CTRL', key = 'c', action = close },
    { mods = 'CTRL', key = 'g', action = close },
    { mods = 'NONE', key = 'y', action = copy_and_close },
    { mods = 'CTRL', key = 'k', action = copy_and_close },
    { mods = mod, key = 'c', action = copy_and_close },
    { mods = 'NONE', key = 'Space', action = toggle_selection 'Cell' },
    { mods = 'NONE', key = 'v', action = toggle_selection 'Cell' },
    { mods = 'CTRL', key = 'Space', action = act.Multiple { act.ClearSelection, act.CopyMode 'ClearSelectionMode' } },
    { mods = 'NONE', key = '[', action = act.CopyMode { MoveBackwardZoneOfType = 'Prompt' } },
    { mods = 'NONE', key = ']', action = act.CopyMode { MoveForwardZoneOfType = 'Prompt' } },
  }
  if wezterm.gui then
    config.key_tables = config.key_tables or {}
    config.key_tables.copy_mode = merge(wezterm.gui.default_key_tables().copy_mode, overrides)
  end

  -- Copy mode can also close in ways that skip the keys above (for example a
  -- config reload); put the cursor back whenever copy mode is no longer active.
  wezterm.on('update-status', function(window, _)
    if window:active_key_table() ~= 'copy_mode' then
      set_cursor(window, base_colors, false)
    end
  end)
end

return M

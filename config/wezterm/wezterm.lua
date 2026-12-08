-- https://wezfurlong.org/wezterm/config/files.html

-- Note: If you are using nightly, use the following command to upgrade
-- $ brew upgrade --cask wezterm-nightly --no-quarantine --greedy-latest

-- Pull in the wezterm API
local wezterm = require 'wezterm'

-- This table will hold the configuration.
local config = {}
local M = {}

-- In newer versions of wezterm, use the config_builder which will
-- help provide clearer error messages
if wezterm.config_builder then
  config = wezterm.config_builder()
end


-- Config starts!
-- https://wezfurlong.org/wezterm/config/lua/config/index.html

function M.setup_general()
  config.term = 'wezterm'
end

function M.setup_appearances()
  -- Appearances: https://wezfurlong.org/wezterm/config/appearance.html
  config.adjust_window_size_when_changing_font_size = false
  config.hide_tab_bar_if_only_one_tab = true
  config.window_padding = {  -- in pixels
    left = 5, right = 5,
    top = 8, bottom = 8,
  }
end

function M.setup_fonts()
  -- Fonts: https://wezfurlong.org/wezterm/config/fonts.html
  -- $ wezterm ls-fonts --text "(Unicode)" to test font fallback
  config.font = wezterm.font_with_fallback {
    { family = 'JetBrainsMono Nerd Font Mono', weight = 'Regular' },
    { family = 'JetBrainsMono NFM', weight = 'Regular' }, -- v3.1.0 only
    'Hack Nerd Font Mono',
    'Apple SD Gothic Neo',  -- for Korean (한글) letters
    'Apple Color Emoji',  -- Use macOS emoji, not Noto Color Emoji
    'Menlo',  -- Some unicodes as fallback
  }
  -- Customize fonts for bold, italic, bold_italic, etc.
  -- https://wezfurlong.org/wezterm/config/lua/config/font_rules.html
  config.font_rules = {
    {
      intensity = 'Bold',
      italic = false,
      font = wezterm.font_with_fallback {
        { family = 'JetBrainsMono Nerd Font Mono', weight = 'Bold' },
      }
    },
  }

  config.cell_width = 0.85
  config.line_height = 0.89
  config.font_size = 18
  -- No ligatures
  config.harfbuzz_features = { 'calt=0', 'clig=0', 'liga=0' }
end

function M.setup_keys()
  -- https://wezfurlong.org/wezterm/config/default-keys.html
  -- To see default keymaps list: $ wezterm show-keys --lua
  local act = wezterm.action
  config.keys = {
    -- Toggle fullscreen: not cmd-Enter, use cmd-Enter
    { mods = 'ALT', key = 'Enter', action = act.DisableDefaultAssignment },
    { mods = 'CMD', key = 'Enter', action = act.ToggleFullScreen },
    -- Fix S-Enter for wezterm+tmux
    { mods = 'SHIFT', key = 'Enter', action = act.SendString('\x1b[13;2u') },
  }

  -- https://wezfurlong.org/wezterm/config/lua/config/use_ime.html
  -- See https://github.com/wez/wezterm/issues/4061
  -- When using macOS IME (true), successive key repeat will get stuck
  -- unless the ApplePressAndHoldEnabled option is turned off.
  -- When turning off `use_ime`, key repeat will work but CJK input will be broken.
  config.use_ime = true

  -- https://wezfurlong.org/wezterm/config/keyboard-concepts.html#dead-keys
  config.use_dead_keys = false
end

function M.setup_misc()
  config.scrollback_lines = 10000
end

-- Debugging mode
function M.setup_debug()
  if false then
    config.debug_key_events = true
  end
end


-- Linux: the look and keys of the GNOME Terminal profile that WezTerm replaces
-- there, so that switching terminals changes as little as possible.
local function linux_overrides()
  local act = wezterm.action
  -- Hosts reached over ssh (robots, servers) know xterm-256color, not wezterm.
  config.term = 'xterm-256color'
  -- GNOME Terminal starts a plain (non-login) shell; WezTerm would use -l.
  config.default_prog = { os.getenv('SHELL') or '/usr/bin/zsh' }
  -- Keep the desktop's ssh-agent (GNOME keyring) in SSH_AUTH_SOCK, as GNOME
  -- Terminal does, instead of WezTerm's own agent proxy socket.
  config.mux_enable_ssh_agent = false

  -- GNOME Terminal used the system monospace font, Ubuntu Sans Mono 13.
  config.font = wezterm.font_with_fallback {
    'Ubuntu Sans Mono',
    'JetBrainsMono Nerd Font Mono',  -- p10k icons
    'Noto Sans Mono CJK KR',  -- for Korean (한글) letters
  }
  config.font_rules = {}
  config.font_size = 13
  config.cell_width = 1.0
  config.line_height = 1.0

  -- GNOME Terminal's colours here: Ubuntu's aubergine theme and the profile's
  -- palette. The selection uses the same blue as tmux's copy mode (mode-style
  -- in tmux.conf).
  config.colors = {
    foreground = '#ffffff',
    background = '#300a24',
    cursor_bg = '#ffffff',
    cursor_fg = '#300a24',
    cursor_border = '#ffffff',
    selection_bg = '#0087af',
    selection_fg = '#ffffff',
    ansi = { '#171421', '#c01c28', '#26a269', '#a2734c', '#12488b', '#a347ba', '#2aa1b3', '#d0cfcc' },
    brights = { '#5e5c64', '#f66151', '#33da7a', '#e9ad0c', '#2a7bde', '#c061cb', '#33c7de', '#ffffff' },
  }
  config.bold_brightens_ansi_colors = 'No'
  -- The GNOME cursor blinks; blink on and off without fading.
  config.default_cursor_style = 'BlinkingBlock'
  config.cursor_blink_ease_in = 'Constant'
  config.cursor_blink_ease_out = 'Constant'

  -- GNOME on Wayland draws no title bar for WezTerm, so show minimise,
  -- maximise and close buttons in a tab bar that is always there.
  config.window_decorations = 'INTEGRATED_BUTTONS|RESIZE'
  config.hide_tab_bar_if_only_one_tab = false

  -- GNOME Terminal shortcuts of this profile. Ctrl+PageUp/PageDown and
  -- Ctrl+Shift+C/V are WezTerm defaults already.
  table.insert(config.keys, { mods = 'CTRL', key = 't', action = act.SpawnTab 'CurrentPaneDomain' })
  table.insert(config.keys, { mods = 'CTRL', key = 'w', action = act.CloseCurrentTab { confirm = true } })
  table.insert(config.keys, { mods = 'CTRL|SHIFT', key = 'T', action = act.SpawnWindow })
end


-- Invoke all the M.setup_xxx functions.
for key, _ in pairs(M) do
  if string.sub(key, 1, 5) == 'setup' then
    M[key]()
  end
end

-- After every setup_xxx (pairs() visits them in no fixed order), so these win.
if wezterm.target_triple:find('linux') then
  linux_overrides()
end

-- iTerm2-style copy mode: Alt-Shift-C on Linux, Shift-Cmd-C on macOS, inside
-- and outside tmux. Uses config.colors and config.keys from above. The module
-- comes from github.com/leekyungmoon/linux-terminal-copy-mode, which
-- install.py installs; without it WezTerm keeps its own copy mode keys.
local data_home = os.getenv('XDG_DATA_HOME')
if not data_home or data_home:sub(1, 1) ~= '/' then
  data_home = wezterm.home_dir .. '/.local/share'
end
package.path = data_home .. '/linux-terminal-copy-mode/wezterm/?.lua;' .. package.path
local found, copy_mode = pcall(require, 'iterm2_copy_mode')
if found then
  copy_mode.apply(config)
end

return config

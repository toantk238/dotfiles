#!/usr/bin/env bash
# tmux `prefix + T` sesh picker (bound in .tmux.conf.local).
# Running sessions are listed A-Z (case-insensitive, by name, after the icon);
# the cursor starts on the session after the current one, wrapping to the first.
#   sesh-tmux-pick          open the picker and connect to the choice
#   sesh-tmux-pick --list   print the sorted running sessions (fzf ctrl-t reload)
set -o pipefail

self=$(readlink -f "$0")

list_tmux() {
  sesh list -t --icons | sort -f -k2
}

if [[ $1 == --list ]]; then
  list_tmux
  exit
fi

list=$(list_tmux)
current=$(tmux display-message -p '#S' 2>/dev/null)
# Lines are "<icon> <name>": strip the icon to compare names.
pos=$(printf '%s\n' "$list" | awk -v cur="$current" '
  { name = $0; sub(/^[^ ]* /, "", name) }
  name == cur { found = NR; next }
  found && !pos { pos = NR }
  END { if (found) print (pos ? pos : 1) }')

pos_bind=()
[[ -n $pos ]] && pos_bind=(--bind "load:pos($pos)")

selected=$(printf '%s\n' "$list" | fzf-tmux -p 80%,70% \
  --no-sort --ansi --border-label ' sesh ' --prompt '⚡  ' \
  --header '  ^a all ^t tmux ^g configs ^x zoxide ^d tmux kill ^f find' \
  --bind 'tab:down,btab:up' \
  "${pos_bind[@]}" \
  --bind 'ctrl-a:change-prompt(⚡  )+reload(sesh list --icons)' \
  --bind "ctrl-t:change-prompt(🪟  )+reload('$self' --list)" \
  --bind 'ctrl-g:change-prompt(⚙️  )+reload(sesh list -c --icons)' \
  --bind 'ctrl-x:change-prompt(📁  )+reload(sesh list -z --icons)' \
  --bind 'ctrl-f:change-prompt(🔎  )+reload(fd -H -d 2 -t d -E .Trash . ~)' \
  --bind 'ctrl-d:execute(tmux kill-session -t {2..})+change-prompt(⚡  )+reload(sesh list --icons)' \
  --preview-window 'right:55%' \
  --preview 'sesh preview {}') || exit 0

[[ -n $selected ]] && sesh connect "$selected"

# Shared picker for `s` and Alt+s: prints the chosen session name.
# Running tmux sessions get a green dot; the name stays in its own tab-separated
# field so the marker never reaches `sesh preview` or `sesh connect`.
_sesh_pick() {
  local tab=$'\t' selected list
  # Order: running sessions A-Z (case-insensitive), then config/zoxide entries
  # in sesh's order. Each line gets a "group<TAB>key" prefix for sort, cut drops
  # it. Inside tmux the cursor starts on the running session after ours.
  # --no-sort: filter but keep that order while typing, instead of re-ranking
  # by match score.
  local -a extra=()
  list=$(sesh list -d --format "{source}${tab}{name}" |
    awk -F'\t' -v OFS='\t' '
      $1 == "tmux" { print 1, tolower($2), "\033[32m●\033[0m", $2; next }
      { print 2, sprintf("%09d", NR), " ", $2 }' |
    LC_ALL=C sort -t "$tab" -k1,1n -k2,2 |
    cut -f3-)
  if [[ -n "$TMUX" ]]; then
    local current pos
    current=$(tmux display-message -p '#S' 2>/dev/null)
    # Start on the running session after ours (wrapping to the first), since
    # switching to where we already are is pointless.
    pos=$(print -r -- "$list" | awk -F'\t' -v cur="$current" '
      $1 != " " { n++ }
      $2 == cur { found = NR; next }
      found && !pos { pos = NR }
      END { if (found) print ((pos && pos <= n) ? pos : 1) }')
    [[ -n "$pos" ]] && extra=(--bind "load:pos($pos)")
  fi
  selected=$(print -r -- "$list" |
    fzf \
      --ansi \
      --no-sort \
      --delimiter '\t' \
      --nth 2 \
      --tabstop 2 \
      --height 50% \
      --border rounded \
      --border-label ' sesh sessions ' \
      --prompt '⚡ ' \
      --header '● running | Enter to connect | Esc to cancel' \
      --preview 'sesh preview {2}' \
      --preview-window right:55% \
      "${extra[@]}") || return
  print -r -- "${selected#*$tab}"
}

# Runs inside zle, where stdin isn't the terminal: feed picker/attach from stdout
# (the real pty). Not `exec` (rewires the shell itself), not </dev/tty (tmux
# refuses it) and not <$TTY (tmux attaches but never draws). Redraw the prompt
# *after* tmux returns, else a detach leaves a dead line until Enter is pressed.
function sesh-sessions() {
  local session
  session=$(_sesh_pick <&1)
  [[ -n "$session" ]] && sesh connect "$session" <&1
  zle reset-prompt
}

zle -N sesh-sessions
bindkey -M emacs '\es' sesh-sessions
bindkey -M vicmd '\es' sesh-sessions
bindkey -M viins '\es' sesh-sessions

# The session name sesh derives for <dir>: git root basename + subpath, else the
# dir basename.
_sesh_dir_name() {
  local dir=$1 root
  root=$(git -C "$dir" rev-parse --show-toplevel 2>/dev/null)
  if [[ -n "$root" ]]; then
    print -r -- "${root:t}${dir#$root}"
  else
    print -r -- "${dir:t}"
  fi
}

# Id ($N) of the tmux session named exactly <name>, empty if there is none.
# Looked up in the list and used as the target, because tmux 3.8a+ keeps . and :
# in session names and then reads -t "=a.b" as session a, pane b.
_sesh_tmux_id() {
  tmux list-sessions -F "#{session_id}"$'\t'"#S" 2>/dev/null |
    awk -F'\t' -v n="$1" '$2 == n { print $1; exit }'
}

# Open a session for <target> even if one already exists, as name-2, name-3, ...
# <target>: tmux session name, configured sesh session name or dir (default: cwd).
# Only a first session goes through sesh, so suffixed ones skip startup_command.
_sesh_new() {
  local target="${1:-.}" tab=$'\t' row base safe dir name id n=2
  row=$({
    tmux list-sessions -F "#S${tab}#{session_path}" 2>/dev/null
    sesh list -c --format "{name}${tab}{path}"
  } | awk -F'\t' -v t="$target" '$1 == t { print; exit }')

  if [[ -n "$row" ]]; then
    base="${row%%$tab*}"
    dir="${row#*$tab}"
  elif [[ -d "$target" ]]; then
    dir="${target:A}"
    base=$(_sesh_dir_name "$dir")
  else
    echo "s: no session or directory named '$target'" >&2
    return 1
  fi

  # Older tmux stores . and : as _, newer tmux keeps them: accept either form.
  id=$(_sesh_tmux_id "$base")
  if [[ -z "$id" ]]; then
    safe="${${base//./_}//:/_}"
    id=$(_sesh_tmux_id "$safe")
    [[ -n "$id" ]] && base="$safe"
  fi
  if [[ -z "$id" ]]; then
    sesh connect "$target"
    return
  fi

  name="$base-$n"
  while [[ -n "$(_sesh_tmux_id "$name")" ]]; do
    name="$base-$((++n))"
  done
  id=$(tmux new-session -d -P -F '#{session_id}' -s "$name" -c "$dir") || return
  if [[ -n "$TMUX" ]]; then
    tmux switch-client -t "$id"
  else
    tmux attach-session -t "$id"
  fi
}

# Sesh smart session manager function
#   s                  pick a session
#   s <target>         connect (reuses an existing session)
#   s -n [target]      always a new session, suffixed if the name is taken
s() {
  if [[ "$1" == "-n" || "$1" == "--new" ]]; then
    shift
    _sesh_new "$@"
  elif [ $# -eq 0 ]; then
    local selected=$(_sesh_pick)
    [[ -z "$selected" ]] && return 0
    sesh connect "$selected"
  else
    # Arguments provided: pass directly to sesh
    sesh connect "$@"
  fi
}

# Sesh aliases for quick access
alias sl='sesh list --icons'             # List all sessions with icons
alias sn='sesh connect $(basename $PWD)' # New session named after current dir
alias sls='sesh list -t --icons'         # List only tmux sessions

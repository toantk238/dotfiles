# Tab titles, used from kitty.conf as {custom} (kitty calls draw_title).
# One short line per tab: "<claude> <host> <name>", e.g. "✳ [mini] device-hub".
# - claude: an orange ✳ while Claude Code runs, else blank so names line up.
# - host: remote tabs only, a short badge background-colored per host. It comes
#   from the remote tmux title, else from the foreground ssh command line.
# - name: the tmux session, or "…/folder" (or the raw title) outside tmux.
# tmux titles are "<host> ❐ <session> ● <index> <window>" (.tmux.conf.local).
import os
import re
import socket
import zlib

from kitty.fast_data_types import get_boss, get_options, remove_timer, wcswidth
from kitty.child import process_data_cache
from kittens.ssh.utils import get_connection_data

SEP = " ❐ "
LOCAL_HOST = socket.gethostname()
# Badge backgrounds: Monokai's distinct hues, readable with dark bold text on
# both the active and inactive tab.
PALETTE = ["f92672", "a6e22e", "66d9ef", "e6db74", "fd971f", "ae81ff"]
BADGE_FG = "272822"
WIDTH = 6
CLAUDE_MARK = "✳"
CLAUDE_COLOR = "d97757"
TMUX_TITLE = re.compile(r"^(?P<session>.+?)\s+●\s+\d+(?:\s+(?P<window>.*))?$")
# Outside tmux Claude Code sets the title itself: "✳ topic", or one of these
# two spinner frames while working.
CLAUDE_TITLE = re.compile(r"^[✳⠂⠐]\s+(?P<topic>.*)$")


def ssh_destination(tab_id):
    tab = get_boss().tab_for_id(tab_id)
    w = tab.active_window if tab else None
    if w is None:
        return ""
    for p in w.child.foreground_processes:
        cmd = list(p["cmdline"] or ())
        if cmd and os.path.basename(cmd[0]).lower() == "ssh":
            # kitten ssh runs "ssh ... -- user@host <bootstrap>"; plain ssh is parsed.
            if "--" in cmd[:-1]:
                dest = cmd[cmd.index("--") + 1]
            else:
                conn = get_connection_data(cmd)
                dest = conn.hostname if conn else "ssh"
            return dest.rpartition("@")[2]
    return ""


# The tab bar only redraws on title/focus changes, but ssh often starts after
# the tab's last title change. ssh_tab_watcher.py re-checks a tab when a command
# starts or ends in it (shell integration). Anything it misses (ssh run inside
# local tmux, windows opened before the watcher was loaded) is fixed on demand
# with the refresh_ssh_badges.py kitten (ctrl+alt+b): nothing polls.
#
# kitty runs this file more than once (config reload, and kittens such as
# sort_tabs.py load it via load_custom_draw_tab_module), each time in a fresh
# namespace. State lives on boss so every copy reads and updates the same dicts.
_boss = get_boss()
_state = _boss.__dict__.setdefault("_ssh_tab_state", {}) if _boss is not None else {}
# Tab id -> ssh destination ("" when local), as last checked.
_seen = _state.setdefault("seen", {})
# Badge color per open remote host (palette index). Hosts keep their hashed
# color while it is free and otherwise take an unused one, so open hosts only
# share a color once there are more hosts than palette entries.
_colors = _state.setdefault("colors", {})


def _hash_color(host):
    return zlib.crc32(host.encode()) % len(PALETTE)


def _assign_colors(hosts):
    old = dict(_colors)
    for h in list(_colors):
        if h not in hosts:
            del _colors[h]
    for h in hosts:
        if h in _colors:
            continue
        used = set(_colors.values())
        free = [i for i in range(len(PALETTE)) if i not in used]
        pref = _hash_color(h)
        _colors[h] = pref if pref in free or not free else free[0]
    return _colors != old


def _update(tabs):
    """Re-check ssh destinations of `tabs`, then recolor and redraw as needed."""
    boss = get_boss()
    # Each foreground_processes call scans all of /proc on kitty's main thread
    # (~15ms with ~1500 processes); share one scan across the tabs checked.
    prev = process_data_cache.start_caching(refresh=True)
    try:
        for tab in tabs:
            dest = ssh_destination(tab.id)
            if _seen.get(tab.id) != dest:
                _seen[tab.id] = dest
                tm = tab.tab_manager_ref()
                if tm is not None:
                    tm.mark_tab_bar_dirty()
    finally:
        process_data_cache.stop_caching(prev)
    # Hosts come from titles and the cached destinations: no further scans.
    hosts = []
    for tm in boss.all_tab_managers:
        for tab in tm:
            host = remote_host(tab.title, tab.id)[0]
            if host and host not in hosts:
                hosts.append(host)
    if _assign_colors(hosts):
        for tm in boss.all_tab_managers:
            tm.mark_tab_bar_dirty()


def refresh_all():
    _update([tab for tm in get_boss().all_tab_managers for tab in tm])


def refresh_tab(tab_id):
    tab = get_boss().tab_for_id(tab_id)
    if tab is not None:
        _update([tab])


# Drop the poll timer older versions of this file started, and hand the
# watcher refresh_tab (any copy works: they share _state).
if _boss is not None:
    if getattr(_boss, "_ssh_tab_timer", None) is not None:
        remove_timer(_boss._ssh_tab_timer)
        _boss._ssh_tab_timer = None
    _boss._ssh_tab_refresh = refresh_tab


def short(host):
    """Shorten a host to a tag: the badge color already tells hosts apart.
    "MobileHealths-Mac-mini" -> "mini", "192.168.1.68" -> ".68"."""
    if host.replace(".", "").isdigit():
        return "." + host.rpartition(".")[2]
    name = host.split(".")[0]
    if len(name) <= WIDTH:
        return name
    tail = re.split("[-_]", name)[-1]
    if 2 <= len(tail) < WIDTH and tail != name and not tail.isdigit():
        return tail
    return name[: WIDTH - 1] + "…"


def parse(rest):
    """Return (is Claude running, name to show) for a title without its host."""
    m = TMUX_TITLE.match(rest)
    if m:
        # .claude.sh names the window "🤖 <label>"; started without that
        # wrapper, tmux names it after the command.
        window = m["window"] or ""
        return window.startswith("🤖") or window == "claude", m["session"]
    m = CLAUDE_TITLE.match(rest)
    if m:
        return True, m["topic"]
    if rest.startswith(("/", "~", "…")) and rest.count("/") > 1:
        folder = rest.rstrip("/").rpartition("/")[2]
        return False, f"…/{folder}"
    return False, rest


def remote_host(title, tab_id):
    """Return (remote host or "" when local, title without the host prefix)."""
    tmux_host, _, rest = title.partition(SEP) if SEP in title else ("", "", title)
    remote = tmux_host if tmux_host and tmux_host != LOCAL_HOST else ""
    if not remote:
        # Use the destination last checked: draw_title runs on every tab bar
        # redraw and must not scan /proc itself.
        remote = _seen[tab_id] if tab_id in _seen else ssh_destination(tab_id)
        # kitten ssh titles the tab with its own command line until the remote sets one.
        if remote and rest.startswith(("ssh ", "kitten")):
            rest = ""
    return remote, rest


def fit(text, width):
    """Shorten text to `width` cells, cutting more from the left than the right:
    the end (window, path, branch) is usually the most specific part."""
    if width <= 0:
        return ""
    if wcswidth(text) <= width:
        return text
    if width == 1:
        return "…"
    head_w = (width - 1) // 3
    head, used = "", 0
    for ch in text:
        if used + wcswidth(ch) > head_w:
            break
        head += ch
        used += wcswidth(ch)
    tail, used = "", wcswidth(head) + 1
    for ch in reversed(text):
        if used + wcswidth(ch) > width:
            break
        tail = ch + tail
        used += wcswidth(ch)
    return f"{head.rstrip()}…{tail.lstrip()}"


def draw_title(data):
    fmt = data["fmt"]
    remote, rest = remote_host(data["title"], data["tab_id"])
    claude, name = parse(rest)
    mark = f"{getattr(fmt.fg, '_' + CLAUDE_COLOR)}{CLAUDE_MARK}{fmt.fg.tab} " if claude else "  "
    # Room left after the template's "{index} " prefix, the Claude column and the
    # spaces the separator style pads each tab with (the edge spaces of
    # tab_separator).
    sep = get_options().tab_separator
    pad = len(sep) - len(sep.strip(" "))
    limit = data["max_title_length"]
    room = limit - pad - len(f"{data['index']} ") - 2 if limit > 0 else 0
    if not remote:
        return mark + (fit(name, room) if limit > 0 else name)
    label = short(remote)
    if limit > 0:
        name = fit(name, room - wcswidth(label) - 3)  # badge padding + gap
    color = PALETTE[_colors.get(remote, _hash_color(remote))]
    badge = f"{getattr(fmt.bg, '_' + color)}{getattr(fmt.fg, '_' + BADGE_FG)}{fmt.bold} {label} {fmt.nobold}{fmt.bg.tab}{fmt.fg.tab}"
    # Inactive tabs also show the name in the host color; on the active tab's
    # lighter background red/purple get too low-contrast, so it keeps the default.
    if name and not _is_active(data["tab_id"]):
        name = f"{getattr(fmt.fg, '_' + color)}{name}{fmt.fg.tab}"
    return f"{mark}{badge} {name}".rstrip()


def _is_active(tab_id):
    tab = get_boss().tab_for_id(tab_id)
    tm = tab.tab_manager_ref() if tab else None
    return tm is not None and tm.active_tab is tab

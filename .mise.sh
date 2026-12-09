# mise: polyglot version manager (replaces nvm/goenv/luaenv/rvm)
# Global tools: ~/.config/mise/config.toml   Per project: mise.toml / .tool-versions / .nvmrc

# A system-wide rvm (/etc/profile.d/rvm.sh, sourced by login shells) exports
# GEM_HOME/GEM_PATH and puts its rubies first in PATH. Once mise has a ruby,
# drop all of that so gems go into mise's ruby, not rvm's.
if [[ -n $rvm_path ]] && mise which ruby &>/dev/null; then
  () {
    zmodload -F zsh/parameter p:functions_source
    # every function rvm defined (rvm, __rvm_*, gemset_*, its `gem` wrapper, ...)
    local -a rvm_fns=(${(k)functions_source[(R)$rvm_path/*]})
    (( $#rvm_fns )) && unfunction $rvm_fns
    path=(${path:#$rvm_path/*})
    # mise rebuilds PATH from this one, inherited from the parent shell
    if [[ -n $__MISE_ORIG_PATH ]]; then
      local -a orig=(${(s.:.)__MISE_ORIG_PATH})
      export __MISE_ORIG_PATH=${(j.:.)${orig:#$rvm_path/*}}
    fi
  }
  unset GEM_HOME GEM_PATH MY_RUBY_HOME RUBY_VERSION IRBRC
  unset -m 'rvm_*'
fi

eval "$(mise activate zsh)"

# `mise <task>` works too when the name isn't a mise subcommand; `mr` always runs a task.
alias mr='mise run'

# zsh completion (tasks too: `mise run keychain:<Tab>`, task flags/args from #USAGE).
# Cached; regenerated when the mise binary is newer than the cache (i.e. after an upgrade).
if [ -n "$ZSH_VERSION" ]; then
  () {
    local bin=${commands[mise]:A}
    local cache=${XDG_CACHE_HOME:-$HOME/.cache}/mise/completion.zsh
    if [[ ! -s $cache || $bin -nt $cache ]]; then
      mkdir -p ${cache:h}
      mise completion zsh >| $cache.tmp 2>/dev/null && command mv -f $cache.tmp $cache
    fi
    [[ -s $cache ]] && source $cache
  }
fi

# bun
[ -s "$HOME/.bun/_bun" ] && source "$HOME/.bun/_bun"
export BUN_INSTALL="$HOME/.bun"

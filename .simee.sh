# simee (iOS simulators / Android emulators): its installer writes this PATH snippet.
# Update with `install.sh --no-modify-path`, or it appends its own line to .zshrc again.
if [ -f "$HOME/.simee/bin/simee-env.sh" ]; then
  source "$HOME/.simee/bin/simee-env.sh"
fi

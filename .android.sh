export ANDROID_SDK=$ANDROID_HOME

export PATH=$ANDROID_HOME/platform-tools:$PATH
# export PATH=$ANDROID_HOME/tools:$PATH
export PATH=$ANDROID_HOME/cmdline-tools/latest/bin:$PATH
export PATH=$ANDROID_HOME/emulator:$PATH

adba() {
  IFS=$'\n' all_devices=($(adb devices | grep -v devices))
  devices=()
  for line in $all_devices; do
    device_serial=$(echo "$line" | awk '{print $1}')
    input_cli=$(echo "$@")
    devices+=("adb -s $device_serial $input_cli")
  done

  full_cmd=$(join_by ' & ' $devices)
  echo "full_cmd=$full_cmd"
  eval $full_cmd
  wait
}

# Pick the adb server this shell talks to (adb, simee, scrcpy, gradle).
# 5037 is often the ssh tunnel from mount_adb, i.e. the *remote* machine's devices;
# another port gets a server of its own, with this machine's devices and emulators.
#   adb_port setup [PORT]  use PORT (default 5038)
#   adb_port unsetup       back to adb's default, 5037
#   adb_port               show the port in use and what listens on it
# Neither stops a server: `adb kill-server` does, and through the tunnel it kills the remote one.
adb_port() {
  case "${1:-status}" in
    setup)
      local port="${2:-5038}"
      if [[ "$port" != <1-65535> ]]; then
        echo "adb_port: not a port: $port" >&2
        return 1
      fi
      # ADB_SERVER_SOCKET (set by .scrcpy.sh) beats the port, so it has to go
      unset ADB_SERVER_SOCKET
      export ANDROID_ADB_SERVER_PORT="$port"
      ;;
    unsetup) unset ADB_SERVER_SOCKET ANDROID_ADB_SERVER_PORT ;;
    status) ;;
    *)
      echo "usage: adb_port [setup [PORT] | unsetup | status]" >&2
      return 1
      ;;
  esac

  local server="${ADB_SERVER_SOCKET:-tcp:localhost:${ANDROID_ADB_SERVER_PORT:-5037}}"
  local owner="$(lsof -nP -iTCP:"${server##*:}" -sTCP:LISTEN -Fc 2>/dev/null | sed -n 's/^c//p' | sort -u | paste -sd, -)"
  echo "adb server: $server (${owner:-nothing} listening)"
}

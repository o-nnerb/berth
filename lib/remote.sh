# Jobs on another machine over SSH. Sourced by berth-core.sh.
# The current folder is copied there with rsync and the other machine's own berth queues the command,
# so slots and simulators are always counted on the machine that does the work.
# The link can be any network the two Macs share, including a Thunderbolt or USB4 cable
# (which macOS exposes as "Thunderbolt Bridge").
# shellcheck shell=bash disable=SC2029,SC2046

SSH_OPTIONS=(-o BatchMode=yes -o ConnectTimeout=5 -o ServerAliveInterval=30)
MACHINES=$CONF/remotes

lock_machines() { # held until this command ends; the same lock the Python writers take
  local root=${BERTH_ROOT_CONFIG:-$CONF}
  mkdir -p "$root" "$CONF" || die "cannot write to $CONF"
  exec 6>>"$root/.lock"
  flock_fd 6 2
}

addresses_of() { sed -n "s/^$1=//p" "$MACHINES" 2>/dev/null | tail -1; }
check_name() { case "$1" in ''|*[!A-Za-z0-9_-]*) die "invalid machine name '$1' (letters, numbers, - and _)" ;; esac; }
check_address() { case "$1" in ''|-*|*[!A-Za-z0-9._@:-]*) die "invalid address '$1' (use user@host)" ;; esac; }
safe_name() { printf %s "$1" | tr -c 'A-Za-z0-9._-' '-'; }

reach() { # <name>: the first address that answers, in ADDRESS; list the cable first to prefer it
  local a list
  check_name "$1"
  list=$(addresses_of "$1")
  [ -n "$list" ] || die "unknown machine '$1' (berth remote add $1 user@host)"
  for a in $list; do
    check_address "$a"
    ssh "${SSH_OPTIONS[@]}" "$a" true </dev/null >/dev/null 2>&1 && { ADDRESS=$a; return 0; }
  done
  die "cannot reach '$1' ($list): is it awake, with SSH (Remote Login on a Mac) on and your SSH key authorized?"
}

on_machine() { # <script>: run a script on ADDRESS, whatever its login shell is
  printf 'export PATH="$PATH:/opt/homebrew/bin:/usr/local/bin:/home/linuxbrew/.linuxbrew/bin"\n%s\n' "$1" | ssh "${SSH_OPTIONS[@]}" "$ADDRESS" bash -s
}

this_computer() { scutil --get LocalHostName 2>/dev/null || uname -n; } # the Mac's hostname changes with the network

copy_key() { # one remote copy per computer, project and local folder (and owner, when given)
  local base=${BERTH_OWNER:-$(basename "$PWD")}
  printf '%s-%s' "$(safe_name "$base")" "$(printf '%s\n' "$(this_computer)" "$PROJECT" "$PWD" | cksum | cut -d' ' -f1)"
}

wait_copy_idle() { # <remote base> <machine>: a lost connection leaves the job running there, still reading the copy
  local state told=""
  while :; do
    state=$(on_machine "p=\$(cat $(printf %q "$1/job") 2>/dev/null)
case \"\$([ -z \"\$p\" ] || ps -ww -p \"\$p\" -o command=)\" in *berth*) echo running ;; *) echo idle ;; esac") || die "cannot check the copy on $2"
    [ "$state" = running ] || return 0
    [ -n "$told" ] || { warn "a job from this folder is still running on $2; waiting for it before copying"; told=1; }
    sleep "$POLL"
  done
}

check_folder() { # never copy the home folder or anything above it
  local here home
  here=$(pwd -P); home=$(cd "$HOME" && pwd -P)
  case "$home/" in "${here%/}/"*) die "run this from a project folder, not from $here" ;; esac
}

remote_job() { # <build|run> <machine> [--sim x] -- command
  local lane=$1 machine=$2 key home base src data x script quoted="" resource="" min rc ssh_job
  shift 2
  if [ "${1:-}" = --sim ]; then resource="--sim $(printf %q "$2")"; shift 2; fi
  if [ "${1:-}" = --disk ]; then resource="$resource --disk $(printf %q "$2")"; shift 2; fi # its disks, over there
  [ "${1:-}" = -- ] && shift
  [ $# -gt 0 ] || die "missing command"
  check_folder
  reach "$machine"
  home=$(on_machine 'echo "$HOME"') || die "cannot read the home folder on $machine"
  key=$(copy_key)
  base="$home/berth-remote/$key"; src="$base/src"; data="$base/dd"
  # one job per folder and machine at a time, so a copy never changes under a running build
  _berth_settled=1 # it does not move: the new version would have to reach the machine again, and might not
  take 5 "remote-$machine-$key" "remote-$machine-$key"

  min=${BERTH_REMOTE_MIN_DISK_GB:-$(cfg BERTH_REMOTE_MIN_DISK_GB remote_min_disk_gb 10)}
  on_machine "command -v berth >/dev/null || { echo 'berth: berth is not installed on that machine' >&2; exit 2; }
where=/System/Volumes/Data; [ -d \$where ] || where=/
free=\$(df -k \$where | awk 'NR==2{printf \"%d\", \$4 / 1048576}')
[ \$free -ge $(printf %q "$min") ] || { echo \"berth: only \$free GB free on that machine\" >&2; exit 2; }
mkdir -p $(printf %q "$src") $(printf %q "$data")" || exit 2

  wait_copy_idle "$base" "$machine"

  local ignore=()
  [ -f .berthignore ] && ignore=(--exclude-from=.berthignore)
  rsync -a --delete -e "ssh ${SSH_OPTIONS[*]}" \
    --exclude=.git --exclude=.build --exclude=DerivedData --exclude=xcuserdata \
    --exclude='.env*' --exclude='*.p12' --exclude='*.pfx' --exclude='*.pem' --exclude='*.key' --exclude=.netrc \
    ${ignore[@]+"${ignore[@]}"} "$PWD/" "$ADDRESS:$src/" || die "copying to $machine failed"

  for x in "$@"; do quoted="$quoted $(printf %q "${x//\{dd\}/$data}")"; done
  script="cd $(printf %q "$src") || exit 2
echo \$\$ > ../job
command -v caffeinate >/dev/null && { caffeinate -i -w \$\$ >/dev/null 2>&1 & }
export BERTH_OWNER=$(printf %q "$OWNER")${BERTH_URGENT:+ BERTH_URGENT=1}
exec berth$([ "$PROJECT" = default ] || printf ' --project %s' "$PROJECT") $lane $resource --$quoted </dev/null"

  on_machine "$script" &
  ssh_job=$!
  # losing the connection does not stop the job over there, so ask for it
  # a script for the other machine, already quoted for it
  # shellcheck disable=SC2089,SC2155
  local stop="p=\$(cat $(printf %q "$base/job") 2>/dev/null)
case \"\$([ -z \"\$p\" ] || ps -ww -p \"\$p\" -o command=)\" in *berth*) kill -TERM \"\$p\" ;; esac"
  # shellcheck disable=SC2090
  trap 'on_machine "$stop" >/dev/null 2>&1; kill $ssh_job 2>/dev/null; exit 130' INT TERM HUP
  wait $ssh_job; rc=$?
  trap - INT TERM HUP
  release 5 "remote-$machine-$key"
  exit $rc
}

remote_status() {
  reach "$1"
  echo "== $1 ($ADDRESS)"
  on_machine "berth$([ "$PROJECT" = default ] || printf ' --project %s' "$PROJECT") status"
}

remote_command() {
  local action=${1:-list} name a list home base
  [ $# -gt 0 ] && shift
  case "$action" in
    list)
      [ -s "$MACHINES" ] && sed 's/=/: /' "$MACHINES" || echo "no machines yet: berth remote add <name> <user@host>" ;;
    add)
      name=${1:?name the machine}; shift; check_name "$name"
      [ $# -gt 0 ] || die "give at least one address: berth remote add $name user@host"
      for a in "$@"; do check_address "$a"; done
      lock_machines
      { grep -v "^$name=" "$MACHINES" 2>/dev/null; echo "$name=$*"; } > "$MACHINES.tmp" && mv "$MACHINES.tmp" "$MACHINES"
      echo "$name: $*" ;;
    rm)
      name=${1:?name the machine}; check_name "$name"
      lock_machines
      [ -n "$(addresses_of "$name")" ] || die "unknown machine '$name'"
      { grep -v "^$name=" "$MACHINES"; } > "$MACHINES.tmp"; mv "$MACHINES.tmp" "$MACHINES"
      echo "removed $name" ;;
    check)
      reach "${1:?name the machine}"
      echo "reachable at $ADDRESS"
      on_machine 'berth version && berth status' ;;
    fetch) # <machine> <remote path, {dd} allowed> <destination>
      name=${1:?name the machine}; a=${2:?give the remote path}; list=${3:?give the local destination}
      reach "$name"
      home=$(on_machine 'echo "$HOME"') || die "cannot read the home folder on $name"
      base="$home/berth-remote/$(copy_key)"
      a=${a//\{dd\}/$base/dd}
      case "$a" in /*) ;; *) a="$base/src/$a" ;; esac
      rsync -a -e "ssh ${SSH_OPTIONS[*]}" "$ADDRESS:$a" "$list" ;;
    clean) # removes the copy of the current folder over there, and the one named as before 1.1.0
      reach "${1:?name the machine}"
      check_folder
      base="berth-remote/$(copy_key)"
      a=${BERTH_OWNER:-$(basename "$PWD")}
      a="berth-remote/$(safe_name "$a")-$(printf %s "$PWD" | cksum | cut -d' ' -f1)"
      on_machine "found=
for d in \$HOME/$(printf %q "$base") \$HOME/$(printf %q "$a"); do
  [ -d \"\$d\" ] || continue
  found=1
  kill -0 \"\$(cat \"\$d/job\" 2>/dev/null)\" 2>/dev/null && { echo 'berth: a job from this folder is still running' >&2; exit 2; }
  rm -rf \"\$d\" && echo 'copy removed'
done
[ -n \"\$found\" ] || echo 'nothing to clean'" ;;
    *) die "use: berth remote list | add | rm | check | fetch | clean" ;;
  esac
}

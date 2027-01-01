#!/bin/bash
# Berth core: BUILD slots (compile) and RUN slots (test and execute), plus one owner per resource
# (simulator, emulator, port, database...). Arrival order comes from ticket files; the lock belongs to
# the kernel, so a slot frees itself if its process dies. Per-tool rules live in share/rules/.
# Unquoted expansions in this file are on purpose (lists of ids, options and rule patterns).
# shellcheck disable=SC2046,SC2064,SC2174,SC2206,SC2254
set -u
shopt -u patsub_replacement 2>/dev/null # bash 5.2: an & in ${x//a/$b} is just an &
# The job gets the environment as the caller left it: a name berth also uses, here or inside a function, would
# reach it with berth's value. Kept before anything is assigned. BERTH_WAS_<name> is how a request that moves
# to another version passes on what its caller had.
_berth_names=() _berth_values=()
for _berth_n in $(compgen -e); do
  case "$_berth_n" in
    BERTH_WAS_*) _berth_was=$_berth_n _berth_n=${_berth_n#BERTH_WAS_} ;;
    BERTH_*|_|SHLVL|PWD|OLDPWD|SHELLOPTS|BASHOPTS) continue ;; # berth's own, and those bash looks after
    *) _berth_was=BERTH_WAS_$_berth_n; [ -z "${!_berth_was+x}" ] || continue ;; # taken from there
  esac
  if [ -n "${!_berth_was+x}" ]; then _berth_v=${!_berth_was}; else _berth_v=${!_berth_n}; fi
  _berth_names+=("$_berth_n") _berth_values+=("$_berth_v")
done
for _berth_n in $(compgen -e BERTH_WAS_); do unset "$_berth_n"; done # only now: the loop above looks for them
caller_env() { # <names to leave alone>: gives every other variable of the caller its value again
  local _berth_i
  for ((_berth_i = 0; _berth_i < ${#_berth_names[@]}; _berth_i++)); do
    case " $1 " in *" ${_berth_names[_berth_i]} "*) continue ;; esac
    unset "${_berth_names[_berth_i]}" # a local or an array of berth with that name goes out of the way
    export "${_berth_names[_berth_i]}=${_berth_values[_berth_i]}"
  done 2>/dev/null
}
VERSION=1.4.0
DIR=$(cd -P "$(dirname "$0")" && pwd)
SELF=$DIR/berth-core.sh
CONF=${BERTH_CONFIG:-$HOME/.config/berth}
RESOURCES=${BERTH_RESOURCES:-$CONF/resources}
_berth_check=""
if [ "${1:-}" = _check ]; then _berth_check=1; shift; fi # would this request be accepted? answers before taking anything
_berth_asked=("$@")
_berth_moved=${BERTH_MOVED:-} # "<time of the request> <owner> <copies it left>", from the version it was waiting in
unset BERTH_MOVED

die() { echo "berth: $*" >&2; exit 2; }
warn() { echo "berth: $*" >&2; }

usage() {
  cat <<'END'
Berth: a local queue for builds, tests and shared resources.

  berth build [--on <machine>] -- <command>                  compile
  berth run [--on <machine>] [--sim <class>] -- <command>    test and execute; {udid} or {id} becomes the resource
  berth reserve <class> <name> [minutes=15]                  interactive use; prints the udid, serial or value
  berth renew <name> | release <name>
  berth status [--on <machine>]
  berth dashboard [--no-open | --foreground | --stop]        local web page on localhost, read only

  berth init [--project <dir>]                               add the Claude Code hook and CLAUDE.md notes
  berth setup [--create] [--old KIND=VERSION] [--reset] [--dry-run]
  berth config [set <key> <value> | unset <key>]
  berth resource [list | add <class> <id>... [--group <name>] | off <id|class> | on <id|class> | rm <id|class>]
  berth rule [list | off <name> | on <name>]
  berth remote [list | add <name> <user@host>... | rm <name> | check <name>]
  berth remote fetch <name> <remote-path> <destination> | clean <name>
  berth cleanup [--delete | --rules]                         without --delete it only lists
  berth instructions                                         the CLAUDE.md text
  berth project [list | add <name> [--jobs-use <project>] | rm <name>]
  berth disk [list | add <name> <folder> | rm <name> | purge [--delete]]
                       where builds write what they generate; build|run [--disk <name>|none]
  berth version

berth --project <name> <command> (or BERTH_PROJECT=<name>) uses that project's own queue.
--resource is the same as --sim. BERTH_OWNER=<name> says who is asking.
BERTH_URGENT=1 jumps ahead of those waiting (it does not stop running jobs).
BERTH_TICKET=<time of the previous ticket> redoes a cancelled request without losing its place.
END
}

# ---------------------------------------------------------------- projects

# Not in /tmp: what the system cleans there may be a lock in use, and two jobs would then hold it.
# The home comes from the user database, so that a job with another HOME still finds the same queue.
default_state() {
  local u home=""
  u=$(id -un 2>/dev/null)
  case "$u" in ''|*[!A-Za-z0-9._-]*) ;; *) eval "home=~$u" ;; esac
  case "$home" in /|/nonexistent|/var/empty|'~'*) home="" ;; esac
  echo "${home:-$HOME}/.local/state/berth"
}

# A project is a queue of its own: configuration in <root>/projects/<name>, state in <root state>-<name>.
# "default" is the root itself. BERTH_INSTANCE is the project whose variables are in the environment.
select_project() { # <name, may be empty> <must it exist: 1 or 0> <command>
  local current=${BERTH_INSTANCE:-} root state
  PROJECT=${1:-${BERTH_PROJECT:-default}}
  case "$PROJECT" in ''|[!A-Za-z]*|*[!A-Za-z0-9_-]*)
    [ "$3" = hook ] || die "invalid project name '$PROJECT'"
    PROJECT=default ;;
  esac
  root=${BERTH_ROOT_CONFIG:-${BERTH_CONFIG:-$HOME/.config/berth}}
  state=${BERTH_ROOT_STATE:-${BERTH_STATE:-$(default_state)}}
  # coming from a job of another project: what that one exported does not apply here
  if [ -n "$current" ] && [ "$current" != "$PROJECT" ]; then
    # only for what takes a slot: status, or the Claude Code hook, must never be refused
    case "$3: ${BERTH_CHAIN:-} " in build:*" $PROJECT "*|run:*" $PROJECT "*|reserve:*" $PROJECT "*)
      die "a job of '$PROJECT' is waiting for this one: asking it for a slot could deadlock" ;;
    esac
    unset BERTH_CONFIG BERTH_STATE BERTH_RESOURCES BERTH_BUILD_SLOTS BERTH_RUN_SLOTS BERTH_JOBS BERTH_NO_BUILD BERTH_TICKET BERTH_URGENT
    [ "$PROJECT" = default ] && export BERTH_CONFIG=$root BERTH_STATE=$state
  fi
  if [ "$PROJECT" != default ]; then
    [ "$2" = 0 ] || [ -d "$root/projects/$PROJECT" ] || die "unknown project '$PROJECT' (create it with: berth project add $PROJECT)"
    [ "$current" = "$PROJECT" ] || unset BERTH_RESOURCES
    export BERTH_CONFIG=$root/projects/$PROJECT BERTH_STATE=$state-$PROJECT
  fi
  export BERTH_PROJECT=$PROJECT BERTH_INSTANCE=$PROJECT BERTH_ROOT_CONFIG=$root BERTH_ROOT_STATE=$state
  CONF=${BERTH_CONFIG:-$root}
  RESOURCES=${BERTH_RESOURCES:-$CONF/resources}
}

# ---------------------------------------------------------------- configuration

cfg() { # <environment variable> <file key> <default>: environment, then file, then default
  local v=${!1:-}
  [ -n "$v" ] || v=$(field "$CONF/config" "$2")
  printf '%s\n' "${v:-$3}"
}
number() { # <name> <value> <minimum> <default>: leaves the number in NUM (08 is eight, not bad octal)
  case "$2" in ''|*[!0-9]*) ;; *) [ "$((10#$2))" -ge "$3" ] && { NUM=$((10#$2)); return 0; } ;; esac
  [ -n "${TOLERATE:-}" ] || die "$1 must be a whole number, at least $3 (got '$2')"
  warn "invalid $1 ('$2'): using $4"
  NUM=$4
}

host_cores() {
  if [ "$(uname -s)" = Darwin ]; then /usr/sbin/sysctl -n hw.ncpu; else nproc; fi
}
host_memory_gb() {
  if [ "$(uname -s)" = Darwin ]; then echo $(($(/usr/sbin/sysctl -n hw.memsize) / 1073741824))
  # Linux reports a bit less than is installed (the kernel keeps some), so round up
  else awk '/^MemTotal:/ { printf "%d\n", ($2 + 1048575) / 1048576 }' /proc/meminfo
  fi
}
load() {
  local cores memory n m j t
  cores=${BERTH_CORES:-$(host_cores)}
  memory=${BERTH_MEMORY_GB:-$(host_memory_gb)}
  # one slot for every 5 cores and 16 GB, from 1 to 4
  n=$((cores / 5)); m=$((memory / 16)); [ $m -lt $n ] && n=$m; [ $n -lt 1 ] && n=1; [ $n -gt 4 ] && n=4
  number build_slots "$(cfg BERTH_BUILD_SLOTS build_slots "$n")" 1 "$n"; BUILD_SLOTS=$NUM
  number run_slots "$(cfg BERTH_RUN_SLOTS run_slots "$n")" 1 "$n"; RUN_SLOTS=$NUM
  # cores split between the builds, limited by memory
  j=$(((cores + BUILD_SLOTS - 1) / BUILD_SLOTS)); t=$((memory / (BUILD_SLOTS * 2))); [ $t -lt $j ] && j=$t; [ $j -lt 2 ] && j=2
  number jobs "$(cfg BERTH_JOBS jobs "$j")" 1 "$j"; JOBS=$NUM
  number timeout_min "$(cfg BERTH_TIMEOUT_MIN timeout_min 60)" 1 60; TIMEOUT_MIN=$NUM
  number kill_after_s "$(cfg BERTH_KILL_AFTER_S kill_after_s 10)" 1 10; KILL_AFTER=$NUM
  number command_timeout_s "$(cfg BERTH_COMMAND_TIMEOUT_S command_timeout_s 300)" 1 300; COMMAND_TIMEOUT=$NUM
  number disk_risk_gb "$(cfg BERTH_DISK_RISK_GB disk_risk_gb 20)" 0 20; DISK_RISK=$NUM
  LOCK_OPTIONS=$(cfg BERTH_LOCK_OPTIONS lock_options "") # empty: what the rules say
  WAIT_FOR_IDE=$(cfg BERTH_WAIT_FOR_IDE wait_for_ide "$(cfg BERTH_WAIT_FOR_XCODE wait_for_xcode 1)") # xcode: the old name
  POLL=${BERTH_POLL:-2}
  STATE=${BERTH_STATE:-$(default_state)}
  export BERTH_STATE=$STATE BERTH_RESOURCES=$RESOURCES BERTH_CONFIG=$CONF BERTH_JOBS=$JOBS
  # the disk limit is not exported: the watchdog re-reads it from the file while it is up
  export BERTH_BUILD_SLOTS=$BUILD_SLOTS BERTH_RUN_SLOTS=$RUN_SLOTS
}

prepare_state() { # the folder must belong to this user and not be a link
  [ -e "$STATE" ] || mkdir -p -m 700 "$STATE" 2>/dev/null
  [ -d "$STATE" ] && [ ! -L "$STATE" ] && [ -O "$STATE" ] || die "unsafe state at $STATE: it must be a folder you own (not a link)"
}

disk_free() { # free GB; BERTH_DISK_FREE_GB fakes it in tests
  [ -n "${BERTH_DISK_FREE_GB:-}" ] && { echo "$BERTH_DISK_FREE_GB"; return; }
  local where=/System/Volumes/Data
  [ -d "$where" ] || where=/
  df -k "$where" | awk 'NR==2{printf "%d\n", $4 / 1048576}'
}
disk_at_risk() { [ "$(disk_free)" -lt "$DISK_RISK" ]; }

# ---------------------------------------------------------------- resources

value_of() { # <key>: its last value in the resources file
  [ -f "$RESOURCES" ] && awk -v k="$1" '{ i = index($0, "="); if (!i) next
      c = substr($0, 1, i - 1); gsub(/^[ \t]+|[ \t]+$/, "", c)
      if (c == k) { v = substr($0, i + 1); gsub(/^[ \t]+|[ \t\r]+$/, "", v) } } END { print v }' "$RESOURCES"
}
classes() { awk -F= '{ gsub(/^[ \t]+|[ \t]+$/, "", $1) } $1 ~ /^[A-Za-z][A-Za-z0-9_-]*$/ && NF > 1 && $1 != "disposable" && $1 != "disabled" { print $1 }' "$RESOURCES" 2>/dev/null; }
is_disabled() { case " $(value_of disabled) " in *" $1 "*) return 0 ;; esac; return 1; }
all_ids() { case "$1" in disposable|disabled|''|*[!A-Za-z0-9_-]*) return 0 ;; esac; value_of "$1"; }
ids_of() { # enabled only
  local id r=""
  for id in $(all_ids "$1"); do is_disabled "$id" || r="$r $id"; done
  echo ${r}
}
is_class() { case " $(echo $(classes)) " in *" $1 "*) return 0 ;; esac; return 1; }
class_of() { local c; for c in $(classes); do case " $(all_ids "$c") " in *" $1 "*) echo "$c"; return ;; esac; done; }
first_id() { local l; l=$(ids_of "$1"); echo "${l%% *}"; }
resolve() { local id=""; is_class "$1" && id=$(first_id "$1"); echo "${id:-$1}"; }
locks_for() { # <class|id>: resource locks that can serve it
  local id
  if is_class "$1"; then for id in $(ids_of "$1"); do echo "dev-$id"; done; else echo "dev-$1"; fi
}
queue_for() { if is_class "$1"; then echo "q-$1"; else echo "dev-$1"; fi; } # the queue is named after the class
check_resource() {
  if is_class "$1"; then
    [ -n "$(ids_of "$1")" ] || die "every resource in class '$1' is off (berth resource on $1)"
    return 0
  fi
  is_disabled "$1" && die "resource '$1' is off (berth resource on $1)"
  [ -n "$(class_of "$1")" ] && return 0
  # a one-off device (a temporary one, not in the configuration)
  kind_of "$1" >/dev/null && return 0
  die "resource '$1' is not configured in $RESOURCES (classes: $(echo $(classes))). See: berth setup, berth resource"
}

# device kinds: what a resource is and how to look after it, from share/devices/ and yours
kind_of() { # <id>: the definition whose match pattern fits the id
  local f p patterns
  while IFS= read -r f; do
    read -ra patterns <<<"$(field "$f" match)"
    for p in ${patterns[@]+"${patterns[@]}"}; do
      case "$1" in $p) echo "$f"; return 0 ;; esac
    done
  done <<<"$(definitions devices disabled_devices BERTH_DISABLED_DEVICES)"
  return 1
}
# A command of yours or of a device kind that never returns would hold the slot for good. After the limit it
# and what it started are killed. It stays in this process group, so Ctrl+C reaches it; what it leaves
# running when it returns (a server) is not touched. QUIET=1 drops its output, not the warning.
limited() { # <name for the warning> <command...>
  BERTH_HELPER="${STATE:+$STATE/helper.$$}" perl -e '
    my ($limit, $what) = splice @ARGV, 0, 2;
    my $note = delete $ENV{BERTH_HELPER};  # who holds the resource if berth is killed meanwhile
    if ($note && open(my $f, ">", $note)) { print $f $$; close $f }
    my $child = fork() // die "berth: fork: $!\n";
    if (!$child) {
      if ($ENV{QUIET}) { open STDOUT, ">", "/dev/null"; open STDERR, ">", "/dev/null" }
      exec @ARGV or exit 127;
    }
    my $late;
    local $SIG{ALRM} = sub {
      $late = 1;
      print STDERR "berth: $what did not return in $limit s and was stopped\n";
      my %under;
      for (`ps -A -o pid= -o ppid=`) { push @{ $under{$2} }, $1 if /(\d+)\s+(\d+)/ }
      my @all = ($child);
      for (my $i = 0; $i < @all; $i++) { push @all, @{ $under{ $all[$i] } || [] } }
      kill "KILL", @all;
    };
    alarm $limit;
    1 while waitpid($child, 0) == -1 && $!{EINTR};
    exit($late ? 124 : $? & 127 ? 128 + ($? & 127) : $? >> 8);
  ' "$COMMAND_TIMEOUT" "$@"
}

device_command() { # <id> <field>: run that command of its kind; $id, $port, $name and $dir are set
  local f cmd key
  f=$(kind_of "$1") || return 0
  cmd=$(field "$f" "$2"); [ -n "$cmd" ] || return 0
  key=$(field "$f" name_key)
  id=$1 port=${1##*-} name=$([ -z "$key" ] || value_of "$key.$1") dir=${f%/*} limited "'$2' of $1" /bin/sh -c "$(field "$f" prelude)
$cmd" </dev/null
}

device_env() { # <id>: the variable its kind gives the job, NAME=value with {id}
  local f line
  f=$(kind_of "$1") || return 0
  line=$(field "$f" env)
  [ -n "$line" ] || return 0
  export "${line//\{id\}/$1}"
  device_var=${line%%=*} # it wins over the caller's: the job got this device
}

disposable() { # only a configured resource whose kind can be erased: before and after each use
  local c f
  f=$(kind_of "$1") && [ -n "$(field "$f" erase)" ] || return 1
  c=$(class_of "$1")
  [ -n "$c" ] && case " $(value_of disposable) " in *" $c "*) return 0 ;; esac
  return 1
}
wipe() { # only while holding the device lock
  disposable "$1" || return 0
  QUIET=1 device_command "$1" erase || warn "could not erase $1"
}

resource_command() { # <before|after> <id>: your own command, from the resources file, with {id}
  local c cmd
  c=$(class_of "$2"); [ -n "$c" ] || return 0
  cmd=$(value_of "$1.$c"); [ -n "$cmd" ] || return 0
  limited "'$1.$c'" /bin/sh -c "${cmd//\{id\}/$2}" </dev/null >&2 || { warn "command '$1.$c' failed for $2"; return 1; }
}

tidy() { # a shared resource goes back to its defaults; shut down if nobody is waiting
  local c; c=$(class_of "$1")
  [ -n "$c" ] || return 0
  resource_command after "$1"
  if disposable "$1"; then wipe "$1"
  else
    QUIET=1 device_command "$1" reset
    waiting "q-$c" || waiting "dev-$1" || QUIET=1 device_command "$1" shutdown
  fi
  rm -f "$STATE/dirty.$1" # the cleaning was done, as far as it goes
  return 0
}
# dirty.<id> is there from before a device is prepared until it was tidied. Finding it means that whoever
# used the device last never got that far (kill -9, a restart): what should have run then runs now.
prepare_device() { # <id>: what comes before a use. Only while holding the device lock
  if [ -e "$STATE/dirty.$1" ]; then
    warn "$1 was not tidied after its last use: doing it now"
    resource_command after "$1"
    disposable "$1" || QUIET=1 device_command "$1" reset
  fi
  : >"$STATE/dirty.$1"
  wipe "$1"
  resource_command before "$1" && return 0
  tidy "$1"
  die "'before.' failed for $1: nothing was run on it"
}

# ---------------------------------------------------------------- locks and tickets

slots_of() { # <build|run>: slot locks
  local n=$BUILD_SLOTS i=2
  [ "$1" = run ] && n=$RUN_SLOTS
  echo "$1"
  while [ $i -le "$n" ]; do echo "$1.$i"; i=$((i + 1)); done
}

# flock on an already open descriptor: 6 = try without waiting, 2 = wait, 8 = release. With a path, the lock
# only counts if the descriptor still is that file: a removed one would be held next to its replacement
flock_fd() {
  perl -e 'open(my $f, ">&=", $ARGV[0]+0) or die "berth: descriptor: $!\n"; flock($f, $ARGV[1]+0) or exit 1;
    if (@ARGV > 2) { my @a = stat($f); my @b = stat($ARGV[2]); exit 1 unless @b && $a[0] == $b[0] && $a[1] == $b[1] }' "$@"
}
busy() { [ -e "$STATE/$1.lock" ] && ! (exec 6>>"$STATE/$1.lock"; flock_fd 6 6); }

# ticket: a file holding the owner's name; empty = already served or abandoned.
# The first live ticket of a queue is next in line (arrival order).
# process numbers get reused: it only counts if the pid is still a berth process
alive() {
  [ -s "$1" ] || return 1
  case "$(ps -ww -p "${1##*.}" -o command= 2>/dev/null)" in *berth-core.sh*) return 0 ;; esac
  return 1
}
first_in_line() { # <queue> <my ticket> [flex]: "flex" skips those that only take the first resource (.only mark)
  local t
  for t in "$STATE/$1".ticket.*; do
    [ "${3:-}" = flex ] && [ -e "$STATE/$1.only.${t##*.}" ] && continue
    alive "$t" && { [ "$t" = "$2" ]; return; }
  done
  return 0
}
waiting() { # is anyone alive in this queue?
  local t
  for t in "$STATE/$1".ticket.*; do
    alive "$t" && return 0
  done
  return 1
}
# A device is asked for by id (queue dev-<id>) or by class (queue q-<class>): the order holds across both
QUEUE="" MY_TICKET=""
ahead() { # <lock>: does someone who asked earlier, in the other queue, wait for this device?
  local id=${1#dev-} cls q t
  cls=$(class_of "$id")
  for q in "dev-$id" ${cls:+"q-$cls"}; do
    [ "$q" != "$QUEUE" ] || continue
    for t in "$STATE/$q".ticket.*; do
      [[ ${t#"$STATE/$q".ticket.} < $MY_TICKET ]] || continue
      if [ "$q" != "dev-$id" ]; then # a class request counts for the devices it asked for, not those of now
        if [ -e "$STATE/$q.for.${t##*.}" ]; then
          local wanted=""
          read -r wanted <"$STATE/$q.for.${t##*.}"
          case " $wanted " in *" $1 "*) ;; *) continue ;; esac
        elif [ -e "$STATE/$q.only.${t##*.}" ]; then [ "$id" = "$(first_id "$cls")" ] || continue
        fi
      fi
      alive "$t" && return 0
    done
  done
  return 1
}
try_lock() { # <descriptor> <locks...>: take the first free one and leave it in TAKEN
  local fd=$1 l; shift
  _berth_opened=""
  for l in "$@"; do
    case "$l" in dev-*) ahead "$l" && continue ;; esac
    eval "exec $fd>>\"\$STATE/\$l.lock\""
    flock_fd "$fd" 6 "$STATE/$l.lock" && { TAKEN=$l _berth_opened=""; return 0; }
    _berth_opened=$fd
  done
  return 1
}
# A job that calls berth again. BERTH_HOLDS has one "pid path" line for each lock held above it: what is
# there is used again, and what is not is never waited for when waiting could close a circle.
above() { # <lock>: a job above this one holds it
  local pid path
  while read -r pid path; do
    [ "$path" = "$STATE/$1" ] && grep -q " pid=$pid " "$path.owner" 2>/dev/null && busy "$1" && return 0
  done <<<"${BERTH_HOLDS:-}"
  return 1
}
locks_above() { # <name pattern>: the locks of this queue held above that match it
  local pid path
  while read -r pid path; do
    case "$path" in "$STATE/"$1) above "${path##*/}" && echo "${path##*/}" ;; esac
  done <<<"${BERTH_HOLDS:-}"
}
must_not_wait() { # <queue>: whoever holds it may be waiting for what is held above this request
  [ -n "$(locks_above "$LANE")$(locks_above "$LANE.*")" ] && return 0
  case "$1" in dir-*|tool-*) [ -n "$(locks_above '*')" ] ;; *) return 1 ;; esac
}
# Between projects: <root state>/waits/wait.<pid> says what a job asks for and which projects it holds.
circle() { # does the project asked for wait, directly or not, for one that this request holds?
  local reach=" $PROJECT " more=1 f target holding p
  while [ -n "$more" ]; do
    more=""
    for f in "$BERTH_ROOT_STATE"/waits/wait.*; do
      alive "$f" && read -r target holding <"$f" || continue
      case "$reach" in *" $target "*) continue ;; esac
      for p in $holding; do
        case "$reach" in *" $p "*) reach="$reach$target "; more=1; break ;; esac
      done
    done
  done
  for p in ${BERTH_CHAIN:-}; do
    [ "$p" = "$PROJECT" ] || case "$reach" in *" $p "*) return 0 ;; esac
  done
  return 1
}
waiting_from() { # <queue>: called while waiting; refuses a wait that would never end
  local p others=""
  must_not_wait "$1" && die "'$1' is taken, and waiting for it from inside a job could deadlock"
  for p in ${BERTH_CHAIN:-}; do [ "$p" = "$PROJECT" ] || others="$others $p"; done
  [ -n "$others" ] && [ -z "$DECLARED" ] || return 0
  DECLARED=1
  # one at a time: with -p, -m counts only for the last folder
  mkdir -p -m 700 "$BERTH_ROOT_STATE" && mkdir -p -m 700 "$BERTH_ROOT_STATE/waits" || die "cannot write to $BERTH_ROOT_STATE"
  echo "$PROJECT$others" > "$BERTH_ROOT_STATE/waits/wait.$$"
  if circle; then
    rm -f "$BERTH_ROOT_STATE/waits/wait.$$"
    die "'$PROJECT' is waiting for a project this job holds: waiting for it could deadlock"
  fi
}

now() { echo "${BERTH_URGENT:+0}$(perl -MTime::HiRes=time -e 'printf "%017.6f", time')"; }
LANE="" # build or run; empty for the lock of a remote copy
_berth_settled="" # has a resource: it was prepared for this job, which stays in this version
arrival="" # time of the request: it counts for all its locks, so waiting for one does not lose the place in others
_berth_held="" # "descriptor:lock" for each lock taken, what a newer version receives
_berth_prev="" # the same, as received from the version the request was waiting in
_berth_opened="" # descriptor opened by a try that did not get the lock
drop_others() { # <locks wanted, in order>: lets go of the received locks that are not wanted in the same place
  local held fd place broken="" keep=""
  for held in $_berth_prev; do
    fd=${held%%:*}; place=$((6 - fd)) # descriptor 5 is the first lock, 4 the second, 3 the third
    # after the first difference all go: holding a later lock while waiting for an earlier one could deadlock
    if [ -z "$broken" ] && [ "${!place:-}" = "${held#*:}" ]; then keep="$keep $held"
    else broken=1; release "$fd" "${held#*:}"; eval "exec $fd>&-"
    fi
  done
  _berth_prev=$keep
}
keep_only() { # <ticket or nothing>: drops this process's other tickets, left by the version it moved from
  local t
  for t in "$STATE"/*.ticket.*.$$; do [ "$t" = "$1" ] || rm -f "$t"; done
}
_berth_move=1 # the hand-over below and the format of the state; bin/berth of the new version says which ones it takes
_berth_copy=${DIR%/lib}
_berth_skip=" ${_berth_copy##*/} " # the copies this request already ran or refused: it goes to each at most once
move_on() { # <time of the request>: a newer install goes on with this request: same process, place and locks
  local code=${DIR%/*/lib} name takes new why
  [ -z "$_berth_settled$_berth_check" ] && [ -e "$code/.current" ] && read -r name takes <"$code/.current" || return 0
  case "$name" in ''|*/*) return 0 ;; esac
  case "$_berth_skip" in *" $name "*) return 0 ;; esac
  case " $takes " in *" $_berth_move "*) ;; *) return 0 ;; esac
  new=$code/$name
  _berth_skip="$_berth_skip$name "
  if ! why=$(COMMAND_TIMEOUT=20; BERTH_OWNER=$OWNER limited "the check of $name" "$new/lib/berth-core.sh" _check "${_berth_asked[@]}" 2>&1 </dev/null); then
    warn "$name does not take this request, which stays in v$VERSION: $(tail -1 <<<"$why")"; return 0
  fi
  local list=${_berth_held# }
  list=${list// /,}
  [ -z "$_berth_opened" ] || eval "exec $_berth_opened>&-" # not held: it must not arrive looking as if it were
  export BERTH_MOVED="$1 $OWNER ${list:--}$_berth_skip"
  local _berth_i name # the new version starts from this environment: tell it what berth changed in it
  for ((_berth_i = 0; _berth_i < ${#_berth_names[@]}; _berth_i++)); do
    name=${_berth_names[_berth_i]}
    [ "${!name-}" = "${_berth_values[_berth_i]}" ] || export "BERTH_WAS_$name=${_berth_values[_berth_i]}"
  done
  shopt -s execfail # what follows the exec is for when it fails
  # shellcheck disable=SC2093
  exec "$new/lib/berth-core.sh" "${_berth_asked[@]}"
  unset BERTH_MOVED
}
put() { # <file> <line>: a file that is there (the request moved here) is replaced whole, never seen empty
  if [ -n "$_berth_moved" ] && [ -e "$1" ]; then echo "$2" > "$STATE/.new.$$" && mv -f "$STATE/.new.$$" "$1"
  else echo "$2" > "$1"
  fi
}
# take <descriptor> <queue> <locks that serve...>: wait for the turn
take() {
  local fd=$1 q=$2 when ticket told="" l; shift 2
  DECLARED="" _berth_opened=""
  [ ! -e "$BERTH_ROOT_STATE/waits/wait.$$" ] || rm -f "$BERTH_ROOT_STATE/waits/wait.$$" # of an older process
  # a reservation outlives the job that asks for it, so it cannot use what the job holds
  if [ -z "${OUTLIVES:-}" ]; then
    for l in "$@"; do above "$l" && { TAKEN=$l; return 0; }; done
  fi
  # moved here with this lock already held: before the queue, where an urgent request would wait for it in turn
  case " $_berth_prev " in *" $fd:$1 "*)
    if flock_fd "$fd" 6 "$STATE/$1.lock"; then
      TAKEN=$1 _berth_held="$_berth_held $fd:$1"
      echo "$OWNER pid=$$ since=$(date '+%T') v$VERSION" > "$STATE/$1.owner"; return 0
    fi ;;
  esac
  # the leading zero sorts an urgent ticket ahead without changing the time the dashboard reads
  when=${BERTH_TICKET:-${arrival:-$(now)}}
  ticket="$STATE/$q.ticket.$when.$$"
  QUEUE=$q MY_TICKET="$when.$$"
  rm -f "$STATE/$q.only.$$" # leftover of an older process with the same number
  [ $# -eq 1 ] && : > "$STATE/$q.only.$$" # marked before the ticket appears
  case "$q" in q-*) put "$STATE/$q.for.$$" "$*" ;; esac
  put "$ticket" "$OWNER v$VERSION"
  while :; do
    if first_in_line "$q" "$ticket"; then try_lock "$fd" "$@" && break
    # someone who only takes the first one does not hold the other resources back from those behind
    elif [ $# -gt 1 ] && first_in_line "$q" "$ticket" flex; then try_lock "$fd" "${@:2}" && break
    fi
    waiting_from "$q"
    [ -s "$ticket" ] || put "$ticket" "$OWNER v$VERSION" # emptied by a watchdog that took this process for dead
    [ -z "$_berth_moved" ] || [ -n "$told" ] || keep_only "$ticket"
    move_on "$when"
    [ -n "$told" ] || { warn "waiting in queue '$q' (held by: $(cat "$STATE/$1.owner" 2>/dev/null))"; told=1; }
    sleep "$POLL"
  done
  rm -f "$ticket" "$STATE/$q.only.$$" "$STATE/$q.for.$$" "$BERTH_ROOT_STATE/waits/wait.$$"
  echo "$OWNER pid=$$ since=$(date '+%T') v$VERSION" > "$STATE/$TAKEN.owner"
  _berth_held="$_berth_held $fd:$TAKEN" _berth_opened=""
}
# release <descriptor> <lock>: releases even if a child process still has the descriptor open
release() {
  above "$2" && return 0 # used, not taken: it stays with the job above
  rm -f "$STATE/$2.owner"
  flock_fd "$1" 8
}

rule_values() { # <field>: its value in every rule in force, one per line
  local f v
  while IFS= read -r f; do
    v=$(field "$f" "$1"); [ -z "$v" ] || printf '%s\n' "$v"
  done <<<"$(definitions rules disabled_rules BERTH_DISABLED_RULES)"
}
rule_words() { echo $(rule_values "$1" | tr ' ' '\n' | sort -u); }
every_rule_words() { # <field>: from all rules, off ones too: what protects a folder stays
  local f
  echo $(while IFS= read -r f; do field "$f" "$1"; done <<<"$(definitions rules none BERTH_NO_SUCH_SETTING)" | tr ' ' '\n' | sort -u)
}

ide_compiling() { # is one of the rules' compilers running under an IDE of theirs (yours, outside the queue)?
  local ide compilers
  ide=$(rule_values ide | paste -sd '|' -)
  [ -n "$ide" ] || return 1
  compilers=" $(rule_words compilers) "
  ps -ww -axo pid=,ppid=,comm= | awk -v ide="$ide" -v list="$compilers" '{p=$1; pp[p]=$2; $1=""; $2=""; sub(/^ +/, ""); c[p]=$0}
    END { for (p in c) { n=split(c[p], part, "/"); if (!index(list, " " part[n] " ")) continue
            a=pp[p]; k=0
            while (a>1 && k++<10) { if (c[a] ~ ide) exit 0; a=pp[a] } }
          exit 1 }'
}
wait_for_ide() {
  [ "$WAIT_FOR_IDE" = 1 ] || return 0
  local i=0
  while ide_compiling && [ $i -lt 60 ]; do [ $i -eq 0 ] && warn "your IDE is compiling; waiting up to 10 min"; sleep 10; i=$((i + 1)); done
}

# ---------------------------------------------------------------- tool rules

field() { # <file> <key>: its last value; spaces around the key and the value do not count. No programs: it runs a lot
  local line rest v=""
  while IFS= read -r line || [ -n "$line" ]; do
    line=${line#"${line%%[![:space:]]*}"}
    case "$line" in "$2"*)
      rest=${line#"$2"}; rest=${rest#"${rest%%[![:space:]]*}"}
      case "$rest" in =*) v=${rest#=}; v=${v#"${v%%[![:space:]]*}"}; v=${v%"${v##*[![:space:]]}"} ;; esac ;;
    esac
  done 2>/dev/null <"$1"
  [ -z "$v" ] || printf '%s\n' "$v"
}

definitions() { # <folder> <disabled key> <variable>: files in force, by name: project, then yours, then packaged
  local f n off seen=" " from
  off=" $(cfg "$3" "$2" "") "
  for from in "$CONF" "${BERTH_ROOT_CONFIG:-$CONF}" "$DIR/../share"; do
    for f in "$from/$1"/*.conf; do
      [ -f "$f" ] || continue
      n=${f##*/}; n=${n%.conf}
      case "$off$seen" in *" $n "*) continue ;; esac
      seen="$seen$n "
      echo "$f"
    done
  done
}

has_word() { # <word> <arguments...>
  local a=$1 x; shift
  for x in "$@"; do [ "$x" = "$a" ] && return 0; done
  return 1
}
has_flag() { # <flag> <arguments...>: "-j", "-j4" and "--jobs=4" count
  local f=$1 x; shift
  for x in "$@"; do
    case "$x" in "$f"|"$f="*|"$f:"*) return 0 ;; esac
    case "$f" in -[A-Za-z]) case "$x" in "$f"[0-9]*) return 0 ;; esac ;; esac
  done
  return 1
}

# Picks the rule of a command: RULE (by program name; one that names an action beats the general one) and
# DETECTED (a rule that also applies to a script, by the command text or the files in the folder).
pick_rule() { # <lane> <program> <arguments...>
  local lane=$1 prog=$2 f a list actions general="" word file; shift 2
  RULE="" DETECTED=""
  list=$(definitions rules disabled_rules BERTH_DISABLED_RULES) # before set -f: the list needs globbing
  set -f
  while IFS= read -r f; do
    case " $(field "$f" programs) " in
      *" $prog "*)
        actions=$(field "$f" actions)
        if [ -z "$actions" ]; then [ -n "$general" ] || general=$f
        elif [ -z "$RULE" ]; then for a in $actions; do has_word "$a" "$@" && { RULE=$f; break; }; done
        fi ;;
    esac
  done <<<"$list"
  [ -n "$RULE" ] || RULE=$general
  if [ -z "$RULE" ]; then
    while IFS= read -r f; do
      word=$(field "$f" detect_word)
      [ -n "$word" ] && [ "$(field "$f" lane)" = "$lane" ] || continue
      case "$prog $*" in *"$word"*) DETECTED=$f ;; esac
      for file in $(field "$f" detect_files); do [ -f "$file" ] && DETECTED=$f; done
      [ -n "$DETECTED" ] && break
    done <<<"$list"
  fi
  set +f
}

# A rule may `append` words to the command: on one architecture, when an argument matches `append_when`
# (`first+second` for two in a row) and none matches `append_unless`.
should_append() { # <rule> <arguments...>
  local rule=$1 arch when unless p x previous="" hit=""
  shift
  [ -n "$(field "$rule" append)" ] || return 1
  arch=$(field "$rule" append_arch)
  [ -z "$arch" ] || [ "$(uname -m)" = "$arch" ] || return 1
  read -ra when <<<"$(field "$rule" append_when)"
  read -ra unless <<<"$(field "$rule" append_unless)"
  [ ${#when[@]} -gt 0 ] || hit=1
  for x in "$@"; do
    for p in ${unless[@]+"${unless[@]}"}; do
      case "$x" in $p) return 1 ;; esac
    done
    for p in ${when[@]+"${when[@]}"}; do
      case "$p" in
        *+*) case "$previous" in ${p%%+*}) case "$x" in ${p#*+}) hit=1 ;; esac ;; esac ;;
        *) case "$x" in $p) hit=1 ;; esac ;;
      esac
    done
    previous=$x
  done
  [ -n "$hit" ]
}

# ---------------------------------------------------------------- build and run

wait_group() { # <process group>: it was told to stop; after KILL_AFTER seconds it is made to
  local n=0
  while kill -0 -- "-$1" 2>/dev/null && [ $n -lt $((KILL_AFTER * 5)) ]; do sleep 0.2; n=$((n + 1)); done
  kill -KILL -- "-$1" 2>/dev/null
}

read_folder() { # <lock>: tests share it, so they run together; a build of that folder waits for all of them
  above "$1" && return 0
  local told=""
  exec 6>>"$STATE/$1.lock"
  until flock_fd 6 5; do # shared, without blocking
    [ -n "$told" ] || { warn "waiting for the build writing this folder ($(cat "$STATE/$1.owner" 2>/dev/null))"; told=1; }
    sleep "$POLL"
  done
}
real_path() { python3 -I -c 'import os, sys; print(os.path.realpath(sys.argv[1]))' "$1"; } # it may not exist yet

reservation_serves() { # <class or nothing>: refuses a resource that is not the one this owner reserved
  local mark="$STATE/active.$OWNER.run" held
  [ -n "$1" ] && reservation_alive "$mark" || return 0
  held=$(cat "$mark" 2>/dev/null)
  serves "$held" "$1" || die "you hold a reservation of $held, which is not '$1': release it first (berth release $OWNER)"
}
no_second_device() { # <class> <locks that would serve>: a job that holds a device does not get another one
  local l mine=""
  for l in $2; do above "$l" && mine=1; done
  l=$(locks_above 'dev-*' | head -1)
  [ -n "$mine" ] || [ -z "$l" ] || die "this job runs inside one that holds ${l#dev-}, which is not '$1': a second device could deadlock"
}
rule_env_read() { # keeps what the rule gives the job, read before any wait: the file may not be there after it
  local x t
  [ -n "$rule" ] || return 0
  env_add=$(sed -n 's/^[[:space:]]*env[[:space:]]*=[[:space:]]*//p' "$rule")
  env_unset=$(sed -n 's/^[[:space:]]*env_default[[:space:]]*=[[:space:]]*//p' "$rule")
  while IFS= read -r x; do # a bad rule fails here, not after the wait with the resource held
    t=${x%%=*}
    [ -z "$x" ] || case "$t" in
      ''|*[!A-Za-z0-9_]*) die "invalid variable name in ${rule##*/}: $t" ;;
      [0-9]*) warn "ignoring '$t' in ${rule##*/}: a variable name does not start with a digit" ;;
    esac
  done <<END
$env_add
$env_unset
END
}
rule_env() { # gives the job those variables, once. Uses run_job's
  local x t
  [ -z "$env_done" ] || return 0
  env_done=1
  # shellcheck disable=SC2163 # it holds NAME=value
  [ -z "$disk_env" ] || export "$disk_env"
  while IFS= read -r x; do # env=NAME=value (appended to whatever is there)
    [ -n "$x" ] || continue
    t=${x%%=*}; x=${x#*=}
    case "$t" in [0-9]*) continue ;; esac # bash 5 would end berth on it
    x=${x//\{jobs\}/$JOBS}
    export "$t=${!t:+${!t} }$x"
  done <<END
$env_add
END
  while IFS= read -r x; do # env_default=NAME=value (only if you have not set it)
    [ -n "$x" ] || continue
    t=${x%%=*}; x=${x#*=}
    case "$t" in [0-9]*) continue ;; esac
    [ -n "${!t:-}" ] || export "$t=${x//\{jobs\}/$JOBS}"
  done <<END
$env_unset
END
  return 0
}
# ---------------------------------------------------------------- disks

disks_file() { echo "${BERTH_ROOT_CONFIG:-$CONF}/disks"; }
disk_names() { [ ! -f "$(disks_file)" ] || sed -n 's/^\([A-Za-z][A-Za-z0-9_-]*\)[[:space:]]*=.*/\1/p' "$(disks_file)"; }
disk_folder() { [ ! -f "$(disks_file)" ] || field "$(disks_file)" "$1"; }
disk_usable() { # <name>: there, writable and with room left
  local d min free
  d=$(disk_folder "$1")
  [ -n "$d" ] && [ -d "$d" ] && [ -w "$d" ] || return 1
  min=$(disk_folder "$1.min_free_gb")
  number min_free "${min:-$DISK_RISK}" 0 "$DISK_RISK"; min=$NUM
  free=$(df -Pk "$d" | awk 'NR==2{printf "%d\n", $4 / 1048576}')
  [ "${free:-0}" -ge "$min" ]
}
matches() { # <rule> <field> <arguments...>: one of the arguments matches one of the field's patterns
  local patterns p x
  read -ra patterns <<<"$(field "$1" "$2")"
  shift 2
  for p in ${patterns[@]+"${patterns[@]}"}; do for x in "$@"; do case "$x" in $p) return 0 ;; esac; done; done
  return 1
}
# a {disk} or {dd} of berth's, not the ${dd} of a script
unshell() { local t=$1; t=${t//\$\{disk\}/}; echo "${t//\$\{dd\}/}"; }
fill_disk() { # <argument>: its placeholders, filled in FILLED
  local x=$1 keep=$'\001'
  x=${x//\$\{dd\}/${keep}d}; x=${x//\$\{disk\}/${keep}k}
  x=${x//\{dd\}/$disk_root/DerivedData}; x=${x//\{disk\}/$disk_root}
  x=${x//${keep}d/\$\{dd\}}; FILLED=${x//${keep}k/\$\{disk\}}
}
# Chooses where this job writes and sets disk_args, its arguments after that. Uses run_job's.
pick_disk() { # <lane> <arguments...>
  local lane=$1 asked="" inject="" name="" x f t folder key
  shift
  disk_args=("$@")
  if [ -z "$(disk_names)" ]; then # without disks nothing changes
    case "$disk_want" in ''|none) return 0 ;; *) die "unknown disk '$disk_want' (berth disk)" ;; esac
  fi
  case "$(unshell "$*")" in *'{disk}'*|*'{dd}'*) asked=1 ;; esac
  [ -z "$disk_want" ] || [ "$disk_want" = none ] || [ -n "$(disk_folder "$disk_want")" ] || die "unknown disk '$disk_want' (berth disk)"
  if [ -n "$rule" ] && { [ -n "$(field "$rule" disk)" ] || [ -n "$(field "$rule" disk_env)" ]; }; then
    inject=1
    matches "$rule" disk_unless "$@" && inject=""
    [ -z "$(field "$rule" disk_when)" ] || matches "$rule" disk_when "$@" || inject=""
  fi
  [ -n "$asked$inject" ] || return 0
  key=$(printf %s "$PWD" | cksum | cut -d' ' -f1)
  # where the last build from this folder wrote: what runs tests looks there
  [ -z "$inject" ] || disk_note="$STATE/last-disk.$key"
  if [ "$disk_want" = none ]; then
    [ -z "$asked" ] || die "{disk} and {dd} need a disk, and this asks for none"
    return 0
  fi
  if [ -n "$disk_want" ]; then
    disk_usable "$disk_want" || die "disk '$disk_want' is not there or is full"
    name=$disk_want
  else
    if [ "$lane" = run ] && [ -f "$STATE/last-disk.$key" ]; then
      read -r x <"$STATE/last-disk.$key"
      [ "$x" != none ] || return 0 # it was built in the tool's own folder
      folder=$(disk_folder "$x")
      if [ -n "$folder" ]; then
        [ -d "$folder" ] || die "the build from this folder is on disk '$x', which is not there: plug it in, or build again"
        name=$x # even if that disk got full since
      fi
    fi
    if [ -z "$name" ]; then for x in $(disk_names); do disk_usable "$x" && { name=$x; break; }; done; fi
  fi
  if [ -z "$name" ]; then
    [ -z "$asked" ] || die "no disk is available for {disk}: berth disk shows them"
    warn "no disk is available, using the tool's own folder (berth disk)"
    return 0
  fi
  disk_name=$name
  x=${PWD##*/}; x=${x#"${x%%[!.]*}"} # a name starting with a dot would be hidden from the purge
  disk_root="$(disk_folder "$name")/berth-cache/$PROJECT/$(printf %s "$x" | tr -c 'A-Za-z0-9._-' '-')-$key"
  disk_args=()
  for x in "$@"; do fill_disk "$x"; disk_args+=("$FILLED"); done
  [ -n "$inject" ] || return 0
  local sub words=() args=() added=""
  sub=$(field "$rule" disk_folder); sub=$disk_root/${sub:-build}
  x=$(field "$rule" disk_env) # NAME=value, only if you have not set it
  if [ -n "$x" ]; then
    t=${x%%=*}
    for f in $t $(field "$rule" disk_env_unless); do [ -z "${!f:-}" ] || t=""; done
    [ -z "$t" ] || { disk_env=$x; disk_env=${disk_env//\{folder\}/$sub}; }
  fi
  x=$(field "$rule" disk)
  [ -n "$x" ] || return 0
  for f in $(field "$rule" disk_present); do has_flag "$f" "$@" && return 0; done
  read -ra words <<<"$x"
  words=("${words[@]//\{folder\}/$sub}")
  [ "$lane" != run ] || disk_unlocked=$sub # tests only read the build: on two simulators they run together
  if [ "$(field "$rule" jobs_position)" = after_action ]; then
    for t in "${disk_args[@]}"; do
      args+=("$t")
      [ -z "$added" ] && case " $(field "$rule" actions) " in *" $t "*) args+=("${words[@]}"); added=1 ;; esac
    done
    disk_args=("${args[@]}")
  else
    disk_args+=("${words[@]}")
  fi
}
hold_disk() { # the folder, with a shared lock on its marker for as long as the job lives: a purge leaves it alone
  [ -n "$disk_root" ] || return 0
  local marker=$disk_root/.berth-cache tries=0
  # taken before queueing: nothing is held yet if the disk turns out to be unusable
  until mkdir -p "$disk_root" 2>/dev/null && { exec 7>>"$marker"; } 2>/dev/null && flock_fd 7 1 "$marker"; do
    tries=$((tries + 1)) # a purge may have taken the folder away just now
    [ $tries -lt 20 ] || die "cannot use $disk_root: is the disk there, and does it support file locks?"
    sleep 0.1
  done
  touch -c "$marker"
}
note_disk() { # for a build that worked: where its tests will find it
  [ -z "$disk_note" ] || [ "$LANE" != build ] || echo "${disk_name:-none}" >"$disk_note"
}

emit() { # <event> <NAME=value>...: your events/*.conf. Nothing waits for them, and no lock goes with them
  [ -z "${BERTH_IN_EVENT:-}" ] || return 0
  compgen -G "$CONF/events/*.conf" >/dev/null || compgen -G "${BERTH_ROOT_CONFIG:-$CONF}/events/*.conf" >/dev/null || return 0
  python3 -I -B "$DIR/events.py" "$@" </dev/null >>"$STATE/events.log" 2>&1 3>&- 4>&- 5>&- 6>&- 7>&- 8>&- 9>&- &
}

run_job() { # <build|run> [--sim x] -- command
  local lane=$1; shift
  LANE=$lane
  local device="" class="" locks="" reserved="" folder_locks="" env_done="" env_add="" env_unset="" prog rule allowed reason pattern x previous t fd
  local disk_want="" disk_args=() disk_root="" disk_env="" disk_name="" disk_note="" disk_unlocked=""
  if [ "${1:-}" = --disk ]; then disk_want=$2; shift 2; fi
  if [ "${1:-}" = --sim ]; then
    class=$2; shift 2
    check_resource "$class"
  fi
  [ "${1:-}" = -- ] && shift
  [ $# -gt 0 ] || die "missing command"
  case "${BERTH_TICKET:-}" in *[!0-9.]*) die "BERTH_TICKET is the time of the previous ticket, digits and dot only" ;; esac
  if [ "$lane" = build ]; then
    [ -z "$class" ] || die "a build takes no resource (simulator): compile for a generic destination"
    [ "${BERTH_NO_BUILD:-}" != 1 ] && ! reservation_alive "$STATE/active.$OWNER.run" || die "whoever holds a run slot or a resource cannot ask for a build (both would deadlock): release first"
  fi

  prog=${1##*/}
  case "$prog" in npx|bunx) [ $# -gt 1 ] && prog=${2##*/} ;; esac
  pick_rule "$lane" "$prog" "$@"
  rule=${RULE:-$DETECTED}

  if [ -n "$rule" ]; then
    reason=$(field "$rule" reason)
    [ "$(field "$rule" forbidden)" = 1 ] && die "${reason:-command refused by rule ${rule##*/}}"
    pattern=$(field "$rule" forbid_pattern)
    if [ -n "$pattern" ]; then
      local patterns
      IFS='|' read -ra patterns <<<"$pattern" # several, separated by |
      for x in ${patterns[@]+"${patterns[@]}"}; do
        case "$*" in $x) die "$(field "$rule" forbid_reason)" ;; esac
      done
    fi
    allowed=$(field "$rule" lane)
    [ -z "$allowed" ] || [ "$allowed" = "$lane" ] || die "${reason:-that command belongs in the $allowed lane}"

    # core limit: a command-line option and/or environment variables
    x=$(field "$rule" jobs)
    if [ -n "$x" ] && [ -n "$RULE" ]; then
      local present="" f
      for f in $(field "$rule" jobs_present); do has_flag "$f" "$@" && present=1; done
      if [ -z "$present" ]; then
        x=${x//\{jobs\}/$JOBS}
        if [ "$(field "$rule" jobs_position)" = after_action ]; then
          local args=() added=""
          for t in "$@"; do
            args+=("$t")
            [ -z "$added" ] && case " $(field "$rule" actions) " in *" $t "*) args+=($x); added=1 ;; esac
          done
          set -- "${args[@]}"
        else
          set -- "$@" $x
        fi
      fi
    fi
    if should_append "$rule" "$@"; then
      local extra
      read -ra extra <<<"$(field "$rule" append)"
      set -- "$@" "${extra[@]}"
    fi
  fi

  pick_disk "$lane" "$@"
  set -- "${disk_args[@]}"

  # every refusal comes before the check answers, or a request would move and then be lost
  rule_env_read
  [ "$lane" != run ] || reservation_serves "$class"
  if [ -n "$class" ] && [ -n "${BERTH_HOLDS:-}" ] && ! { [ "$lane" = run ] && reservation_alive "$STATE/active.$OWNER.run"; }; then
    locks=$(locks_for "$class")
    case "$*" in *'{udid}'*|*'{id}'*) ;; *) locks=${locks%%$'\n'*} ;; esac
    no_second_device "$class" "$locks"
  fi
  [ -z "$_berth_check" ] || exit 0 # accepted: nothing was taken or written so far
  hold_disk
  # whoever already reserved the resource uses their own reservation, and only for what it holds
  local mark="$STATE/active.$OWNER.run" held="" use="$STATE/user.$OWNER.$$"
  if [ "$lane" = run ] && reservation_alive "$mark"; then
    held=$(cat "$mark" 2>/dev/null)
    reservation_serves "$class" # again: it may have been made while waiting
    echo "$held" > "$use.tmp" && mv "$use.tmp" "$use" # the reservation is not dropped while this job lives
    if [ -e "$mark" ]; then reserved=1; else rm -f "$use"; fi
  fi

  # Folder and tool locks come before the resource: waiting for one does not hold a device idle.
  arrival=${BERTH_TICKET:-${arrival:-$(now)}}
  if [ -z "$reserved" ]; then
    previous=""
    local set_of
    local lock_options=${LOCK_OPTIONS:-$(every_rule_words lock_options)}
    for x in "$@"; do
      for t in $lock_options; do
        # with {udid} in the path each resource has its own folder, and the resource lock already separates them
        [ "$previous" = "$t" ] && [ "$x" != "$disk_unlocked" ] && case "$x" in *'{udid}'*|*'{id}'*) ;; *) folder_locks="$folder_locks dir-$(printf %s "$(real_path "$x")" | cksum | cut -d' ' -f1)" ;; esac
      done
      previous=$x
    done
    [ -n "$rule" ] && x=$(field "$rule" exclusive) && [ -n "$x" ] && folder_locks="$folder_locks tool-$x"
    # always in the same order, so two requests never wait on each other
    folder_locks=$(printf '%s\n' $folder_locks | sort -u)
    set_of=($folder_locks)
    [ ${#set_of[@]} -le 3 ] || warn "only 3 output folders or tools can be locked at once: the rest is not protected"
    folder_locks=${set_of[*]:0:3}
    [ -z "$_berth_moved" ] || drop_others $folder_locks
    fd=5
    for t in $folder_locks; do take $fd "$t" "$t"; fd=$((fd - 1)); done
  fi

  # tests reading a build on a disk hold its folder from here to their end
  [ -z "$disk_unlocked" ] || read_folder "dir-$(printf %s "$(real_path "$disk_unlocked")" | cksum | cut -d' ' -f1)"

  [ -z "$_berth_moved" ] || [ -z "$reserved" ] || drop_others
  local fresh="" device_var=""
  if [ -n "$class" ]; then
    locks=$(locks_for "$class")
    if [ -n "$reserved" ]; then
      device=$held
    else
      # without {udid} in the command there may be a fixed id inside it: stick to the first resource
      case "$*" in *'{udid}'*|*'{id}'*) ;; *) locks=${locks%%$'\n'*} ;; esac
      local mine="" l
      for l in $locks; do above "$l" && mine=$l; done
      take 8 "$(queue_for "$class")" $locks
      _berth_settled=1
      device=${TAKEN#dev-}
      [ -n "$mine" ] || fresh=$device # prepared once there is a slot, so that nothing is started just to wait
    fi
    local args=()
    for x in "$@"; do x=${x//\{udid\}/$device}; args+=("${x//\{id\}/$device}"); done
    set -- "${args[@]}"
    export BERTH_UDID=$device BERTH_ID=$device
    device_env "$device"
  fi
  local slot=""
  if [ -z "$reserved" ]; then
    take 9 "$lane" $(slots_of "$lane")
    slot=$TAKEN
  fi
  [ -z "$_berth_moved" ] || keep_only ""
  # the note of a wait between projects: empty, it counts for nothing (the watchdog removes it later)
  [ -z "$_berth_moved" ] || [ ! -e "$BERTH_ROOT_STATE/waits/wait.$$" ] || : > "$BERTH_ROOT_STATE/waits/wait.$$"
  rule_env # after the waits, so a request that moves does not take the variables along
  [ -z "$fresh" ] || prepare_device "$fresh" # the erase and before. commands see the rule's variables too
  [ "$lane" = build ] && wait_for_ide
  disk_at_risk && warn "WARNING: only $(disk_free) GB free on disk (your risk limit is $DISK_RISK GB)"
  [ "$lane" = run ] && export BERTH_NO_BUILD=1

  # short summary for the dashboard history
  local what=$prog start job timer rc
  for x in $(rule_words shows); do has_word "$x" "$@" && { what="$prog $x"; break; }; done
  start=$(date +%s)
  # berth commands inside the job go to this project, or to the one in jobs_use
  local children niced=(nice -n 10)
  children=$(cfg BERTH_JOBS_USE jobs_use "$PROJECT")
  [ -z "${BERTH_NICED:-}" ] || niced=() # a job inside a job is not lowered twice
  # a signal to berth stops the job, and nothing is released before the job is gone
  job="" cancelled=""
  trap 'cancelled=130; [ -z "$job" ] || kill -TERM -- "-$job" 2>/dev/null' INT
  trap 'cancelled=143; [ -z "$job" ] || kill -TERM -- "-$job" 2>/dev/null' TERM
  trap 'cancelled=129; [ -z "$job" ] || kill -TERM -- "-$job" 2>/dev/null' HUP
  # what the job holds, for the berth commands it may run
  local holds=${BERTH_HOLDS:-} l g
  if [ -n "$reserved" ]; then
    g=$(cat "$mark.guard" 2>/dev/null)
    for l in "$STATE"/*.owner; do
      [ -z "$g" ] || ! grep -q " pid=$g " "$l" 2>/dev/null || holds="$holds"$'\n'"$g ${l%.owner}"
    done
  else
    for l in $slot ${device:+dev-$device} $folder_locks; do
      above "$l" || holds="$holds"$'\n'"$$ $STATE/$l"
    done
  fi
  # the job has its own process group, so reading the terminal would suspend it, with the slot held
  [ ! -t 0 ] || exec </dev/null
  trap '' TTIN TTOU # nor /dev/tty: ignored, which the job inherits, the read fails instead of suspending it
  # told to stop before there is a job: none of it starts. A signal sent to a process just made can be lost
  [ -z "$cancelled" ] || set -- true
  # taken before the caller's variables come back, which may have any of these names
  local _berth_cmd _berth_job=("$holds" "$children" "${BERTH_CHAIN:-} $PROJECT") _berth_ruled="" x
  _berth_cmd=(${niced[@]+"${niced[@]}"} "$@")
  while IFS= read -r x; do _berth_ruled="$_berth_ruled ${x%%=*}"; done <<<"$env_add" # the rule appends to these
  _berth_ruled="$_berth_ruled ${disk_env%%=*} $device_var" # and these point at the disk and the device
  set -m
  (
    caller_env "$_berth_ruled"
    export BERTH_HOLDS="${_berth_job[0]}" BERTH_PROJECT="${_berth_job[1]}" BERTH_CHAIN="${_berth_job[2]}" BERTH_NICED=1
    case "$(type -t -- "${_berth_cmd[0]}")" in
      file|'') exec "${_berth_cmd[@]}" ;; # the job takes the place of this shell
      *) "${_berth_cmd[@]}" ;;
    esac
  ) &
  job=$!
  echo "$job" > "$STATE/job.$$" # its process group: still there if berth is killed
  # the time limit: it goes away with the job, so that a killed berth leaves nothing that would signal later
  ( exec 6>&- # the folder tests read: like the other locks, the timer does not hold it
    end=$((SECONDS + TIMEOUT_MIN * 60))
    while kill -0 -- "-$job" 2>/dev/null; do
      if [ $SECONDS -ge $end ]; then
        echo "berth: $TIMEOUT_MIN min limit reached, stopping this job" >&2
        kill -TERM -- "-$job"; wait_group $job; break
      fi
      sleep 1
    done ) 3>&- 4>&- 5>&- 7>&- 8>&- 9>&- &
  timer=$!
  set +m
  # a signal that came while the job was being made may not have reached it: send it again, and insist
  [ -z "$cancelled" ] || { kill -TERM -- "-$job" 2>/dev/null; wait_group $job 2>/dev/null; }
  wait $job 2>/dev/null; rc=$? # quiet: bash would print "Killed" with the whole command line
  local over=""
  [ $(($(date +%s) - start)) -lt $((TIMEOUT_MIN * 60)) ] || over=124
  if [ -n "$cancelled$over" ]; then
    # the signal interrupted the wait, or what the job started is still running
    wait_group $job 2>/dev/null
    wait $job 2>/dev/null; rc=$?
    [ "$rc" != 0 ] || rc=${cancelled:-$over}
  fi
  kill -- -$timer 2>/dev/null
  rm -f "$STATE/job.$$"
  [ "$rc" != 0 ] || note_disk
  [ -z "$disk_unlocked" ] || exec 6>&-
  [ -z "$disk_root" ] || { touch -c "$disk_root/.berth-cache"; exec 7>&-; } # its age counts from here
  local spent=$(($(date +%s) - start))
  printf '%s\t%s\t%s\t%s\t%s\t%s\n' "$(date +%s)" "$lane" "$OWNER" "$spent" "$rc" "$what" >> "$STATE/history.tsv"
  if [ -z "$reserved" ]; then
    [ -z "$device" ] || above "dev-$device" || tidy "$device"
    release 9 "$slot"
    fd=5
    for t in $folder_locks; do release $fd "$t"; fd=$((fd - 1)); done
    [ -n "$device" ] && release 8 "dev-$device"
  else
    [ ! -e "$mark" ] || touch -c "$mark" # used just now: its time starts again
    rm -f "$use"
  fi
  emit finished "LANE=$lane" "OWNER=$OWNER" "SECONDS=$spent" "RC=$rc" "TEXT=$what" # once nothing is held
  exit $rc
}

# ---------------------------------------------------------------- reservations

serves() { # <held id> <class|id>: is what is held one of the resources asked for?
  case " $(echo $(locks_for "$2")) " in *" dev-$1 "*) return 0 ;; esac
  return 1
}
reservation_alive() { # <mark>: it is there and its guardian lives (no .guard: made by an older berth)
  local g
  [ -e "$1" ] || return 1
  g=$(cat "$1.guard" 2>/dev/null)
  [ -n "$g" ] || return 0
  case "$(ps -ww -p "$g" -o command= 2>/dev/null)" in *berth-core.sh*) return 0 ;; esac
  return 1
}
job_alive() { # <berth pid>: what it started is still running, even if berth itself is gone
  local g
  g=$(cat "$STATE/job.$1" 2>/dev/null)
  [ -n "$g" ] && kill -0 -- "-$g" 2>/dev/null
}
being_used() { # <held id>: is a job of this owner running on it?
  local f
  for f in "$STATE/user.$OWNER".*; do
    case "${f#"$STATE/user.$OWNER."}" in ''|*[!0-9]*) continue ;; esac
    if alive "$f" || job_alive "${f##*.}"; then [ "$(cat "$f" 2>/dev/null)" = "$1" ] && return 0; else rm -f "$f"; fi
  done
  return 1
}

# guardian process: holds the slot while the "active" mark exists (and the watched pid lives), and for
# as long as a job runs on it. The .guard file says which guardian the mark belongs to.
_hold() { # <lane> <watched pid|0> <minutes> [resource]
  local lane=$1 watched=$2 minutes=$3 target=${4:-} device="" locks slot
  active="$STATE/active.$OWNER.$lane"
  LANE=$lane OUTLIVES=1
  if [ -n "$_berth_check" ]; then
    [ -z "$target" ] || check_resource "$target" # turned off or removed since: the request stays where it is
    exit 0
  fi
  if [ -n "$target" ]; then
    locks=$(locks_for "$target")
    take 8 "$(queue_for "$target")" $locks
    _berth_settled=1
    device=${TAKEN#dev-}
  fi
  take 9 "$lane" $(slots_of "$lane")
  slot=$TAKEN
  [ -z "$device" ] || prepare_device "$device"
  [ "$lane" = build ] && wait_for_ide
  echo $$ > "$active.guard"
  echo "$device" > "$active.tmp" && mv "$active.tmp" "$active"
  local expired
  while [ -e "$active" ] && [ "$(cat "$active.guard" 2>/dev/null)" = $$ ]; do
    expired=""
    [ -n "$(find "$active" -mmin -"$minutes" 2>/dev/null)" ] || expired=1
    if [ -n "$expired" ] || { [ "$watched" != 0 ] && ! kill -0 "$watched" 2>/dev/null; }; then
      being_used "$device" || break
      [ -z "$expired" ] || touch -c "$active"
    fi
    sleep "$POLL"
  done
  # a newer reservation of the same owner keeps its mark
  [ "$(cat "$active.guard" 2>/dev/null)" != $$ ] || rm -f "$active" "$active.guard"
  while being_used "$device"; do sleep "$POLL"; done # released while a job still runs
  [ -n "$device" ] && tidy "$device"
  release 9 "$slot"
  [ -n "$device" ] && release 8 "dev-$device"
}

hold_reservation() { # <lane> <watched pid|0> <minutes> [resource]: returns once the slot belongs to this owner
  local active="$STATE/active.$OWNER.$1" g
  if reservation_alive "$active"; then
    local held
    held=$(cat "$active" 2>/dev/null)
    [ -z "${4:-}" ] || serves "$held" "$4" || die "you already hold $held, which is not '$4': release it first (berth release $OWNER)"
    touch -c "$active"; return 0
  fi
  rm -f "$active" "$active.guard" # left by a guardian that died
  BERTH_OWNER=$OWNER nohup "$SELF" _hold "$@" </dev/null >"$STATE/guardian.$OWNER.$1.log" 2>&1 &
  g=$!
  trap "kill $g 2>/dev/null; exit 130" INT TERM HUP
  while [ ! -e "$active" ]; do
    kill -0 $g 2>/dev/null || die "the guardian exited: $(tail -2 "$STATE/guardian.$OWNER.$1.log")"
    sleep 0.2
  done
  trap - INT TERM HUP
}

# ---------------------------------------------------------------- status

show() { # <label> <lock> [waiting queue]
  local t q=${3:-$2}
  if busy "$2"; then echo "$1: $(cat "$STATE/$2.owner" 2>/dev/null)"; else echo "$1: free"; fi
  for t in "$STATE/$q".ticket.*; do
    alive "$t" && echo "   waiting: $(cat "$t")"
  done
}
show_class() {
  local c=$1 id i=1 n
  for id in $(all_ids "$c"); do
    n=$c; [ $i -gt 1 ] && n="$c#$i"
    if is_disabled "$id"; then echo "$n: off"
    elif [ "$id" = "$(first_id "$c")" ]; then show "$n" "dev-$id" "q-$c"
    else show "$n" "dev-$id"
    fi
    i=$((i + 1))
  done
}
status() {
  local n c i lane l t g
  for lane in build run; do
    i=1
    for n in $(slots_of $lane); do
      if [ $i = 1 ]; then show "$n" "$n"; else show "$n" "$n" "$n.no-queue"; fi
      i=$((i + 1))
    done
  done
  for c in $(classes); do [ -n "$(value_of "group.$c")" ] || show_class "$c"; done
  while IFS= read -r g; do # then one block per group, in the order each first appears
    [ -n "$g" ] || continue
    echo "== $g =="
    for c in $(classes); do [ "$(value_of "group.$c")" = "$g" ] && show_class "$c"; done
  done <<EOT
$(for c in $(classes); do value_of "group.$c"; done | awk '!seen[$0]++')
EOT
  for l in "$STATE"/tool-*.lock; do [ -e "$l" ] && { t=${l##*/}; t=${t%.lock}; show "${t#tool-} (one at a time)" "$t"; }; done
  for l in "$STATE"/dir-*.lock; do # whoever waits for a folder does not show up in slots or resources yet
    t=${l##*/}; t=${t%.lock}
    waiting "$t" && show "output folder in use" "$t"
  done
  # commands run from these files: say so when they are not the usual ones
  [ "${BERTH_ROOT_CONFIG:-$CONF}" = "$HOME/.config/berth" ] || echo "configuration: ${BERTH_ROOT_CONFIG:-$CONF} (not the default)"
  [ "$RESOURCES" = "$CONF/resources" ] || echo "resources file: $RESOURCES (not the default)"
  python3 -I -c 'import json,sys; [print("ALERT:", a) for a in json.load(open(sys.argv[1]))["alerts"]]' "$STATE/watchdog.json" 2>/dev/null
  if disk_at_risk; then echo "free disk: $(disk_free) GB  << AT RISK: below $DISK_RISK GB"
  else echo "free disk: $(disk_free) GB (at risk below $DISK_RISK GB)"
  fi
}

start_watchdog() { # only one watchdog: if there is already one, the new one leaves at once
  [ "${BERTH_WATCHDOG:-1}" = 0 ] && return 0
  nohup python3 -I -B "$DIR/watchdog.py" </dev/null >/dev/null 2>&1 3>&- 4>&- 5>&- 7>&- 8>&- 9>&- &
}

# ---------------------------------------------------------------- entry point

prepare() { load; prepare_state; }
# the name becomes part of file names and of the "owner pid=N" line: no slash, space or =
owner_name() { printf '%s' "$1" | tr '/=[:space:]' '-'; }
OWNER=$(owner_name "${BERTH_OWNER:-$(basename "$PWD")-$PPID}")
if [ -n "$_berth_moved" ]; then
  read -r arrival OWNER _berth_prev x <<<"$_berth_moved"
  [ "$_berth_prev" != - ] || _berth_prev=""
  _berth_prev=${_berth_prev//,/ } _berth_skip="$_berth_skip$x "
fi
python() { local script=$1; shift; exec python3 -I -B "$DIR/$script" "$@"; }

project=""
if [ "${1:-}" = --project ]; then project=${2:?name the project (berth project list)}; shift 2; fi
cmd=${1:-}
[ $# -gt 0 ] && shift
case "$cmd" in
  project|projects|hook|version|--version|instructions|help|-h|--help|'') select_project "$project" 0 "$cmd" ;;
  *) select_project "$project" 1 "$cmd" ;;
esac
case "$cmd" in
  build|run)
    machine="" class="" disk=""
    while :; do
      case "${1:-}" in
        --on) machine=${2:?name the machine (berth remote list)}; shift 2 ;;
        --disk) disk=${2:?name the disk (berth disk list)}; shift 2 ;;
        --sim|--resource) class=${2:?name the class or id of the resource}; shift 2 ;;
        *) break ;;
      esac
    done
    prepare
    if [ -n "$machine" ]; then
      . "$DIR/remote.sh"; remote_job "$cmd" "$machine" ${class:+--sim "$class"} ${disk:+--disk "$disk"} "$@"
    else
      [ -n "$_berth_check" ] || start_watchdog
      run_job "$cmd" ${disk:+--disk "$disk"} ${class:+--sim "$class"} "$@"
    fi ;;
  reserve)
    prepare; start_watchdog
    class=${1:?name the resource class}
    : "${2:?give your name}" # checked here: inside $( ) it would not stop berth
    OWNER=$(owner_name "$2")
    check_resource "$class"
    number minutes "${3:-15}" 1 15
    hold_reservation run 0 "$NUM" "$class"; id=$(cat "$STATE/active.$OWNER.run")
    hint=$(device_command "$id" start_hint)
    [ -z "$hint" ] || warn "start it with: $hint"
    echo "$id" ;;
  renew) prepare; : "${1:?give the name}"; OWNER=$(owner_name "$1"); for f in "$STATE/active.$OWNER".*; do [ -e "$f" ] && touch -c "$f"; done ;;
  release) prepare; : "${1:?give the name}"; OWNER=$(owner_name "$1"); rm -f "$STATE/active.$OWNER.run" "$STATE/active.$OWNER.build" ;;
  status)
    prepare
    if [ "${1:-}" = --on ]; then . "$DIR/remote.sh"; remote_status "${2:?name the machine}"; else status; fi ;;
  remote) prepare; . "$DIR/remote.sh"; remote_command "$@" ;;
  setup) load; python prepare.py "$@" ;;
  config|resource|rule) TOLERATE=1; load; python manage.py "$cmd" "$@" ;;
  dashboard) prepare; python dashboard.py "$@" ;;
  cleanup) prepare; python cleanup.py "$@" ;;
  disk|disks) prepare; python disks.py "$@" ;;
  init) python claude_code.py init "$@" ;;
  project|projects) prepare; python projects.py "$@" ;;
  hook) python claude_code.py hook "$@" ;; # runs on every shell command: no configuration loading here
  instructions) exec cat "$DIR/../share/CLAUDE.snippet.md" ;;
  version|--version) echo "berth $VERSION" ;;
  _hold) prepare; _hold "$@" ;;
  ''|help|-h|--help) usage ;;
  *) usage >&2; exit 2 ;;
esac

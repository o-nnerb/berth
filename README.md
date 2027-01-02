# Berth

[![Tests](https://github.com/o-nnerb/berth/actions/workflows/main.yml/badge.svg?branch=main)](https://github.com/o-nnerb/berth/actions/workflows/main.yml)
[![Coverage](https://codecov.io/gh/o-nnerb/berth/graph/badge.svg)](https://codecov.io/gh/o-nnerb/berth)
[![Release](https://img.shields.io/github/v/release/o-nnerb/berth)](https://github.com/o-nnerb/berth/releases/latest)
![Platforms](https://img.shields.io/badge/platforms-macOS%20%7C%20Linux-blue)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

A local queue for work that has to take turns, for several sessions (people, agents, scripts) on the same machine, macOS or Linux: builds and tests, and also anything only so many may do at once, such as publishing a release or writing to a shared folder. A *berth* is a ship's place at the quay: each one waits its turn.

Too much parallelism freezes the machine and ends up slower than running one after another. Berth keeps a fixed number of slots, serves them in arrival order and gives each simulator, emulator, port or database one owner at a time.

- **Slots** for `build` (compiles) and `run` (tests and executes), sized from cores and memory, adjustable.
- **Resources**: iOS simulators, Android emulators or any set of items (ports, databases, environments).
- **Rules per tool**: Xcode, SwiftPM, Gradle, Maven, Cargo, Go, .NET, CMake, Jest, Vitest, Playwright and the ones you write. A command without a rule is queued too.
- **Claude Code hook** (`berth init`) that sends heavy commands to the queue.
- **Other machines** over SSH, including through a Thunderbolt or USB4 cable.
- **Watchdog** that fixes leftovers and warns about a stuck slot or a full disk. It never kills a process.
- **Dashboard** on localhost, read only.

## Requirements

- **macOS**: 26 (Tahoe) or later, Xcode 26 or later and Homebrew. Berth uses the `python3` and `perl` that come with them; there is nothing else to install.
- **Linux**: `bash`, `perl`, `python3` and `ps` (package `procps`). Homebrew is optional. `ssh` and `rsync` are only needed to send work to another machine, and `notify-send` for desktop alerts.

On Windows, only WSL2 is expected to work, as Linux; it has not been tested, and builds started outside WSL are not seen by the queue.

| On Linux | |
|---|---|
| iOS simulators | not available: they need a Mac |
| Android emulators | the SDK is looked for in `ANDROID_HOME`, then `~/Android/Sdk` ([device kinds](#device-kinds)) |
| Alerts | `notify-send` if there is one; always in `berth status` and the dashboard |

## Install

With Homebrew, on macOS or Linux:

```bash
brew tap o-nnerb/berth https://github.com/o-nnerb/berth
```

Recent Homebrew versions ask you to trust third-party taps:

```bash
brew trust o-nnerb/berth
```

```bash
brew install o-nnerb/berth/berth
```

```bash
berth setup --dry-run
```

Without Homebrew, on Linux, clone the repository and link the command into a folder of your `PATH`:

```bash
git clone https://github.com/o-nnerb/berth ~/.local/share/berth
```

```bash
mkdir -p ~/.local/bin && ln -s ~/.local/share/berth/bin/berth ~/.local/bin/berth
```

To update: `brew update` and `brew upgrade berth`, see [updating](#updating-with-jobs-in-the-queue). To publish a new version, change `version` in `Formula/berth.rb` and `VERSION` in `lib/berth-core.sh`.

### Updating with jobs in the queue

```bash
brew upgrade berth
```

Homebrew deletes the old version as it installs the new one, so berth does not run from where Homebrew put it: the first command after an install copies it to `~/.local/state/berth/code/<version>`. Jobs already running finish with that copy, and new requests use the new version, in the same queue. Requests still waiting move to the new version as soon as some command has run it (the Claude Code hook usually does), keeping their place in line. These stay where they are: one that already holds a device, one for another machine (`--on`), and one the new version would refuse. Only versions that have this hand over: what waits in 1.1.1 or earlier stays there, and so does everything with `BERTH_CODE=0`. `berth status` and the dashboard show the version of each one (`v1.2.0`). The watchdog removes copies nobody uses.

Two updates need care, once:

- from 1.1.1 or earlier, which has no copy: keep the old version while jobs are queued, with `HOMEBREW_NO_INSTALL_CLEANUP=1 brew upgrade berth`, and remove it later with `brew cleanup berth`;
- from 1.0.1 or earlier, which keeps the queue elsewhere: wait until nothing is running, release reservations and stop the dashboard (`berth dashboard --stop`) before updating.

## Setup

`berth setup` detects what already exists and writes `~/.config/berth/`. It never deletes a simulator, and leaves alone the devices that another project already uses.

| Command | What it does |
|---|---|
| `berth setup --dry-run` | shows what it would do |
| `berth setup` | uses the simulators and AVDs that exist |
| `berth setup --create` | creates simulators just for the queue (`berth-iphone-1`...) |
| `berth setup --create --old ios=18.6` | adds class `iphone18`, erased on every use |
| `berth setup --reset` | starts over, keeping `resources.previous` |

A shared simulator goes back to light mode and the default text size, and is shut down after use. A shared emulator goes back to light mode and the default text, screen size and density, has its logcat cleared and is shut down; installed apps stay. Inside the job, `ANDROID_SERIAL` is the leased emulator. To leave yours alone, use `--create`. Setup does not create AVDs: create them in Android Studio and run `berth setup`.

## Use

```bash
berth build -- xcodebuild build-for-testing -scheme App -destination 'generic/platform=iOS Simulator'
```

```bash
berth build -- ./gradlew assembleDebug
```

```bash
berth build -- npm run build
```

```bash
berth run --sim iphone -- xcodebuild test-without-building -scheme App -destination 'id={udid}'
```

```bash
berth run --resource port -- sh -c 'PORT={id} npm run e2e'
```

| Command | What it does |
|---|---|
| `berth build -- <command>` | compiles, in a build slot |
| `berth run [--sim <class>] -- <command>` | tests and executes; `{udid}` or `{id}` becomes the resource |
| `berth reserve <class> <name> [min]` | holds a resource for interactive use and prints its id (15 min) |
| `berth renew <name>` / `berth release <name>` | extends or drops the reservation |
| `berth status` | slots, resources, queues, alerts and disk |
| `berth dashboard` | web page on localhost |

Variables: `BERTH_OWNER` (who is asking), `BERTH_URGENT=1` (jumps ahead of those waiting, without stopping running jobs), `BERTH_TICKET` (redoes a cancelled request without losing its place). The command receives `BERTH_JOBS`, `BERTH_UDID` and `BERTH_ID`.

If berth itself is killed (`kill -9`), the job it started keeps the slot, the device and the folder until it ends; the watchdog reports it instead of freeing them.

What runs around a job (a device's erase, reset and shutdown, and your `before.` and `after.` commands) has `command_timeout_s` (300) to return; then it is stopped with what it started, and the queue goes on (a `before.` stopped this way counts as failed). A server it leaves running after returning is not touched.

A job does not read the terminal: run from one, its input is empty (a pipe or a file still reaches it), and opening `/dev/tty` to ask something fails. A program that changes how it treats the terminal can still be suspended, until the time limit. The dashboard's address carries a key, so that other users of the computer cannot read it: use the address `berth dashboard` prints.

A job may call berth again (a script that calls `berth build`, a Gradle that starts another one). The inner request uses what the job already holds: its slot, its device, its tool and folder locks. Anything it does not hold, it takes only if free; where waiting could deadlock, it is refused instead. That includes a second device of another class, and a `reserve` with no slot left. Between projects, a request that would wait for a project that is already waiting for yours is refused.

A `run` by the owner of a reservation uses it, and only for the resource it holds: asking for another class is refused until the reservation is released. While such a job runs, the reservation does not expire or go to someone else, even if released.

Cancelling berth (Ctrl+C, `TERM`) or reaching `timeout_min` sends `TERM` to the job and, after `kill_after_s` seconds (10), `KILL`. The slot and the device are released only once the job is gone.

A command without `{udid}`/`{id}` is only served on the first resource of the class, because there may be a fixed id inside it.

### A queue of your own

A [resource class](#resources) is a queue under a name you choose. Give it as many ids as may run at once:

```bash
berth resource add publish p1
```

```bash
berth run --resource publish -- ./publish.sh
```

Whoever asks next waits for the id, in arrival order, and `status` lists the class. The job also takes a `run` slot, as every `run` does, so raise `run_slots` if such work should not wait behind tests.

## Claude Code

Inside a project:

```bash
berth init
```

It adds two things, and can be run again:

- a `PreToolUse` hook for `Bash` in `.claude/settings.json`, keeping everything else that is there;
- a short block in `CLAUDE.md`, between `<!-- berth:begin -->` and `<!-- berth:end -->`, explaining the commands.

The hook denies heavy commands that skip the queue (`xcodebuild`, `swift build|test`, `gradle`, `mvn`, `cargo`, `go`, `dotnet`, `cmake --build`, `playwright test`, `simctl boot`) and tells Claude how to run them. It never approves or rewrites a command. Put `BERTH_SKIP=1` before a command to let it through. `npm`, `jest` and `vitest` are not guarded; write a rule with `guard=` if you want them to be.

The hook is a guide, not a security boundary: a command hidden inside a script or a `Makefile` goes through. Also note that allowing `Bash(berth build:*)` or `Bash(berth run:*)` in Claude Code's permissions allows **any** command after `--`.

`berth instructions` prints the `CLAUDE.md` text, if you prefer to paste it yourself.

## Dashboard

```bash
berth dashboard
```

Starts the dashboard in the background, if it is not already up, and opens `http://localhost:8770/`. It only listens on this machine and changes nothing.

| Option | What it does |
|---|---|
| `--no-open` | starts it and only prints the address |
| `--foreground` | runs in the terminal until Ctrl+C |
| `--stop` | stops it |

Change the port with `berth config set port 9000`.

## Other machines

Send a build or a test run to another machine (Mac or Linux). Berth copies the current folder there with `rsync` and that machine's own berth queues the command, so slots and simulators are counted where the work happens.

**On the other machine**: install berth, run `berth setup`, turn on SSH (on a Mac, *System Settings → General → Sharing → Remote Login*) and authorize your SSH key.

**By cable**: connect the two Macs with a Thunderbolt or USB4 cable and macOS creates a *Thunderbolt Bridge* network between them; use the other Mac's `name.local` or its address on that network. A charge-only or plain USB 2 cable does not create a network, and SSH needs one.

```bash
berth remote add mini me@mini-cable.local me@mini.local
```

Addresses are tried in order, so list the cable first. Then:

```bash
berth build --on mini -- xcodebuild build-for-testing -scheme App -destination 'generic/platform=iOS Simulator' -derivedDataPath '{dd}'
```

```bash
berth run --on mini --sim iphone -- xcodebuild test-without-building -scheme App -destination 'id={udid}' -derivedDataPath '{dd}'
```

| Command | What it does |
|---|---|
| `berth remote list` / `rm <name>` | the machines you added |
| `berth remote check <name>` | which address answers, and the status there |
| `berth status --on <name>` | slots and queues there |
| `berth remote fetch <name> <path> <destination>` | brings a result back; relative to the copy, `{dd}` allowed |
| `berth remote clean <name>` | removes the copy of the current folder over there |

Things to know:

- Run from the project folder. The home folder and anything above it are refused.
- The copy lives in `~/berth-remote/<name>-<id>/`: `src` mirrors your folder, `dd` is its DerivedData (`{dd}` in the command). `<id>` differs by computer, project and folder, so two of them never share a copy. If the connection drops, the job goes on over there, and the next one from the same folder waits for it before copying.
- **Not copied**: `.git`, `.build`, `DerivedData`, `xcuserdata`, `.env*`, `.netrc`, `*.pem`, `*.key`, `*.p12`, `*.pfx`, and whatever you list in `.berthignore`. Everything else goes, so list any other secret there, and only send a project to a machine that may hold it.
- Code signing, provisioning and dependencies are whatever that machine has.
- Ctrl+C here stops the job there. The other machine needs free disk space (`remote_min_disk_gb`, 10 by default).

## Disks

Builds can write what they generate on another disk, such as an external one. Without disks, nothing changes.

```bash
mkdir -p /Volumes/Data/berth && berth disk add data /Volumes/Data/berth --min-free 50 --max 300 --purge-after 72
```

```bash
mkdir -p ~/Library/Caches/berth && berth disk add internal ~/Library/Caches/berth
```

A job writes on the first disk, in the order they were added, that is there and has `--min-free` GB free (your disk risk limit, if not given). If none does, each tool writes where it always did, with a warning. The code is not copied.

Each folder you run from gets its own, `<disk>/berth-cache/<project>/<folder>-<number>`, so the next build finds the last one.

| Tool | What goes to the disk |
| --- | --- |
| `xcodebuild` with `-scheme` | `-derivedDataPath`, for builds and `test-without-building` |
| `swift build` and `swift test` | `--scratch-path` |
| `cargo` | `CARGO_TARGET_DIR`, unless you set it or `CARGO_BUILD_TARGET_DIR`; it wins over `.cargo/config.toml` |

An option you pass yourself wins. Anything that looks for results in `.build`, `target` or Xcode's DerivedData has to look on the disk instead: write `{disk}` (the job's folder) or `{dd}` (its `DerivedData`) in the command and berth fills in the path.

- `--disk <name>` picks one, and fails if it is not there or is full. `--disk none` leaves the tool alone. Commands that only ask something, and `xcodebuild` without `-scheme`, are never redirected.
- `test-without-building` follows the last build that succeeded in the same folder: to its disk, even if that filled up since, or to the tool's own folder. If that disk is not there, it fails.
- Tests reading a build on a disk hold its folder: they run together, and a new build of that folder waits for all of them (also the ones still queued).
- A `${dd}` of your script is left alone. With `--on`, the other machine uses its own disks, and `{dd}` is the folder of the remote copy.
- **External disks on macOS:** the system asks before a program reads another volume, and a test runner cannot show the question. If tests built there fail to load ("the executable couldn't be located"), give Xcode Full Disk Access in System Settings > Privacy & Security.
- Which commands are redirected is set in the [tool rules](#tool-rules): `disk`, `disk_env`, `disk_folder`, `disk_when`, `disk_unless` and `disk_present`.
- Gradle, Maven and the others keep their own folders.

**Purge** is off unless a disk has `--purge-after <hours>` (folders no job has used for that long) or `--max <GB>` (the least recently used go first). The watchdog then runs it once an hour. `berth disk purge` lists what would go and `berth disk purge --delete` deletes it. It only deletes folders berth made under `berth-cache`, and never one a job holds.

## Settings

`berth config` lists everything in effect.

```bash
berth config set build_slots 3
```

```bash
berth config set disk_risk_gb 30
```

| Key | Default |
|---|---|
| `build_slots`, `run_slots` | 1 for every 5 cores and 16 GB, from 1 to 4 |
| `jobs` | cores ÷ build slots, limited by memory |
| `timeout_min` | 60 (stops the job) |
| `command_timeout_s` | 300 (stops a device, `before.`/`after.` or event command) |
| `disk_risk_gb` | 20 |
| `disk_target_gb`, `disk_critical_gb` | twice and half the risk |
| `port`, `notify`, `wait_for_ide` | 8770, 1, 1 |
| `lock_options` | what the tool rules say (`-derivedDataPath`); yours replaces them: `-derivedDataPath --outDir` |
| `disabled_rules`, `disabled_events` | empty |
| `remote_min_disk_gb` | 10 |
| `cleanup`, `cleanup_root` | 0, empty |

**Disk.** Below `disk_risk_gb`, `status` says AT RISK, the dashboard turns red, the watchdog notifies and `build`/`run` warn when they start. Nothing is blocked.

## Resources

```bash
berth resource list
```

```bash
berth resource add iphone --create
```

```bash
berth resource add port 3000 3001 3002
```

```bash
berth resource off 3002
```

```bash
berth resource on 3002
```

```bash
berth resource rm port
```

A class can be listed under a heading of your choice, in `status` and on the dashboard:

```bash
berth resource add port --group "Local services"
```

`--group` also goes together with the ids when the class is new, and `--group ""` removes it. Classes without a group are listed by the kind of their ids: iOS simulators, Android emulators or other resources.

`off` keeps the item in the configuration without using it; `rm` takes it out of the queue. Neither deletes the simulator from the computer. Both work on one id or a whole class.

The file `~/.config/berth/resources` also takes your own commands before and after each use:

```
database=app_test_1 app_test_2
after.database=psql -d {id} -f ~/scripts/clean.sql
```

The command runs as you: treat the file like a script.

`before.` runs once the job has its slot and its device, and if it fails the job ends without running: `after.` runs, and the device is released. The same goes for a `reserve`.

If a use ends without its tidying (`kill -9` on berth, or the computer restarting), the next one to get the device does it first: `after.`, then the erase or reset.

## Tool rules

Each rule is a `.conf` file. The packaged ones are in `share/rules/`; yours go in `~/.config/berth/rules/`. One of yours with the same name replaces the packaged one.

```bash
berth rule list
```

```bash
berth rule off cargo
```

Example, `~/.config/berth/rules/turbo.conf`:

```
programs=turbo
actions=build
lane=build
jobs=--concurrency={jobs}
jobs_present=--concurrency
guard=build
```

| Field | Meaning |
|---|---|
| `programs` | executable names (required) |
| `actions` | only applies with one of these arguments |
| `lane` | `build` or `run`; refuses the command in the other |
| `reason` | text of the refusal |
| `forbidden=1` | always refused |
| `forbid_pattern`, `forbid_reason` | refuses a command whose text matches one of the patterns (separated by `\|`) |
| `jobs` | option appended, with `{jobs}` |
| `jobs_present` | if the command already has one of these, nothing is appended |
| `env` | `NAME=value`, with `{jobs}`, appended to what the variable already has; may repeat |
| `env_default` | like `env`, but only if the variable is not set: for numbers |
| `exclusive` | one at a time under that name |
| `detect_word`, `detect_files` | the rule also applies to a script of yours |
| `guard` | arguments the Claude Code hook refuses outside the queue (`*` for any) |
| `guard_except` | arguments that let it through anyway |

The rule is chosen by the name of the program you give the queue. In `npm run build` the program is `npm`: to limit what it calls inside, use `env` or `"$BERTH_JOBS"` in the script.

## Events

A command of yours for something that happened, in `~/.config/berth/events/`, one `.conf` file each:

```
on=finished alert
command=echo "$BERTH_EVENT $BERTH_EVENT_TEXT" >> ~/berth-events.log
```

| Event | When | Variables |
|---|---|---|
| `finished` | a job ended, well or not, and nothing is held any more | `BERTH_EVENT_LANE`, `_OWNER`, `_SECONDS`, `_RC`, `_TEXT` (the program) |
| `alert` | the watchdog found something new | `BERTH_EVENT_TEXT` |

Events only watch: nothing waits for them, and their output (in `events.log`, in the state folder) and exit status change nothing. One that does not return in `command_timeout_s` is stopped. `berth` commands inside them make no events. `$dir` is the folder of the `.conf`, for a script kept next to it. `berth config set disabled_events <name>` turns one off. A job killed with `kill -9` on `berth` reports no end, and with `--on` the events are those of the other machine.

The commands run as you. They are read only from your configuration folder, never from a project's repository; `status` says when that folder is not the usual one.

## Device kinds

What berth does with a simulator or emulator is not in its code: each kind is a `.conf` file in `share/devices/`. Yours go in `~/.config/berth/devices/`; one with the same name replaces the packaged one, and a new name adds a kind. So a new SDK, or one installed somewhere else, needs no new version of berth.

```
title=Headsets
match=hmd-*
prelude=sdk="$HOME/xr-sdk"
shutdown="$sdk/bin/hmd" -s "$id" off
```

```bash
berth resource add headset hmd-1
```

| Field | Meaning |
|---|---|
| `match` | ids of this kind (shell patterns) |
| `title` | heading on the dashboard |
| `prelude` | shell line run before each command, to find the SDK |
| `env` | one `NAME=value`, with `{id}`, set for the job that got the device |
| `reset` | after each use of a shared device |
| `shutdown` | after use, if nobody is waiting |
| `erase` | before and after each use, for classes listed in `disposable=` |
| `name_key` | `name_key=avd` makes `avd.<id>=Name` in the resources file available as `$name` |
| `start_hint` | prints how to start the device, shown on `reserve` |
| `detect` | what `berth setup` runs to find devices |
| `create`, `creates` | what `berth resource add <class> --create` runs, and the class patterns it can make |
| `order` | lower goes first; yours always go before the packaged ones |
| `shared_note` | printed by `setup` when it adds devices of this kind |
| `process`, `process_child` | regular expressions, with `{id}` and `{port}`, for the processes whose CPU shows the job is alive |

Commands receive `$id`, `$port` (what follows the last `-`), `$name` and `$dir` (the folder of the `.conf`, for a script kept next to it). They run as you: treat the file like a script. `berth config set disabled_devices <name>` turns a kind off.

To use an Android SDK in another folder, `ANDROID_HOME` is enough.

`detect` and `create` print one line per fact, with tabs between the fields: `resource <class> <id>`, `set <key> <value>`, `disposable <class>`, `say <text>` and `warn <text>`. `detect` receives `BERTH_WANTED` (run slots), `BERTH_TAKEN` (ids in use), `BERTH_CLASSES` (classes already configured, which are left alone), `BERTH_CREATE`, `BERTH_DRY_RUN` and `BERTH_OLD` (the versions of `--old <kind>=...`). `create` receives `BERTH_CLASS` and `BERTH_VERSION`. The scripts for iOS and Android are in `share/providers/`, to read or to copy.

## Projects

A project is a second berth on the same machine: its own slots, queue, resources, configuration, watchdog and dashboard. An orchestrator can keep a queue for its agents apart from the queue of what they build.

```bash
berth project add agents --jobs-use default
```

```bash
berth --project agents config set run_slots 4
```

```bash
berth --project agents config set timeout_min 480
```

```bash
berth --project agents run -- claude -p "fix the failing test"
```

`--jobs-use default` says that a plain `berth build` typed by the agent goes to the default queue, not to the agents' one. Without it, the commands inside a job stay in the job's project, where a build cannot be asked for while holding a run slot.

| Command | What it does |
|---|---|
| `berth project add <name> [--jobs-use <project>]` | creates it, with a dashboard port of its own |
| `berth project list` | projects, ports and the dashboards that are up |
| `berth project rm <name>` | deletes its configuration, if nothing is running |
| `berth --project <name> <command>` | any command in that project; `BERTH_PROJECT=<name>` does the same |

Configuration lives in `~/.config/berth/projects/<name>/`. Rules, device kinds and cleanup rules you wrote for the default apply to every project, and a file with the same name in the project replaces them. Resources are not shared: **do not list the same device in two projects**, because neither sees the other's reservation. Slots are not added up across projects either, and `timeout_min` (60 by default) applies to agents too. With `--on`, the other machine needs a project of the same name.

What berth knows about a tool is in its rule too (see [tool rules](#tool-rules)), so a new compiler or IDE is also only a file:

| Rule field | Meaning |
|---|---|
| `processes`, `compilers` | process names of the tool and of its compilers: dashboard, and what the watchdog will not free a slot from |
| `process_match` | the same, as a regular expression over the command line |
| `outside`, `outside_except` | process names to report when they run outside the queue, and arguments that do not count |
| `ide` | regular expression of the IDE whose compilations a build waits for (`wait_for_ide=0` turns the wait off) |
| `daemons`, `daemons_when` | processes that compile for a job from outside it, and when to count them |
| `append`, `append_arch` | words added to the command, and the only `uname -m` where they are |
| `append_when`, `append_unless` | argument patterns that ask for it or prevent it; `-sdk+iphonesimulator*` means two in a row |
| `lock_options` | options followed by a folder that one command at a time may use |
| `shows`, `label_option`, `testing` | actions and option shown on the dashboard and history; the action that means tests are running |

A rule of yours replaces the packaged one with the same name, fields included, so start from a copy.

## Cleanup

Off by default. `berth cleanup` only lists; `--delete` removes, until the disk has `disk_target_gb` free or it has deleted as much as was missing (so a disk where deleting frees nothing does not cost you every cache); `--rules` shows where it looks. The paths are in `.conf` files in `share/cleanup/`, and yours go in `~/.config/berth/cleanup/`, with the same replace-by-name rule. To stop using some:

```bash
berth config set disabled_cleanup "gradle-cache swiftpm-cache"
```

Add your own, for example `~/.config/berth/cleanup/node.conf`:

```
label=node_modules
find=node_modules
beside=package.json
under=~/Projects
```

| Field | Meaning |
|---|---|
| `path` | a folder, with `~`, `$VARIABLES` and `*`; may repeat |
| `find`, `beside`, `under` | folders with that name next to that file, under those folders (without `under`: `cleanup_root`) |
| `label` | name in the listing |
| `order` | lower goes first (100 if missing) |
| `critical=1` | only when the disk is almost full |
| `unless` | skip while a running command line matches this regular expression |
| `lock=folder` | skip a folder that a queued command is using |
| `ids` | command printing `id<tab>name`; then `{id}` in `path` is one device, skipped while the queue has it |

Whatever a rule says, the home folder and anything above it, the first level of the disk and berth's own folders are never deleted, and a folder written recently (`cleanup_idle_hours`) is left alone. **Anything else your rule names can be deleted**: run `berth cleanup` without `--delete` first.

The packaged rule for Swift package `.build` folders only looks where you say. To turn on automatic cleanup at the risk limit:

```bash
berth config set cleanup_root ~/Projects
```

```bash
berth config set cleanup 1
```

## Several users on one machine

Each user has their own queue, configuration and watchdog (state in `~/.local/state/berth`, readable only by them). Simulators are already per user. **Slots are not added up across users**: if two use it at the same time, lower `build_slots` and `run_slots` for each.

Up to 1.0.1 the state was in `/tmp/berth-<uid>`. The old and new versions do not see each other's queue, so update when nothing is running.

## Development

```bash
/usr/bin/python3 -B -m unittest discover -s tests
```

CI runs them on macOS and Ubuntu.

The tests use fake state, configuration, HOME, `xcrun`, `adb`, `emulator`, `ssh` and `rsync`: they touch no simulator, no queue in use and no other machine. They take about 4 minutes.

## Uninstall

```bash
berth dashboard --stop
```

```bash
brew uninstall berth
```

```bash
brew untap o-nnerb/berth
```

The configuration stays in `~/.config/berth`; delete it if you will not use it again. In projects where you ran `berth init`, remove the hook from `.claude/settings.json` and the block from `CLAUDE.md`.

## License

[MIT](LICENSE).

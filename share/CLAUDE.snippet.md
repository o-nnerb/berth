## Builds, tests and shared devices (berth)

This machine is shared by parallel sessions. Queue heavy work with `berth`; a fixed number of build and run slots are served in arrival order.

- **build** lane, anything that compiles: `berth build -- xcodebuild build-for-testing -scheme App -destination 'generic/platform=iOS Simulator'`
- **run** lane, tests and execution: `berth run --sim iphone -- xcodebuild test-without-building -scheme App -destination 'id={udid}'`
- Do not use `xcodebuild test`: split it into the two commands above.
- `{udid}` (or `{id}`) is replaced by the resource leased to the job. Never hard-code a device id, and do not create your own.
- Interactive use (simulator tools, `adb`): `UDID=$(berth reserve iphone <name>)`, use it, then `berth release <name>`.
- `berth status` shows who holds each slot, who is waiting and the free disk space. If it warns about disk, tell the user.
- A queued command may wait longer than the Bash timeout: use `run_in_background`.
- `berth --project <name> ...` uses the separate queue of that project (`berth project list`). Inside a job, plain `berth` already goes to the right one.
- Set `BERTH_OWNER=<name>` to identify the session. Set `BERTH_URGENT=1` only when the user asks.
- Running on another machine (`berth build --on <machine> -- ...`) copies the folder there: only when the user asks for it.
- Do not kill other sessions' processes or delete the queue state. An `ALERT` line in `status` is for the user.

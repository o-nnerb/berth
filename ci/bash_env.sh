# shellcheck shell=bash
# Line coverage of berth's bash. Named in BASH_ENV, so every non-interactive bash reads it; only berth's own
# files are traced. Each process opens its own file: nothing has to be inherited. Bash 4.1 or later.
case "$0" in
  */bin/berth|*/lib/berth-core.sh)
    if [ -n "${COVERAGE_BASH_DIR:-}" ]; then
      exec {_coverage_fd}>>"$COVERAGE_BASH_DIR/trace.$$"
      BASH_XTRACEFD=$_coverage_fd
      PS4='+@${BASH_SOURCE-}@${LINENO}@ '
      set -x
    fi ;;
esac

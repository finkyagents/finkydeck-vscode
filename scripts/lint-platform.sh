#!/bin/sh
# Calls that tie the deck to one operating system live only in deck/system.py, so a port to another
# platform has one module to change. Exits 1 and prints each use found anywhere else in deck/.
set -eu
cd "$(git rev-parse --show-toplevel)"

words='fcntl|killpg|setsid|launchctl|sandbox-exec|fchdir|O_NOFOLLOW'
status=0
git grep --untracked -nIE "(^|[^[:alnum:]_])($words)([^[:alnum:]_]|\$)" -- deck ':!deck/system.py' || status=$?
case $status in
  0) echo "lint-platform: platform calls belong in deck/system.py" >&2; exit 1 ;;
  1) exit 0 ;;
  *) echo "lint-platform: git grep failed" >&2; exit 1 ;;
esac

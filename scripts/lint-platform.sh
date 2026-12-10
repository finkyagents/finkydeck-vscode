#!/bin/sh
# Calls that tie the deck to one operating system live only in deck/system.py, so a port to another
# platform has one module to change. Exits 1 and prints each use found anywhere else in deck/.
set -eu
cd "$(git rev-parse --show-toplevel)"

words='fcntl|msvcrt|killpg|setsid|launchctl|sandbox-exec|fchdir|O_NOFOLLOW|O_DIRECTORY|getuid|fchmod'
status=0
hits=$(git grep --untracked -nIE "(^|[^[:alnum:]_])($words)([^[:alnum:]_]|\$)" -- deck ':!deck/system.py') || status=$?
case $status in
  0) ;;
  1) exit 0 ;;
  *) echo "lint-platform: git grep failed" >&2; exit 1 ;;
esac

# A call through deck.system, such as system.killpg(...), follows the rule even when the wrapper keeps
# the OS name: drop those calls and the path:line prefix, and report a line only if a use remains.
printf '%s\n' "$hits" | awk -v words="$words" '
  {
    rest = $0
    sub(/^[^:]*:[0-9]+:/, ":", rest)
    gsub("[^A-Za-z0-9_]system[.](" words ")", " ", rest)
  }
  rest ~ ("(^|[^A-Za-z0-9_])(" words ")([^A-Za-z0-9_]|$)") { print; found = 1 }
  END { exit found }
' && exit 0
echo "lint-platform: platform calls belong in deck/system.py" >&2
exit 1

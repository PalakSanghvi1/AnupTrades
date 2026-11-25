#!/bin/sh
# Run guard.py with whichever Python works here (Windows or a Linux cloud session).
# The -c test skips the Windows "python3" stub that only opens the Microsoft Store.
here=$(dirname "$0")
for py in python3 python; do
  if command -v "$py" >/dev/null 2>&1 && "$py" -c "" >/dev/null 2>&1; then
    exec "$py" -B "$here/guard.py"
  fi
done
echo "Blocked: the guard hook needs Python and couldn't find it" >&2
exit 2

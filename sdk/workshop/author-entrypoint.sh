#!/bin/sh
set -eu

uid=$1
gid=$2
shift 2

group=$(awk -F: -v id="$gid" '$3 == id { print $1; exit }' /etc/group)
if [ -z "$group" ]; then
    group=crabit-author-group
    addgroup -g "$gid" "$group"
fi
if ! awk -F: -v id="$uid" '$3 == id { found = 1 } END { exit !found }' /etc/passwd; then
    adduser -D -H -u "$uid" -G "$group" -h "$HOME" crabit-author
fi
install -d -m 0700 -o "$uid" -g "$gid" "$HOME"
install -m 0600 -o "$uid" -g "$gid" "$OPENCODE_CONFIG" "$HOME/workshop.json"
export OPENCODE_CONFIG="$HOME/workshop.json"
exec python3 -c '
import os
import sys

os.setgroups([])
os.setgid(int(sys.argv[2]))
os.setuid(int(sys.argv[1]))
os.execvp("opencode", ["opencode", *sys.argv[3:]])
' "$uid" "$gid" "$@"

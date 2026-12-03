#!/bin/sh
# Bounded stdio relay for the Crabit App Workshop MCP server.
#
# Runs under busybox sh inside the fixed OpenCode container.  The container has
# no Python, Node or bun, and its nc cannot use a Unix socket, so this script
# only copies one newline-delimited JSON-RPC line at a time through a private
# host-mounted mailbox.  It never evaluates, parses or executes the line.
#
# Environment (set by the WSL host):
#   CRABIT_WORKSHOP_MCP_MAILBOX  absolute mailbox directory
#   CRABIT_WORKSHOP_MCP_TOKEN    32 lowercase hex characters
#   CRABIT_WORKSHOP_MCP_TIMEOUT  bounded wait in seconds (default 420)
#
# Mailbox layout:
#   in/req.<token>.<session>.<seq>   written here, read by the host
#   out/res.<token>.<session>.<seq>  written atomically by the host, read here
#
# <session> is this shell's pid-epochseconds.  It keeps a restarted shell from
# reading a stale reply left at sequence 1.
#
# The output directory must be mounted read-only in the container (or owned by
# a different UID); that is what prevents a container-created symlink or reply
# from being trusted.  The shell also refuses a symlinked reply.

set -u
LC_ALL=C
export LC_ALL
umask 077

dir=${CRABIT_WORKSHOP_MCP_MAILBOX-}
token=${CRABIT_WORKSHOP_MCP_TOKEN-}
max_wait=${CRABIT_WORKSHOP_MCP_TIMEOUT-420}

fail() {
    printf '%s\n' "workshop MCP relay: $1" >&2
    exit 1
}

case "$dir" in
    /*) ;;
    *) fail "mailbox must be an absolute path" ;;
esac
case "$token" in
    ""|*[!0-9a-f]*) fail "invalid mailbox token" ;;
esac
[ "${#token}" -eq 32 ] || fail "invalid mailbox token length"
[ -d "$dir" ] || fail "mailbox directory is missing"
[ -d "$dir/in" ] || fail "mailbox inbox is missing"
[ -d "$dir/out" ] || fail "mailbox outbox is missing"
[ -w "$dir/in" ] || fail "mailbox inbox is not writable"
[ -x "$dir/out" ] || fail "mailbox outbox is not searchable"

case "$max_wait" in
    ""|*[!0-9]*) max_wait=420 ;;
esac
if [ "$max_wait" -lt 1 ] || [ "$max_wait" -gt 3600 ]; then
    max_wait=420
fi

# Prefer 100 ms polling.  Busybox builds without fractional sleep fall back to
# one-second ticks while keeping the same wall-clock deadline.
if sleep 0.1 2>/dev/null; then
    fractional=1
    ticks=$((max_wait * 10))
else
    fractional=0
    ticks=$max_wait
fi
[ "$ticks" -gt 0 ] || ticks=1

relay_error() {
    printf '%s\n' '{"jsonrpc":"2.0","id":null,"error":{"code":-32000,"message":"workshop MCP relay unavailable"}}'
}

# A restarted shell gets a new session suffix, so an old res.* at sequence 1
# cannot be mistaken for this request's reply.  pid plus epoch seconds is
# bounded, dependency-free and available in busybox.
started=$(date +%s 2>/dev/null) || started=0
case "$started" in
    ""|*[!0-9]*) started=0 ;;
esac
session="$$-$started"

seq=0
while IFS= read -r line; do
    # Keep the shell from writing an unbounded request into the mailbox.  The
    # host independently enforces the same byte limit; LC_ALL=C makes ${#line}
    # a byte count here.
    if [ "${#line}" -gt 65536 ]; then
        relay_error
        continue
    fi
    seq=$((seq + 1))
    if [ "$seq" -gt 999999999 ]; then
        fail "mailbox sequence exhausted"
    fi

    request="$dir/in/req.$token.$session.$seq"
    temporary="$dir/in/.req.$token.$session.$seq.$$"
    reply="$dir/out/res.$token.$session.$seq"

    # A stale link or file at this sequence must not redirect the write.
    rm -f "$temporary" "$request"
    # The host may run as a different UID, so the request file must be
    # readable by it.  The inbox directory itself is not listable.
    if ! (umask 022; printf '%s' "$line" > "$temporary"); then
        relay_error
        continue
    fi
    if ! mv -f "$temporary" "$request"; then
        rm -f "$temporary"
        relay_error
        continue
    fi

    waited=0
    while :; do
        if [ -L "$reply" ]; then
            relay_error
            break
        fi
        if [ -f "$reply" ]; then
            cat "$reply" 2>/dev/null
            break
        fi
        if [ "$waited" -ge "$ticks" ]; then
            # The host may still be stalled.  Remove an unread request so it
            # cannot be dispatched later, after this MCP call has failed.
            rm -f "$request"
            relay_error
            break
        fi
        waited=$((waited + 1))
        if [ "$fractional" -eq 1 ]; then
            sleep 0.1 2>/dev/null || sleep 1
        else
            sleep 1
        fi
    done
done

exit 0

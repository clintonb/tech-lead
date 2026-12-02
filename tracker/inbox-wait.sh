#!/usr/bin/env bash
# Usage: inbox-wait.sh <lead-dir>   (the lead's waiter: every watcher line goes to inbox/lead.log)
# Run with Bash run_in_background. Exits as soon as <lead-dir>/inbox/lead.log grows, printing the new lines,
# so its completion notice wakes the session. Unlike a Monitor it has no 30-minute expiry. Start it again after acting.
set -u
if [ -n "${2:-}" ] && [ "$2" != lead ]; then echo "inbox-wait: workers run no waiter. The lead forwards each blocker on your PRs with SendMessage, and that wakes you."; exit 0; fi
d=${1:?lead dir}; who=lead; inbox="$d/inbox"; log="$inbox/$who.log"; off="$inbox/.$who.offset"
mkdir -p "$inbox"; touch "$log"
# A new waiter replaces an older one, so one lead never runs two.
old=$(cat "$inbox/.$who.waiter" 2>/dev/null)
if [ -n "$old" ] && [ "$old" != "$$" ] && ps -p "$old" -o command= 2>/dev/null | grep -q inbox-wait.sh; then kill "$old" 2>/dev/null; fi
echo $$ > "$inbox/.$who.waiter"
[ -s "$off" ] || wc -c < "$log" | tr -d ' ' > "$off"
while true; do
  size=$(wc -c < "$log" | tr -d ' '); seen=$(cat "$off")
  [ "$size" -lt "$seen" ] && seen=0
  if [ "$size" -gt "$seen" ]; then
    tail -c +"$((seen + 1))" "$log"; echo "$size" > "$off"; exit 0
  fi
  sleep 5
done

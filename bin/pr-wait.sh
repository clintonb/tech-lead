#!/usr/bin/env bash
# Waits for a GitHub event on one PR from the local event monitor, with no API calls. See tracker/pr-wait.mjs for flags.
# Example: pr-wait.sh owner/repo 123 --kind review --author my-review-bot --head <sha>
set -euo pipefail
exec node "$(cd "$(dirname "$0")/.." && pwd)/tracker/pr-wait.mjs" "$@"

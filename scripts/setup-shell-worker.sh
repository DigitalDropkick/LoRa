#!/usr/bin/env bash
# Operator-only installation helper. Does not enroll a sender or enable execution.
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
if [[ "${1:-}" != "--install" ]]; then
    printf '%s\n' 'Install the Ubuntu distribution package locally:' \
        '  ./scripts/setup-shell-worker.sh --install' \
        'This uses sudo apt-get install bubblewrap, then probes the user sandbox.' \
        'It does not change the radio, permanent services, keys, or bridge enablement.'
    exit 0
fi
if [[ "$EUID" == 0 ]]; then
    printf '%s\n' 'Run as the normal radio service user, not root.' >&2
    exit 1
fi
sudo apt-get install --yes bubblewrap
PYTHONPATH="$PWD/src" /usr/bin/python3 -m meshdeck.shell_runner

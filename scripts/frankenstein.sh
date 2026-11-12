#!/usr/bin/env bash
set -euo pipefail
exec ssh -t "${MESHDECK_SSH_HOST:-frank}" 'meshdeck --profile "${MESHDECK_PROFILE:-Frankenstein}"'

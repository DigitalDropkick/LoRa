#!/usr/bin/env bash
set -euo pipefail
exec ssh -t frank '/home/ddropkick/.local/bin/meshdeck --profile Frankenstein'

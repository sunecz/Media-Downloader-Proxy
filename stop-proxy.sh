#!/bin/bash
set -euo pipefail

: "${COUNTRY:?COUNTRY env var must be set, e.g. COUNTRY=<name> ./stop-proxy.sh}"

docker compose -f docker/wireguard/compose.yaml -p "proxy-$COUNTRY" "$@" down

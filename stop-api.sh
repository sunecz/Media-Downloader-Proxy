#!/bin/bash
set -euo pipefail

docker compose -f docker/api/compose.yaml -p proxy-api "$@" down

#!/bin/bash
set -euo pipefail

: "${1:?usage: ./init-db.sh <api|proxy> <db-path>}"
: "${2:?usage: ./init-db.sh <api|proxy> <db-path>}"
target="$1"
db_path="$2"

case "$target" in
    api|proxy) ;;
    *) echo "target must be 'api' or 'proxy', got '$target'" >&2; exit 1 ;;
esac

mkdir -p "$(dirname "$db_path")"

if [ ! -f "$db_path" ]; then
    sqlite3 "$db_path" < "$(dirname "$0")/$target.sql"
    if [ "$target" = "api" ]; then
        # proxy.sql's DB is bind-mounted read-only instead, which WAL mode
        # would break (see README, SQLite WAL mode).
        sqlite3 "$db_path" "PRAGMA journal_mode=WAL;"
        echo "Initialized $db_path (WAL mode)"
    else
        echo "Initialized $db_path"
    fi
fi

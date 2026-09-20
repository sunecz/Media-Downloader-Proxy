#!/usr/bin/env python3
"""
Squid external_acl_type helper for destination-domain allowlisting.
Matching rules are documented in README.

Protocol:
  - Squid writes "<domain> <data>\n" per request - %DST plus an always
    implicit %DATA field (here always "-"); take just the first field.
  - Helper writes back "OK\n" or "ERR\n" (flushed immediately).
"""
import os
import sys
import sqlite3
from urllib.parse import quote


def load_db_path() -> str:
    db_path = os.environ.get("DOMAINS_DB_PATH")
    if not db_path:
        sys.exit("DOMAINS_DB_PATH env var must be set")
    return db_path


def is_allowed(cur: sqlite3.Cursor, domain: str) -> bool:
    domain = domain.lower().rstrip(".")

    labels = domain.split(".")
    wildcard = "*." + ".".join(labels[1:]) if len(labels) > 1 else ""

    cur.execute(
        """
        SELECT EXISTS(
            SELECT 1 FROM allowed_domains WHERE domain IN (?, ?) LIMIT 1
        )
        """,
        (domain, wildcard),
    )
    row = cur.fetchone()
    return bool(row[0])


def main():
    # Read-only (bind-mounted :ro) but not immutable: the allowlist can be
    # updated while this helper keeps running (see README, SQLite WAL
    # mode) - busy_timeout absorbs the rare case of a query landing mid-write.
    db_uri = f"file:{quote(load_db_path())}?mode=ro"
    conn = sqlite3.connect(db_uri, uri=True)
    conn.execute("PRAGMA busy_timeout=2000")
    cur = conn.cursor()

    for line in sys.stdin:
        domain = line.strip().split(" ", 1)[0]
        if not domain:
            print("ERR", flush=True)
            continue

        try:
            allowed = is_allowed(cur, domain)
        except Exception as e:
            # Deny, don't crash this worker (see README).
            print(f"unexpected error: {e}", file=sys.stderr, flush=True)
            allowed = False

        print("OK" if allowed else "ERR", flush=True)


if __name__ == "__main__":
    main()

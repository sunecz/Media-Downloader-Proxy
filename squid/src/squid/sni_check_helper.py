#!/usr/bin/env python3
"""
Squid external_acl_type helper for TLS SNI enforcement on CONNECT tunnels.
Rules are documented in README (SNI enforcement).

Checks only that the SNI equals the CONNECT host: the host itself was
already allowlisted (domain_check_helper) before the CONNECT reached the
SNI port, so no allowlist lookup here.

Protocol:
  - Squid writes "<sni> <connect-host> <data>\n" per tunnel - %ssl::>sni
    (always "-" when the ClientHello carried none), %DST, plus an always
    implicit %DATA field (here always "-").
  - Helper writes back "OK\n" or "ERR\n" (flushed immediately).
"""
import sys


def normalize(host: str) -> str:
    return host.lower().rstrip(".")


def sni_ok(sni: str, connect_host: str) -> bool:
    if sni == "-" or connect_host == "-":
        return False
    return normalize(sni) == normalize(connect_host)


def main():
    for line in sys.stdin:
        fields = line.split()
        if len(fields) < 2:
            print("ERR", flush=True)
            continue

        print("OK" if sni_ok(fields[0], fields[1]) else "ERR", flush=True)


if __name__ == "__main__":
    main()

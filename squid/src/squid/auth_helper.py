#!/usr/bin/env python3
"""
Squid basic_auth helper: verifies the JWT's signature, expiry, country,
and IP-lock in one pass (see README).

Protocol: Squid sends "token password client-ip\n" (client-ip via
`key_extras "%>a"`); replies "OK/ERR tag=<hash>\n" (logged via
%{tag}note in squid.conf).
"""
import base64
import hmac
import os
import sys

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from lib import jwt_eddsa


def load_country() -> str:
    country = os.environ.get("COUNTRY_CODE")
    if not country:
        sys.exit("COUNTRY_CODE env var must be set")
    return country


def load_public_keys() -> dict[str, Ed25519PublicKey]:
    keys_csv = os.environ.get("JWT_PUBLIC_KEYS")
    if not keys_csv:
        sys.exit("JWT_PUBLIC_KEYS env var must be set")
    return jwt_eddsa.load_public_keys(keys_csv)


def load_ip_hash_key() -> bytes:
    key = os.environ.get("IP_HASH_KEY")
    if not key:
        sys.exit("IP_HASH_KEY env var must be set")
    return base64.b64decode(key)


def unescape(s: str) -> str:
    """Reverses Squid's rfc1738 %-escaping (%% -> %, %XX -> byte XX; %00
    is refused, matching Squid's own unescape)."""
    out: list[str] = []
    i = 0
    n = len(s)
    while i < n:
        pct = s.find("%", i)
        if pct == -1:
            out.append(s[i:])
            break
        out.append(s[i:pct])

        if pct + 1 < n and s[pct + 1] == "%":
            out.append("%")
            i = pct + 2
            continue

        if pct + 2 < n:
            try:
                x = int(s[pct + 1:pct + 3], 16)
                if x > 0:
                    out.append(chr(x))
                    i = pct + 3
                    continue
            except ValueError:
                pass

        out.append("%")
        i = pct + 1
    return "".join(out)


def main() -> None:
    country = load_country()
    public_keys = load_public_keys()
    ip_hash_key = load_ip_hash_key()

    for line in sys.stdin:
        line = line.rstrip("\n")
        if not line:
            print("ERR", flush=True)
            continue

        tag = "-/-"
        ok = False
        ip_mismatch = False
        try:
            # Fields: token, password (ignored), client IP (key_extras).
            parts = line.split(" ", 2)
            if len(parts) < 3:
                raise ValueError("missing client IP (key_extras) field")
            token = unescape(parts[0])
            client_ip = parts[2]

            ip_hash = jwt_eddsa.hash_ip(client_ip, ip_hash_key)

            claims = jwt_eddsa.decode(token, public_keys)
            tag = f"{ip_hash[:16]}/{claims.sub[:16]}"
            if claims.country == country:
                ok = hmac.compare_digest(claims.sub, ip_hash)
                # Otherwise-valid token from another address: lets squid.conf
                # tag the 407 for a dual-stack client (see README).
                ip_mismatch = not ok
        except jwt_eddsa.JWTError:
            pass
        except Exception as e:
            # Deny, don't crash this worker (see README).
            print(f"unexpected error: {e}", file=sys.stderr, flush=True)

        reply = f"{'OK' if ok else 'ERR'} tag={tag}"
        if ip_mismatch:
            reply += " proxy_status=ip_mismatch"
        print(reply, flush=True)


if __name__ == "__main__":
    main()

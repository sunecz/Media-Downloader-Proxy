# Media Downloader Proxy

A self-hosted, token-gated HTTP proxy that exits traffic through a chosen country, each behind its
own WireGuard tunnel.

## How it works

1. A client requests `GET /tokens/{country}` from the token-issuance API (`api/`). The API issues -
   or, if the client already holds a still-valid one, returns unchanged (see Issuance policy) - a
   short-lived, self-verifying JWT (EdDSA/Ed25519) whose `sub` claim is a hash of the client's IP
   (`jwt_eddsa.hash_ip`, keyed by `IP_HASH_KEY`), bound to the requested country.
2. The client uses the JWT as the **username** of the proxy's HTTP Basic auth (password is ignored).
3. Squid (`docker/squid/squid.conf`), per country, verifies the request via three helpers in `squid/`:
   - `auth_helper.py` - checks the JWT's signature (against this node's public keys), expiry,
     country, and (hashing the real client IP as seen via the PROXY protocol) the `sub` claim - one
     decode, all checks.
   - `domain_check_helper.py` - checks the destination against an allowlist in a read-only SQLite DB
     (`allowed_domains`, `setup/proxy.sql`).
   - `sni_check_helper.py` - for HTTPS tunnels, checks the TLS SNI against the CONNECT host (see
     SNI enforcement).
4. Allowed requests go out through that country's WireGuard tunnel
   (`network_mode: service:wireguard`), but only once the tunnel is confirmed up, and only ever
   resolving DNS through it (see Kill switch & DNS).

The JWT logic (`lib/src/lib/jwt_eddsa.py`) is a single hand-rolled EdDSA(Ed25519)-only
implementation shared by `api/` and `squid/` - see Hand-rolled JWT for why it's asymmetric.

`GET /tokens/{country}` has no authentication - see Public API by design.

## Layout

- `api/` - the token-issuance API (Litestar). Deployed separately from the country stacks; only
  needs network access to whoever calls it. Create its DB with `setup/init-db.sh api` (see Setup) -
  bring `setup/` along when deploying `api/` on its own (see Building the API image, Running the
  API).
- `api/.env.example` - reference for the vars `api/` needs (see Environment variables).
- `lib/` - the shared JWT code (`jwt_eddsa.py`), used by both `api/` and `squid/`.
- `squid/` - the Squid external-helper scripts (see Squid wiring).
- `docker/api/Dockerfile` - builds the API image (see Building the API image).
- `docker/api/compose.yaml` - the API's own compose stack (see Running the API).
- `docker/squid/squid.conf` - Squid config shared verbatim by every country; the distinction lives
  entirely in `COUNTRY_CODE`.
- `docker/squid/Dockerfile` / `entrypoint.sh` - build the Squid image and tie its startup to the
  WireGuard tunnel's lifecycle (see Squid wiring, Kill switch & DNS).
- `docker/wireguard/compose.yaml` - the WireGuard + Squid stack, shared by every country, started
  once per country with that country's own env vars.
- `docker/wireguard/.env.example` - reference for the vars a country's proxy stack needs (see
  Environment variables).
- `docker/wireguard/wg0.conf.example` - reference for each country's WireGuard client config, with
  the kill switch baked in.
- `country/*/` - per-country `default.html`.
- `setup/` - `init-db.sh <api|proxy> <db-path>` creates one of the two SQLite DBs from its schema
  file (`proxy.sql`/`allowed_domains` or `api.sql`/`issuance`). `gen-keys.sh` generates a signing
  keypair and `IP_HASH_KEY` (see Key rotation).

## Setup

```bash
./setup/init-db.sh proxy runtime/domains.db
```

Creates a SQLite DB from `setup/proxy.sql` if one doesn't already exist. `runtime/domains.db` starts
empty - add domains before starting a stack.

Squid reads this file (bind-mounted `:ro`) as its unprivileged `proxy` user (see Squid wiring) -
make it world-readable before first start (e.g. `chmod 644 runtime/domains.db`), or Squid can't
open it and the container fails to start.

Run it again wherever `api/` is deployed, with the `api` target and its own path (matching that
deployment's `DB_PATH`), e.g. `./setup/init-db.sh api runtime/api.db` for the default paths in
`api/.env.example` - a separate service, not part of either compose stack.

```bash
./setup/gen-keys.sh
```

Prints a fresh `JWT_PRIVATE_KEY`/`JWT_PUBLIC_KEYS`/`IP_HASH_KEY` set (never writes a file). Env vars
(see table below) aren't kept in this repo - pass `start-proxy.sh`/`start-api.sh` a `--env-file
<path>` (both forward all arguments to `docker compose`), or export the vars directly and skip a
file. `JWT_PUBLIC_KEYS` and `IP_HASH_KEY` must match across `api/` and every node; `JWT_PRIVATE_KEY`
stays on `api/` only (see Key rotation for how to roll any of these).

Each country also needs a WireGuard client config, filled in from
`docker/wireguard/wg0.conf.example` and pointed to via `HOST_WG0_CONF` (see WireGuard config).

### Environment variables

| Var                     | Used by                                       | Notes                                                                                    |
| ----------------------- | --------------------------------------------- | ---------------------------------------------------------------------------------------- |
| `JWT_PRIVATE_KEY`       | `api/` only                                   | base64 of the raw Ed25519 seed; never deploy to a node                                   |
| `JWT_PUBLIC_KEYS`       | both Squid helpers                            | comma-separated base64 raw Ed25519 public keys - a node can hold several during rotation |
| `IP_HASH_KEY`           | `api/`, both Squid helpers                    | must match everywhere; separate secret from the signing key (see IP binding)             |
| `VALID_COUNTRIES`       | `api/`                                        | comma-separated country codes (whitespace stripped)                                      |
| `DB_PATH`               | `api/`                                        | issuance DB path - matches `setup/init-db.sh api`'s path                                 |
| `TOKEN_TTL_SECONDS`     | `api/`                                        | optional, default 600s - also the issuance window (see Issuance policy)                  |
| `TRUST_X_FORWARDED_FOR` | `api/`                                        | see deployment note below                                                                |
| `HOST_DB_DIR`           | compose (`docker/api/compose.yaml`)           | host dir bind-mounted read-write to `/opt/proxy/api/runtime` (see Running the API)       |
| `API_PORT`              | compose (`docker/api/compose.yaml`)           | host bind spec for the API port, e.g. `8000` or `127.0.0.1:8000`                         |
| `COUNTRY`               | compose, via `start-proxy.sh`/`stop-proxy.sh` | selects which `country/<name>/` to use                                                   |
| `COUNTRY_CODE`          | Squid (`auth_helper.py`)                      | one of `VALID_COUNTRIES` - the country this node serves                                  |
| `DOMAINS_DB_PATH`       | Squid (`domain_check_helper.py`)              | domains DB path inside the container                                                     |
| `HOST_DOMAINS_DB_PATH`  | compose                                       | host path bind-mounted read-only to `DOMAINS_DB_PATH`                                    |
| `HOST_WG0_CONF`         | compose                                       | host path to that country's WireGuard client config (see WireGuard config)               |
| `DNS_UPSTREAM`          | Squid (`entrypoint.sh`, unbound)              | optional, space-separated resolvers; defaults to Quad9 DoT (see Kill switch & DNS)       |
| `TUNNEL_CHECK_URL`      | compose (wireguard healthcheck)               | optional, default `https://1.1.1.1/cdn-cgi/trace`                                        |
| `PROXY_PORT`            | each country's stack                          | per-stack port                                                                           |
| `CONTAINER_NAME`        | each stack (proxy or API)                     | per-stack container naming                                                               |

### Deploying the API behind a reverse proxy

The IP hashed into a token's `sub` must match what Squid later sees via the PROXY protocol. If
`api/` sits behind a reverse proxy that appends the real client IP to `X-Forwarded-For`, set
`TRUST_X_FORWARDED_FOR=1` - the **last** entry is used, since anything to its left is
client-controlled. If `api/` is reachable directly, leave it unset.

## Running a country stack

```bash
COUNTRY=<name> ./start-proxy.sh --env-file /path/to/that/countrys/env
COUNTRY=<name> ./stop-proxy.sh
```

`start-proxy.sh`/`stop-proxy.sh` forward all arguments straight to `docker compose`, run against
the shared compose file with its own project name (`-p proxy-$COUNTRY`), so countries can run
concurrently without colliding. `squid` isn't created until `wireguard` reports healthy (see Kill
switch & DNS).

## WireGuard config

Each country needs its own WireGuard client config - see `docker/wireguard/wg0.conf.example` for
what it needs and why.

The compose file bind-mounts only that one file, read-only, to `/config/wg_confs/wg0.conf`, matching
how linuxserver/wireguard's client mode works without `PEERS` set - anything else it would generate
stays in the container's throwaway layer instead of landing on the host.

## Building the API image

```bash
docker build -f docker/api/Dockerfile -t media-downloader-proxy-api .
```

Build context must be the repo root - needs the root workspace manifest plus `api/` and `lib/` (see
`docker/api/Dockerfile` for the build itself). Non-root user, `:8000` via `granian`, needs the usual
env vars plus a DB from `setup/init-db.sh api`.

`granian` reads `GRANIAN_*` env vars - notably `GRANIAN_WORKERS` (default 1).

## Running the API

```bash
./setup/init-db.sh api runtime/api.db
./start-api.sh --env-file /path/to/api/env
./stop-api.sh
```

`start-api.sh`/`stop-api.sh` forward all arguments straight to `docker compose`, run against
`docker/api/compose.yaml` with project name `proxy-api`. The compose file mounts the whole
`HOST_DB_DIR` directory read-write to `/opt/proxy/api/runtime` - not just `DB_PATH`'s file, since
WAL mode's `-wal`/`-shm` siblings need to land on the host too (see SQLite WAL mode).

The container runs as a fixed non-root `api` user (uid 1000) - `HOST_DB_DIR` must be writable by
that uid before first start (e.g. `chown -R 1000 runtime/`), or the DB opens but never gets written.

## Squid wiring

`docker/squid/Dockerfile` builds the helpers into the shared workspace venv, `/opt/proxy/.venv` (see
that file for the build itself, same two-stage recipe as `docker/api/Dockerfile` above).
`UV_PYTHON_INSTALL_DIR=/opt/proxy/.uv-python` because Squid runs the helpers as its unprivileged
`proxy` user, which can't reach uv's default `/root/.local`.

```
auth_param basic program /bin/sh -c "exec /opt/proxy/.venv/bin/python3 -u -m squid.auth_helper"
external_acl_type domain_check ... /bin/sh -c "exec ... python3 -u -m squid.domain_check_helper"
```

See `squid.conf` for the full lines and per-rule rationale (including why they're routed through
`/bin/sh -c`).

The image also installs `unbound` and wraps the base image's `ENTRYPOINT` with `entrypoint.sh`,
which ties Squid's startup to the WireGuard tunnel (see Kill switch & DNS).

## Design notes

### Hand-rolled JWT

`jwt_eddsa.py` implements only Ed25519 (EdDSA), by hand, sidestepping the "alg confusion" class of
JWT library bugs (`alg: none`, algorithm downgrade). One code path, always verifying via
`cryptography`.

Asymmetric: `api/` alone holds `JWT_PRIVATE_KEY`; every node holds only `JWT_PUBLIC_KEYS` and can
verify but never forge. Nodes - internet-facing, env visible via `docker inspect` - are the most
exposed part of this system (see Public API by design); compromising one no longer forges tokens for
every other node.

### Key rotation

A token's header carries a `kid`: `sha256(raw public key).digest()[:8]` (hex), derived rather than
configured, so a node can hold several public keys at once, each token saying which one signed it.
That makes rotation possible without ever rejecting a valid token or taking the service down. Nodes
restart individually, one at a time, each accepting both old and new keys throughout:

1. `./setup/gen-keys.sh` for a new keypair.
2. Add its `JWT_PUBLIC_KEYS` entry to every node's env vars (append, don't replace) and restart each
   node, one at a time.
3. Point `api/`'s `JWT_PRIVATE_KEY` at the new key and restart it.
4. After one `TOKEN_TTL_SECONDS`, remove the old entry from every node's `JWT_PUBLIC_KEYS` and
   restart them.

`IP_HASH_KEY` has no such path - one symmetric secret shared everywhere, feeding only a keyed hash.
Rotating it invalidates every in-flight token's `sub` check immediately, so rotate it with a
coordinated restart of `api/` and every node.

### Helper crash resilience

Both helpers wrap their per-request logic in a catch-all `except Exception`: Squid kills an entire
helper pool if enough workers crash in a short window, so one unhandled exception could take down a
whole node, not just one request. A caught exception logs to stderr and denies.

### IP binding

A token's `sub` is `hash_ip(client_ip, IP_HASH_KEY)`, never the raw IP - decoding a token only
reveals the hash. `IP_HASH_KEY` is separate from the signing key (see Key rotation): a node that
leaks it can at most reverse IP hashes in its own logs, never issue tokens.

`hash_ip` hashes `canonical_client_key(ip)`, not the address as given: IPv4 and IPv4-mapped IPv6
hash identically by exact address; plain IPv6 hashes by its `/64` (see Issuance policy for why).

`auth_helper.py` re-hashes the request's real source IP (via `key_extras "%>a"`) and compares with
`hmac.compare_digest`, in the same pass as the other checks. Since `key_extras` is part of Squid's
credentials cache key, a token replayed from a different IP forces a fresh check instead of reusing
a cached verdict.

Requires the upstream to send the PROXY protocol, `require-proxy-header`, and
`proxy_protocol_access allow all` (safe - this port is only reachable from `127.0.0.1`) - without
all three, `%>a` is the upstream's own IP and the check silently no-ops.

#### Local testing

`curl -x` can't send the PROXY header (`--haproxy-protocol` only applies to the destination), so go
through `setup/proxy-protocol-shim.py`, which prepends one and forwards to Squid. The client IP it
claims must be the one the API sees; with the API in Docker that's its network's gateway, not
`127.0.0.1` (a mismatch gets a `403`):

```bash
GATEWAY=$(docker inspect prx-api --format '{{range .NetworkSettings.Networks}}{{.Gateway}}{{end}}')
setup/proxy-protocol-shim.py "$GATEWAY" 8001 &   # <client-ip> <squid-port> [listen-port=9001]

TOKEN=$(curl -s http://127.0.0.1:8000/tokens/cz | jq -r .token)
curl -x http://127.0.0.1:9001 -U "$TOKEN:x" https://suneweb.net/util/ip
```

To check SNI enforcement, pick the SNI independently of the CONNECT host. A matching SNI completes
the handshake; a mismatched or missing one is closed:

```bash
openssl s_client -proxy 127.0.0.1:9001 -proxy_user "$TOKEN" -proxy_pass x \
    -connect suneweb.net:443 -servername suneweb.net </dev/null
# same, with -servername <other-name> (mismatch), and with -noservername
```

### Issuance policy

`app.py` hands out at most one live token per `(hashed client, country)`: a request while the
existing one is still valid returns it unchanged instead of issuing a new one (atomic upsert with
`RETURNING` - see `_issue`). This is what makes "one token per IP per `TOKEN_TTL_SECONDS`" actually
true rather than "per issuance request" - see Bandwidth limiting. A background task purges expired
rows every `TOKEN_TTL_SECONDS`.

IPv6 clients are bucketed by `/64`, not exact address, for both issuance and the IP-lock - a
residential `/64` gives a client 2^64 addresses to rotate through otherwise. IPv4 stays exact.
Squid's own `maxconn 2` (see Concurrency limit caveat) is still per exact address regardless - a
Squid limitation, not a choice made here.

### Dual-stack clients

A token is bound to the address it was requested from, and IPv4 and plain IPv6 hash differently
(see IP binding). A client with both families can fetch its token over one and reach the proxy over
the other, and gets a `407` right after being issued a token.

That `407` carries the same kind of header as Detecting a rejected domain:

```
Proxy-Status: proxy; error=http_request_denied; details="token IP mismatch"
```

It is only sent when the token is otherwise valid (signature, expiry, country) - garbage or expired
tokens get a plain `407`. It covers any address mismatch, not only a different family.

Client contract: on a `407` with `token IP mismatch`, request a new token over the **same address
family used to reach the proxy** and retry once. Alternatively, connect to the token API and the
proxy over the same family from the start. Nothing here is server-side-fixable: the proxy can't
know the client's other address.

### Domain matching rules

Matching is exact, not suffix-based:

- `example.com` matches only itself, not subdomains.
- `*.example.com` matches immediate children only (`api.example.com`), not deeper ones or the apex
  (add those as their own rows).

This avoids suffix matching turning a shared-hosting domain (S3, GitHub Pages, etc.) into a wildcard
for attacker-registrable subdomains.

### SNI enforcement

After `CONNECT a.example:443`, a client could send a ClientHello for another name and reach whatever
answers for it at `a.example`'s address. So every CONNECT that passed the other checks is forwarded to
a loopback-only second port of the same Squid (`127.0.0.1:3129`). It peeks at the ClientHello
(nothing is decrypted) and `sni_check_helper.py` requires an SNI equal to the CONNECT host
(case-insensitive, trailing dot ignored). The host is already allowlisted by then, so no allowlist
lookup is needed. Anything else is closed (`ssl_bump terminate`). Plain HTTP has no SNI. A mismatch is closed
without explanation: normal clients (e.g. Java's `HttpClient`) send the CONNECT host as SNI.

#### Why a second port

On an `ssl-bump` port, Squid answers a CONNECT that `http_access` denies with `200` and an error page
over TLS using the port's certificate, without consulting `ssl_bump`. That would replace the plain
`403` + `Proxy-Status` with a TLS handshake and expose the throwaway cert. So the client-facing port
(3128) has no `ssl-bump`; only the second port does. There, `http_access` allows CONNECT and the
checks (public destination, SNI) are `ssl_bump` conditions, so a failure terminates. It has no
allowlist of its own, so it must stay loopback-only and unpublished.

- The `cache_peer` name `sni-gate.invalid` resolves to `127.0.0.1` via `unbound` (`entrypoint.sh`);
  a literal IP is probed before the port listens, leaving the peer dead for seconds after each start.
- Credentials aren't forwarded. Throttling, `client_conn_limit` and access logging happen on 3128 only.

Consequences:

- A CONNECT to an IP literal is denied - SNI can't carry an IP.
- ECH is effectively forbidden: its visible SNI is the provider's `public_name`, not the CONNECT host.
- Non-TLS bytes inside a CONNECT to 443 are dropped.
- A failed SNI check is a closed connection after the `200` - no `403` or `Proxy-Status`.
- Not covered: CDN domain fronting (SNI `a`, then `Host: b` inside the encrypted stream).

Needs Squid's OpenSSL build (`squid-openssl`) and, on the port, a throwaway certificate generated at
build time and never presented.

### Detecting a rejected domain (Proxy-Status)

An authenticated request to a non-allowlisted destination gets a `403` carrying an
[RFC 9209](https://www.rfc-editor.org/rfc/rfc9209.html) header (Squid doesn't emit one itself, so
`squid.conf` adds it via `reply_header_add`):

```
Proxy-Status: proxy; error=http_request_denied; details="domain not allowed"
```

For plain HTTP clients should treat `403` + `error=http_request_denied` as "the proxy refused this
domain", distinct from an origin's own 403. For HTTPS the same response is the failed `CONNECT`
(e.g. Java's `Tunnel failed, got: 403`), where most clients can't read headers. (A tunnel that passed
this check but fails the SNI check is just closed - see SNI enforcement.) Only the
domain-allowlist denial is tagged; other denials (bad port, private range, concurrency) are not. The
header is informational, not authoritative (RFC 9209 §2).

### Access logging

`logformat` logs one extra field: `%{tag}note` - `<ip_hash[:16]>/<sub[:16]>` (or `-/-` if the token
didn't decode) - never the raw token or IP. Populated for any request reaching the final
`http_access` line regardless of verdict. The first half is the current request's source-IP hash;
the second is the token's original `sub` - for a replayed token from another IP they differ.
Rotating `IP_HASH_KEY` changes both; rotating the signing keys changes neither.

### SSRF hardening

`private_dst` denies internal/private/special-use ranges (loopback, RFC1918, CGNAT, link-local,
multicast, reserved blocks, IPv6 equivalents) regardless of auth or allowlist. A source-IP
allowlist (Squid's `localnet` ACL) is deliberately not used: this proxy is meant to be reachable
from anywhere, so restricting by source IP would just be the classic open-proxy bug - trusting
whoever happens to reach the port.

### Concurrency limit caveat

`client_conn_limit` (`maxconn 2`) limits each client IP to two connections, which also counts idle
keep-alive tunnels. Squid can't key on the token, but tokens are IP-locked, so this approximates a
limit per token. HTTP/2 requests to one host share a tunnel, so two connections allow two hosts at
a time. Known gaps: clients sharing a CGNAT IP share the limit, and this ACL stays per exact address
even for IPv6, where issuance and the IP-lock are per-`/64`.

### Bandwidth limiting

TLS passthrough means Squid's delay pools are the only lever against an authenticated connection's
throughput.

Uses a **Class 4** pool - per-authenticated-user (the "user" _is_ the JWT) - with
aggregate/network/individual tiers `none`, since the IP-lock and `client_conn_limit` already cover
per-IP/per-connection limits.

Cap: `32000/524288` (bytes/sec restore/max) = 256 kbit/s steady, 512 KB burst, ~16s refill from
empty. Sized for small, metadata-style responses (typically 3-70 KB, ~200 KB worst case measured).
Since issuance is idempotent, `32000 * TOKEN_TTL_SECONDS + 524288` (~19.7 MB at the 600s default) is
the real per-IP ceiling per window, not just per token.

Two Squid defaults are overridden:

- `delay_initial_bucket_level 100` - Squid otherwise starts a fresh bucket half-full.
- `authenticate_ttl 20 minutes` - the bucket lives as long as its `Auth::User` object; Squid's
  1-hour default would outlive a token for no reason. Set to 2x `TOKEN_TTL_SECONDS`'s default - a
  literal, since `squid.conf` has no other channel to that value.

### Tunnel lifetime

`client_lifetime 20 minutes` and `read_timeout 20 minutes` (with `authenticate_ttl`, above) are all
2x `TOKEN_TTL_SECONDS`'s default, so a tunnel can't outlive its token by much and expiry/revocation
take effect. Edit all three if `TOKEN_TTL_SECONDS` changes.

- `client_lifetime` is the one that matters: it closes even busy tunnels (Squid's default is 1 day).
- `read_timeout` only closes idle ones (the default is 15 minutes); a stream with keepalives, like
  Firestore's, rarely hits it.

Clients must reconnect cleanly: long-lived streams are cut at the limit, with a fresh token if
needed.

Delay pools throttling CONNECT-tunneled traffic requires a modern Squid version.

### Kill switch & DNS

Before the tunnel comes up, or if it drops, a container sharing its netns has no protection by
default - it'd fall back to routing out the docker bridge as this host's own IP. Two layers close
that off:

1. **Squid never starts until the tunnel is confirmed.** `entrypoint.sh` waits for `wg0` (up to
   60s), then watches it - if it disappears, kills Squid and exits non-zero so
   `restart: unless-stopped` recreates against the current netns. Separately, wireguard's own
   `healthcheck` (`curl --interface wg0` against `TUNNEL_CHECK_URL`) gates squid's
   `depends_on: condition: service_healthy`, so squid isn't created until the tunnel is actually
   passing traffic.

2. **A kill switch in `wg0.conf`** rejects any outbound packet not going out `wg0`, not part of an
   established connection (so replies to inbound connections arriving via the docker bridge still
   work), and not carrying `wg-quick`'s fwmark - covering the gap before `wg0` exists and the
   wireguard container's own traffic (see `docker/wireguard/wg0.conf.example` for the exact rules).

DNS follows the same rule: `dns_nameservers 127.0.0.1` points Squid at a local `unbound` that
`entrypoint.sh` configures from `DNS_UPSTREAM` (defaults to Quad9's unfiltered DoT, `dns10.quad9.net`) - never the netns's
inherited `resolv.conf`.

### Public API by design

`GET /tokens/{country}` has no auth of its own - anyone reaching `api/` can request a token.
Intentional: a client-embedded credential isn't a real secret, so gating issuance on one would be
theater. The real controls are a valid, IP-locked, short-lived token (see Issuance policy) and a
destination allowlist.

### SQLite WAL mode

Only `issuance` runs in WAL mode - it's written on every request, so reads shouldn't block on that.
`journal_mode` is set once at creation by `init-db.sh`'s `api` target; `synchronous`/`busy_timeout`
are reasserted per connection by `app.py`'s SQLAlchemy `connect` event instead.

`allowed_domains` is deliberately not WAL: it's bind-mounted as a single read-only file, and even a
plain `mode=ro` open of a WAL-mode DB needs to create `-wal`/`-shm` siblings for reads - which
`init-db.sh`'s `proxy` target never creates and a read-only mount can't create either.

`domain_check_helper.py` opens it with plain `mode=ro` (`busy_timeout=2000` absorbs a query landing
mid-write) rather than `immutable=1`: immutable mode is faster, but a long-lived helper connection
would then never notice the file changing at all, ever - live-updating the allowlist outweighs that.
Updating it is a plain write to the file (with `sqlite3`, e.g.) - running helpers pick it up on
their next query, no restart needed.

#!/bin/bash
# Generates an Ed25519 keypair and an IP_HASH_KEY, and prints them - never
# writes a .env file (see README, Setup). The last 32 bytes of openssl's
# PKCS8/SubjectPublicKeyInfo DER output are the raw seed/public key.
set -euo pipefail

workdir=$(mktemp -d)
trap 'rm -rf "$workdir"' EXIT

openssl genpkey -algorithm ed25519 -out "$workdir/private.pem"
openssl pkey -in "$workdir/private.pem" -pubout -out "$workdir/public.pem"
openssl pkey -in "$workdir/private.pem" -outform DER -out "$workdir/private.der"
openssl pkey -in "$workdir/public.pem" -pubin -outform DER -out "$workdir/public.der"

# PKCS8/SubjectPublicKeyInfo DER for Ed25519 is fixed-length (48/44 bytes) -
# only true because every other field in it is fixed-size too. If some
# openssl build ever changes that (e.g. adds the optional RFC 5958
# publicKey attribute), `tail -c 32` would silently grab the wrong bytes -
# so check rather than assume.
private_der_len=$(wc -c < "$workdir/private.der")
public_der_len=$(wc -c < "$workdir/public.der")
if [ "$private_der_len" -ne 48 ] || [ "$public_der_len" -ne 44 ]; then
    echo "gen-keys.sh: unexpected DER length (private $private_der_len," \
        "expected 48; public $public_der_len, expected 44) -" \
        "openssl's key encoding may have changed, aborting" >&2
    exit 1
fi

private_key=$(tail -c 32 "$workdir/private.der" | base64)
public_key=$(tail -c 32 "$workdir/public.der" | base64)
ip_hash_key=$(openssl rand -base64 32)

cat <<EOF
# New keypair - see README "Key rotation" for how to roll these out
# without downtime.
JWT_PRIVATE_KEY=$private_key   # api/ only
JWT_PUBLIC_KEYS=$public_key    # every node's country/<x>/.env (comma-separated list; append, don't replace, when rotating)

# New IP-hashing key - shared by api/ and every node, same value everywhere.
IP_HASH_KEY=$ip_hash_key
EOF

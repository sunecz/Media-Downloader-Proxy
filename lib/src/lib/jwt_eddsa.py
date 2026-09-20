#!/usr/bin/env python3
"""
Minimal Ed25519-only JWT encode/decode (see README for why hand-rolled).
Shared by api/ and squid/ via this `lib` package.

Asymmetric: the API holds the private key and signs; every node holds
only public keys and verifies. `kid` = sha256(raw pubkey)[:8], derived
rather than configured, which is what enables rotation (see README, Key
rotation).
"""
import base64
import hashlib
import hmac
import ipaddress
import time

import msgspec
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat


class JWTError(Exception):
    pass


class Header(msgspec.Struct):
    alg: str
    typ: str
    kid: str


class TokenClaims(msgspec.Struct):
    sub: str
    country: str
    iat: int
    exp: int


def _public_key_bytes(public_key: Ed25519PublicKey) -> bytes:
    return public_key.public_bytes(Encoding.Raw, PublicFormat.Raw)


def _kid_for(public_key: Ed25519PublicKey) -> str:
    return hashlib.sha256(_public_key_bytes(public_key)).digest()[:8].hex()


def load_private_key(b64: str) -> Ed25519PrivateKey:
    """Base64 of the raw 32-byte seed (see setup/gen-keys.sh)."""
    return Ed25519PrivateKey.from_private_bytes(base64.b64decode(b64))


def load_public_keys(csv: str) -> dict[str, Ed25519PublicKey]:
    """Comma-separated base64 raw public keys (JWT_PUBLIC_KEYS), keyed by
    each one's derived `kid` (see README, Key rotation)."""
    keys: dict[str, Ed25519PublicKey] = {}
    for entry in csv.split(","):
        entry = entry.strip()
        if not entry:
            continue
        public_key = Ed25519PublicKey.from_public_bytes(base64.b64decode(entry))
        keys[_kid_for(public_key)] = public_key
    return keys


def canonical_client_key(ip: str) -> str:
    """IPv4-mapped IPv6 -> its IPv4; plain IPv6 -> its /64; else unchanged
    (see README, Issuance policy)."""
    addr = ipaddress.ip_address(ip)
    if isinstance(addr, ipaddress.IPv6Address):
        mapped = addr.ipv4_mapped
        if mapped is not None:
            return mapped.compressed
        network = ipaddress.ip_network(f"{addr}/64", strict=False)
        return network.network_address.compressed
    return addr.compressed


def hash_ip(ip: str, key: bytes) -> str:
    """HMAC-SHA256(key, canonical_client_key(ip)), hex-encoded (see README,
    IP binding)."""
    return hmac.new(key, canonical_client_key(ip).encode(), hashlib.sha256).hexdigest()


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(data: str) -> bytes:
    padding = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + padding)


def encode(claims: TokenClaims, private_key: Ed25519PrivateKey) -> str:
    kid = _kid_for(private_key.public_key())
    header = Header(alg="EdDSA", typ="JWT", kid=kid)
    header_b64 = _b64url_encode(msgspec.json.encode(header))
    payload_b64 = _b64url_encode(msgspec.json.encode(claims))
    signing_input = f"{header_b64}.{payload_b64}".encode()
    signature = private_key.sign(signing_input)
    return f"{header_b64}.{payload_b64}.{_b64url_encode(signature)}"


def decode(token: str, public_keys: dict[str, Ed25519PublicKey]) -> TokenClaims:
    try:
        header_b64, payload_b64, signature_b64 = token.split(".")
    except ValueError:
        raise JWTError("malformed token")

    try:
        header = msgspec.json.decode(_b64url_decode(header_b64), type=Header)
    except Exception:
        raise JWTError("malformed header")

    if header.alg != "EdDSA":
        raise JWTError("unsupported alg")

    public_key = public_keys.get(header.kid)
    if public_key is None:
        raise JWTError("unknown key")

    signing_input = f"{header_b64}.{payload_b64}".encode()
    try:
        signature = _b64url_decode(signature_b64)
    except Exception:
        raise JWTError("malformed signature")

    try:
        public_key.verify(signature, signing_input)
    except InvalidSignature:
        raise JWTError("bad signature")

    try:
        claims = msgspec.json.decode(
            _b64url_decode(payload_b64), type=TokenClaims)
    except Exception:
        raise JWTError("malformed payload")

    if time.time() >= claims.exp:
        raise JWTError("expired")

    return claims

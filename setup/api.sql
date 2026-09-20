-- One live row per (ip_hash, country) - see README, Issuance policy.
CREATE TABLE IF NOT EXISTS issuance (
    ip_hash TEXT NOT NULL,
    country TEXT NOT NULL,
    token TEXT NOT NULL,
    exp INTEGER NOT NULL,
    PRIMARY KEY (ip_hash, country)
);

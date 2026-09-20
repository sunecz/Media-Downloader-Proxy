-- Destination allowlist for domain_check_helper.py. Matching rules (exact
-- vs. `*.` wildcard) are documented in README.
CREATE TABLE IF NOT EXISTS allowed_domains (
    domain TEXT PRIMARY KEY
);

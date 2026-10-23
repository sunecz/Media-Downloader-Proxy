#!/bin/bash
# Ties Squid's lifecycle to the WireGuard tunnel's (see README, Kill
# switch & DNS): waits for wg0, starts a local unbound resolver, runs the
# base image's entrypoint.sh as a child, then watches both - if either
# dies, tears the other down and exits non-zero so `restart:
# unless-stopped` recreates against WireGuard's current netns.
set -uo pipefail

log() { echo "entrypoint: $*" >&2; }

wg_present() { [ -e /sys/class/net/wg0 ]; }

wait_for_wg0() {
    local waited=0
    until wg_present; do
        if [ "$waited" -ge 60 ]; then
            log "wg0 did not appear within 60s, refusing to start"
            exit 1
        fi
        sleep 1
        waited=$((waited + 1))
    done
}

render_unbound_conf() {
    local upstream="${DNS_UPSTREAM:-9.9.9.10@853#dns10.quad9.net 149.112.112.10@853#dns10.quad9.net 2620:fe::10@853#dns10.quad9.net 2620:fe::fe:10@853#dns10.quad9.net}"
    local tls_upstream=no entry forward_addrs=""
    for entry in $upstream; do
        case "$entry" in
            *@853#*) tls_upstream=yes ;;
        esac
        forward_addrs="${forward_addrs}    forward-addr: ${entry}
"
    done

    {
        echo "server:"
        # Ubuntu's unbound defaults to chroot "/etc/unbound", breaking the
        # absolute tls-cert-bundle path below - already isolated, disable it.
        echo "    chroot: \"\""
        echo "    interface: 127.0.0.1"
        echo "    interface: ::1"
        echo "    do-ip4: yes"
        echo "    do-ip6: yes"
        echo "    access-control: 127.0.0.1/32 allow"
        echo "    access-control: ::1/128 allow"
        echo "    use-syslog: no"
        echo "    logfile: \"\""
        echo "    verbosity: 1"
        echo "    prefetch: yes"
        echo "    tls-cert-bundle: /etc/ssl/certs/ca-certificates.crt"
        # squid.conf's cache_peer name (a literal IP gets probed before the port listens).
        echo "    local-data: \"sni-gate.invalid. 30 IN A 127.0.0.1\""
        echo
        echo "forward-zone:"
        echo "    name: \".\""
        [ "$tls_upstream" = yes ] && echo "    forward-tls-upstream: yes"
        printf '%s' "$forward_addrs"
    } > /etc/unbound/unbound.conf
}

wait_for_wg0
render_unbound_conf

# -d: without it, unbound daemonizes and the backgrounded process
# exits right after forking - the liveness check below would misread
# that as a crash.
unbound -d -c /etc/unbound/unbound.conf &
unbound_pid=$!

# Give unbound a moment to bind before Squid starts resolving through it.
sleep 1
if ! kill -0 "$unbound_pid" 2>/dev/null; then
    log "unbound failed to start"
    exit 1
fi

/usr/local/bin/entrypoint.sh "$@" &
squid_pid=$!

# access_log writes to a real file (squid.conf) - mirror it into this
# script's own, already-inherited stdout. -F waits for/follows it.
mkdir -p /var/log/squid
tail -qF /var/log/squid/access.log &
tail_pid=$!

shutdown() {
    log "shutting down"
    kill -TERM "$squid_pid" "$unbound_pid" "$tail_pid" 2>/dev/null
    wait "$squid_pid" "$unbound_pid" "$tail_pid" 2>/dev/null
}
trap 'shutdown; exit 0' TERM INT

while true; do
    if ! kill -0 "$squid_pid" 2>/dev/null; then
        log "squid exited, shutting down"
        kill -TERM "$unbound_pid" "$tail_pid" 2>/dev/null
        exit 1
    fi
    if ! wg_present; then
        log "wg0 disappeared, shutting down"
        shutdown
        exit 1
    fi
    sleep 5
done

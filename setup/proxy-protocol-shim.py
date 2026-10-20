#!/usr/bin/env python3
"""Local-testing shim: prepends a PROXY protocol v1 header to each connection.

curl can't send the PROXY header Squid requires to a proxy, so point it here
instead (see README, Local testing). Usage:

    proxy-protocol-shim.py <client-ip> <squid-port> [listen-port=9001]
"""

import socket
import sys
import threading


def pipe(src: socket.socket, dst: socket.socket) -> None:
    try:
        while data := src.recv(65536):
            dst.sendall(data)
    except OSError:
        pass
    finally:
        for s in (src, dst):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


def handle(client: socket.socket, client_ip: str, upstream: tuple[str, int]) -> None:
    server = socket.create_connection(upstream)
    server.sendall(f"PROXY TCP4 {client_ip} {upstream[0]} 50000 {upstream[1]}\r\n".encode())
    threading.Thread(target=pipe, args=(client, server), daemon=True).start()
    pipe(server, client)


def main() -> None:
    if len(sys.argv) not in (3, 4):
        sys.exit(__doc__)
    client_ip = sys.argv[1]
    upstream = ("127.0.0.1", int(sys.argv[2]))
    listen_port = int(sys.argv[3]) if len(sys.argv) == 4 else 9001

    listener = socket.socket()
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", listen_port))
    listener.listen()
    print(f"listening on 127.0.0.1:{listen_port} -> {upstream[0]}:{upstream[1]} as {client_ip}", file=sys.stderr)
    while True:
        client, _ = listener.accept()
        threading.Thread(target=handle, args=(client, client_ip, upstream), daemon=True).start()


if __name__ == "__main__":
    main()

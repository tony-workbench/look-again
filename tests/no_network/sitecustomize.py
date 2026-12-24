"""Refuses every connection and name lookup that does not stay on this machine, or goes to a service in use here.

conftest.py loads it into pytest and puts this folder on PYTHONPATH, so Python loads it at the start of each
Python program a test starts. It works below httpx, urllib and gRPC's Python side alike: they all use a socket.
"""

import ipaddress
import socket
import ssl

LOCAL = {"localhost", "ip6-localhost", "", None}
# Where scripts/stack.sh and scripts/nasiko.sh run the real ones: console, supplier, Relate, Nasiko, converter, Dapr.
SERVICES = {8700, 8701, 7474, 7687, 7688, 8080, 8790, 3500, 50001, 50005, 50006, 6380}


class LeftTheMachine(BaseException):
    """Not an Exception, so code that keeps going after a failed call cannot hide it."""


def is_local(host: object) -> bool:
    if isinstance(host, bytes):
        host = host.decode("ascii", "replace")
    if host in LOCAL:
        return True
    try:
        address = ipaddress.ip_address(str(host).split("%")[0])
    except ValueError:
        return False
    return address.is_loopback or address.is_unspecified


def check(host: object, port: object = None) -> None:
    if not is_local(host):
        raise LeftTheMachine(f"a test called {host}")
    if port in SERVICES:
        raise LeftTheMachine(f"a test called the service on this machine's port {port}")


def install() -> None:
    if getattr(socket, "_only_local", False):
        return
    lookup = socket.getaddrinfo

    def getaddrinfo(host, *args, **kwargs):
        check(host)
        return lookup(host, *args, **kwargs)

    class Local(socket.socket):
        def _check(self, address: object) -> None:
            if self.family in (socket.AF_INET, socket.AF_INET6) and isinstance(address, tuple):
                check(*address[:2])

        def connect(self, address):
            self._check(address)
            return super().connect(address)

        def connect_ex(self, address):
            self._check(address)
            return super().connect_ex(address)

        def sendto(self, data, *rest):
            self._check(rest[-1])
            return super().sendto(data, *rest)

        def sendmsg(self, buffers, ancdata=(), flags=0, address=None):
            if address is not None:
                self._check(address)
            return super().sendmsg(buffers, ancdata, flags, address)

    tls_connect = ssl.SSLSocket._real_connect

    def real_connect(self, address, connect_ex):  # an SSLSocket was made from the plain socket when ssl was loaded
        Local._check(self, address)
        return tls_connect(self, address, connect_ex)

    ssl.SSLSocket._real_connect = real_connect
    socket.getaddrinfo = getaddrinfo
    socket.socket = Local
    socket._only_local = True


install()

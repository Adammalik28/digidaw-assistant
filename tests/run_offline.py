"""Run a test file without accidental outbound connections from Python's socket module.

Local HTTP fixtures and Unix sockets still work. This guard is for routine tests, not
an OS sandbox. Tests using subprocesses or native network clients still need mocks.
"""
import ipaddress
import runpy
import sys


def local_only(event, args):
    if event in ("socket.connect", "socket.sendto"):
        address = args[1]
        if not isinstance(address, tuple):  # Unix-domain socket
            return
        host = address[0]
    elif event in ("socket.getaddrinfo", "socket.gethostbyname", "socket.gethostbyaddr"):
        host = args[0]
    else:
        return
    if isinstance(host, bytes):
        host = host.decode("ascii", errors="replace")
    if host is None or str(host).lower().rstrip(".") == "localhost":
        return
    try:
        address = ipaddress.ip_address(host)
        # getaddrinfo on a numeric address is a local conversion. A subsequent
        # connect/sendto still has to pass the loopback check.
        if event == "socket.getaddrinfo" or address.is_loopback:
            return
    except ValueError:
        pass
    raise OSError("Tes offline hanya mengizinkan koneksi lokal")


if __name__ == "__main__":
    sys.addaudithook(local_only)
    sys.argv.pop(0)
    runpy.run_path(sys.argv[0], run_name="__main__")

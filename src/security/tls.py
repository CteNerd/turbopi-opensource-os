"""TLS for every listener (E5.2): one server context, handshake in the worker, loopback-only plaintext."""
import socket
import ssl
from http.server import ThreadingHTTPServer
from typing import Optional

IO_TIMEOUT_S = 15
LOOPBACK = ('127.0.0.1', 'localhost', '::1')


def server_context(cert: str, key: str) -> ssl.SSLContext:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(cert, key)
    return ctx


def require_transport(host: str, tls_cert: str, tls_key: str) -> Optional[ssl.SSLContext]:
    """TLS when configured. Plaintext is refused on any non-loopback address (ADR-0006 section 3)."""
    if bool(tls_cert) != bool(tls_key):
        raise PermissionError('E_CONFIG: TLS needs both a certificate and a key')
    if tls_cert:
        return server_context(tls_cert, tls_key)
    if host not in LOOPBACK:
        raise PermissionError(f'E_CONFIG: plaintext listener on {host} refused; configure a TLS certificate and key')
    return None


class TLSThreadingHTTPServer(ThreadingHTTPServer):
    """Handshake runs in the per-connection worker (never accept()), bounded by IO_TIMEOUT_S."""
    tls_context: Optional[ssl.SSLContext] = None
    daemon_threads = True

    def finish_request(self, request, client_address):
        if self.tls_context is not None:
            try:
                request.settimeout(IO_TIMEOUT_S)
                request = self.tls_context.wrap_socket(request, server_side=True)
            except (ssl.SSLError, OSError):
                return
        super().finish_request(request, client_address)


def make_http_server(host: str, port: int, handler, ctx: Optional[ssl.SSLContext]) -> TLSThreadingHTTPServer:
    cls = type('Server', (TLSThreadingHTTPServer,),
               {'address_family': socket.AF_INET6 if ':' in host else socket.AF_INET})
    server = cls((host, port), handler)
    server.tls_context = ctx
    return server

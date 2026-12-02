"""HTTP and TLS serving for local workloads under sections 9.2 and 13.2."""

import logging
import os
import ssl
import threading
from collections.abc import Callable
from typing import Any

_LOG = logging.getLogger(__name__)


class _CertificateReloader:
    def __init__(
        self,
        context: ssl.SSLContext,
        certificate: str,
        key: str,
        signature: tuple[tuple[int, int, int], ...] | None = None,
    ) -> None:
        self.context = context
        self.certificate = certificate
        self.key = key
        self.signature = signature if signature is not None else self._signature()

    def _signature(self) -> tuple[tuple[int, int, int], ...]:
        stats = (os.stat(self.certificate), os.stat(self.key))
        return tuple((item.st_ino, item.st_size, item.st_mtime_ns) for item in stats)

    def reload_if_changed(self) -> None:
        try:
            signature = self._signature()
            if signature != self.signature:
                self.context.load_cert_chain(self.certificate, self.key)
                self.signature = signature
        except (OSError, ssl.SSLError):
            _LOG.warning("tls-certificate-reload-failed")

    def watch(self, stop: threading.Event) -> None:
        while not stop.wait(60):
            self.reload_if_changed()


def serve(application: str | Callable[..., Any], *, factory: bool = False) -> None:
    """Serve a unit with optional renewable TLS as required by sections 9.2 and 13.2."""
    import uvicorn

    certificate = os.environ.get("TLS_CERTIFICATE_FILE")
    key = os.environ.get("TLS_KEY_FILE")
    if bool(certificate) != bool(key):
        raise ValueError("tls-configuration-invalid")
    port = int(os.environ.get("PORT", "8000"))
    if not certificate or not key:
        uvicorn.run(
            application,
            factory=factory,
            host="0.0.0.0",  # noqa: S104
            port=port,
            access_log=False,
        )
        return

    try:
        signature = tuple(
            (item.st_ino, item.st_size, item.st_mtime_ns)
            for item in (os.stat(certificate), os.stat(key))
        )
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(certificate, key)
    except (OSError, ssl.SSLError):
        raise RuntimeError("tls-certificate-invalid") from None
    config = uvicorn.Config(
        application,
        factory=factory,
        host="0.0.0.0",  # noqa: S104
        port=port,
        access_log=False,
        ssl_certfile=certificate,
        ssl_keyfile=key,
    )
    config.load()
    if config.ssl is None:
        raise RuntimeError("tls-configuration-invalid")
    config.ssl.minimum_version = ssl.TLSVersion.TLSv1_2
    reloader = _CertificateReloader(config.ssl, certificate, key, signature)
    stop = threading.Event()
    watcher = threading.Thread(target=reloader.watch, args=(stop,), daemon=True)
    watcher.start()
    try:
        uvicorn.Server(config).run()
    finally:
        stop.set()
        watcher.join()

"""P5-09 offline child bootstrap for real CNINFO CLI subprocesses.

This directory is put first on ``PYTHONPATH`` only for the child processes
started by the ``tests/e2e/test_p5_d*`` cards.  CPython imports
``sitecustomize`` automatically at interpreter start-up, so the child still runs
the real command line

    python -m src.company_wiki_adapter_cli discover --config <owned config>

while three seams are replaced *before any provider code loads*:

1. **official-host mapping** — ``urllib.request.urlopen`` rewrites only
   ``www.cninfo.com.cn`` / ``static.cninfo.com.cn`` onto the loopback
   ``ThreadingHTTPServer`` named by ``P5_LOOPBACK``.  The request itself is the
   unmodified production ``urllib`` call, so headers, method, body and the
   streamed response are real HTTP over TCP.
2. **non-loopback refusal** — ``socket.getaddrinfo`` and ``socket.socket.connect``
   refuse every non-loopback destination, so an unexpected outbound call is an
   error instead of silent traffic.
3. **browser runtime refusal** — ``playwright`` and the legacy ``src.*`` browser
   shims raise ``ImportError`` the moment anything imports them, so a provider
   that still reached for the SPA/browser stack could not even start.

Everything above those seams (configuration loading and validation, request
building, ``cninfo_identity``, ``CninfoAnnouncementClient``, the streamed PDF
transport, budget accounting, JSON serialization) is unmodified production code.
"""

from __future__ import annotations

import os
import socket
import sys
import urllib.error
import urllib.request
from urllib.parse import urlsplit, urlunsplit

P5_OFFLINE = True
_BASE = os.environ.get("P5_LOOPBACK", "")
_ORIGINAL_URLOPEN = urllib.request.urlopen
_ORIGINAL_GETADDRINFO = socket.getaddrinfo
_ORIGINAL_CONNECT = socket.socket.connect
_REDIRECT_HOSTS = frozenset({"www.cninfo.com.cn", "static.cninfo.com.cn"})
_LOOPBACK_NAMES = frozenset({"localhost", "127.0.0.1", "::1", "0000::1"})
_BLOCKED_MODULES = (
    "playwright",
    "src.browser",
    "src.downloader",
    "src.orgid",
)


def _rewrite(url: str) -> str:
    parts = urlsplit(url)
    if parts.hostname not in _REDIRECT_HOSTS:
        return url
    if not _BASE:
        raise urllib.error.URLError(
            "p5 offline bootstrap: P5_LOOPBACK is not set, refusing to reach "
            f"the public network for {url!r}"
        )
    base = urlsplit(_BASE)
    return urlunsplit((base.scheme, base.netloc, parts.path, parts.query, ""))


def _loopback_urlopen(request, *args, **kwargs):
    if isinstance(request, urllib.request.Request):
        request.full_url = _rewrite(request.full_url)
    elif isinstance(request, (str, bytes)):
        text = request if isinstance(request, str) else request.decode("utf-8")
        request = _rewrite(text)
    return _ORIGINAL_URLOPEN(request, *args, **kwargs)


def _is_loopback(host: object) -> bool:
    if isinstance(host, bytes):
        host = host.decode("ascii", "ignore")
    if not isinstance(host, str):
        return True
    name = host.strip("[]").lower()
    if name in _LOOPBACK_NAMES:
        return True
    return name.startswith("127.")


def _refuse(host: object) -> None:
    if not _is_loopback(host):
        raise OSError(-2, f"p5 offline bootstrap: non-loopback network refused: {host!r}")


def _guarded_getaddrinfo(host, port, *args, **kwargs):
    _refuse(host)
    return _ORIGINAL_GETADDRINFO(host, port, *args, **kwargs)


def _guarded_connect(self, address):
    if isinstance(address, tuple) and address:
        _refuse(address[0])
    return _ORIGINAL_CONNECT(self, address)


class _BlockedImport:
    def find_spec(self, fullname, path=None, target=None):
        for blocked in _BLOCKED_MODULES:
            if fullname == blocked or fullname.startswith(blocked + "."):
                raise ImportError(
                    f"p5 offline bootstrap: browser runtime import refused: {fullname}"
                )
        return None


def _install() -> None:  # pragma: no cover - bootstrap must never break start-up
    # The test tree is not in the typed target set, so these monkey-patches need
    # no suppression comments (the shipped card keeps the tree free of them).
    urllib.request.urlopen = _loopback_urlopen
    socket.getaddrinfo = _guarded_getaddrinfo
    socket.socket.connect = _guarded_connect
    sys.meta_path.insert(0, _BlockedImport())


_install()

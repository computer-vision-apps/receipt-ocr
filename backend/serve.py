"""Safe CLI server launcher enforcing local loopback vs explicit demo-mode binding."""

from __future__ import annotations

import os

import uvicorn

LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost"}


def resolve_bind_config() -> tuple[str, str, int, bool]:
    mode = os.getenv("RECEIPT_MODE", "local")
    if mode not in {"local", "demo"}:
        raise RuntimeError(f"Unsupported RECEIPT_MODE: {mode!r}")
    host = os.getenv("RECEIPT_HOST", "127.0.0.1")
    port = int(os.getenv("RECEIPT_PORT", os.getenv("PORT", "8050")))
    if not 1 <= port <= 65535:
        raise RuntimeError(f"Invalid port: {port}")
    if host not in LOOPBACK_HOSTS and mode != "demo":
        raise RuntimeError("Non-loopback bind host requires RECEIPT_MODE=demo")
    trust_proxy = os.getenv("RECEIPT_TRUST_PROXY", "0") == "1" and mode == "demo"
    return mode, host, port, trust_proxy


def main() -> None:
    _mode, host, port, trust_proxy = resolve_bind_config()
    uvicorn.run(
        "backend.app:app",
        host=host,
        port=port,
        access_log=False,
        proxy_headers=trust_proxy,
        forwarded_allow_ips="*" if trust_proxy else "127.0.0.1",
    )


if __name__ == "__main__":
    main()

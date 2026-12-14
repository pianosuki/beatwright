"""Loopback address validation shared by the local servers and the CLI."""

from __future__ import annotations

from ipaddress import ip_address


def loopback_host(value: str) -> str:
    """Check a bind address or Host header without a DNS lookup."""
    host = value.lower()
    if host in {"localhost", "localhost."}:
        return "localhost"
    if "%" not in host:
        try:
            address = ip_address(host)
        except ValueError:
            pass
        else:
            mapped = getattr(address, "ipv4_mapped", None)
            if address.is_loopback or (mapped and mapped.is_loopback):
                return str(address)
    raise ValueError("Choose localhost or a loopback IP address. Remote access is not supported")

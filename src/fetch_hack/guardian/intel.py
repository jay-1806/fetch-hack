"""IP reputation lookups for the Enricher.

Live lookups use the free ip-api.com batch endpoint (no key needed, up to 100
addresses per call). If the service cannot be reached, the Enricher falls back
to a small built-in table for the sample data, and says so in its answer.
"""

from __future__ import annotations

import ipaddress
from typing import Any

import httpx

IP_API_BATCH_URL = "http://ip-api.com/batch"
IP_API_FIELDS = "status,message,country,countryCode,isp,org,as,proxy,hosting,query"

KNOWN_TOR_EXITS = {"185.220.101.4", "185.220.101.33", "185.220.102.8", "199.249.230.87", "171.25.193.25"}
KNOWN_SCANNERS = {"71.6.135.131", "66.240.205.34", "162.142.125.10", "89.248.165.52", "45.33.32.156"}
KNOWN_C2 = {"5.188.10.176", "45.155.205.233"}
TRUSTED_PROVIDERS = ("google", "cloudflare", "github", "microsoft", "fastly", "apple")

OFFLINE_INTEL: dict[str, dict[str, Any]] = {
    **{ip: {"country": "DE", "isp": "Tor exit relay", "proxy": True, "hosting": True} for ip in KNOWN_TOR_EXITS},
    **{ip: {"country": "US", "isp": "Internet scanning service", "proxy": False, "hosting": True}
       for ip in KNOWN_SCANNERS},
    **{ip: {"country": "RU", "isp": "Bulletproof hosting", "proxy": False, "hosting": True} for ip in KNOWN_C2},
    "167.99.12.45": {"country": "US", "isp": "DigitalOcean", "proxy": False, "hosting": True},
    "104.248.50.87": {"country": "NL", "isp": "DigitalOcean", "proxy": False, "hosting": True},
    "139.59.1.10": {"country": "IN", "isp": "DigitalOcean", "proxy": False, "hosting": True},
    "159.89.174.87": {"country": "IN", "isp": "DigitalOcean", "proxy": False, "hosting": True},
    "143.198.68.12": {"country": "US", "isp": "DigitalOcean", "proxy": False, "hosting": True},
    "41.58.100.20": {"country": "NG", "isp": "Residential broadband", "proxy": False, "hosting": False},
    "177.37.99.12": {"country": "BR", "isp": "Residential broadband", "proxy": False, "hosting": False},
    "36.110.12.3": {"country": "CN", "isp": "China Telecom", "proxy": False, "hosting": False},
    "8.8.8.8": {"country": "US", "isp": "Google LLC", "proxy": False, "hosting": True},
    "1.1.1.1": {"country": "AU", "isp": "Cloudflare, Inc", "proxy": False, "hosting": True},
    "140.82.112.3": {"country": "US", "isp": "GitHub, Inc.", "proxy": False, "hosting": True},
    "52.96.0.10": {"country": "US", "isp": "Microsoft Corporation", "proxy": False, "hosting": True},
    "142.250.72.14": {"country": "US", "isp": "Google LLC", "proxy": False, "hosting": True},
    "151.101.1.69": {"country": "US", "isp": "Fastly, Inc.", "proxy": False, "hosting": True},
}


_COMPANY_NETWORKS = [ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")]


def is_external(ip: str) -> bool:
    """True for addresses outside the company network (worth looking up)."""
    try:
        address = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return not address.is_loopback and not any(address in net for net in _COMPANY_NETWORKS)


def assess(ip: str, raw: dict[str, Any], source: str) -> dict[str, Any]:
    """Turn a raw lookup into a plain-language risk assessment."""
    if not ipaddress.ip_address(ip).is_global:
        raw = {"status": "fail", "message": "reserved range with no public owner"}
    if raw.get("status") != "success":
        return {
            "ip": ip, "found": False, "source": source, "risk": "unknown",
            "summary": f"No public record for {ip} ({raw.get('message') or 'no data'}).",
        }
    isp = str(raw.get("isp") or raw.get("org") or "unknown network")
    reasons = []
    risk = "low"
    if ip in KNOWN_C2:
        risk, reasons = "critical", ["listed as a malware command server"]
    elif ip in KNOWN_TOR_EXITS:
        risk, reasons = "high", ["Tor exit relay (hides the real sender)"]
    elif ip in KNOWN_SCANNERS:
        risk, reasons = "low", ["known internet-wide scanning service"]
    elif any(name in isp.lower() for name in TRUSTED_PROVIDERS):
        risk, reasons = "low", [f"belongs to {isp}, a major trusted provider"]
    else:
        if raw.get("proxy"):
            risk = "high"
            reasons.append("proxy or VPN exit")
        if raw.get("hosting"):
            risk = "high" if risk == "high" else "medium"
            reasons.append(f"rented cloud server at {isp}")
        if not reasons:
            reasons.append(f"home or office network at {isp}")
    return {
        "ip": ip, "found": True, "source": source, "risk": risk,
        "country": raw.get("countryCode") or raw.get("country") or "",
        "isp": isp, "proxy": bool(raw.get("proxy")), "hosting": bool(raw.get("hosting")),
        "summary": f"{ip} ({raw.get('countryCode') or raw.get('country') or '??'}): " + "; ".join(reasons) + ".",
    }


class IntelClient:
    def __init__(self, *, offline: bool = False, timeout: float = 8.0,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.offline = offline
        self.timeout = timeout
        self.transport = transport

    @staticmethod
    def offline_lookup(ip: str) -> dict[str, Any]:
        raw = OFFLINE_INTEL.get(ip)
        if raw is None:
            return assess(ip, {"status": "fail", "message": "no record"}, "offline sample data")
        return assess(ip, {"status": "success", "countryCode": raw["country"], **raw}, "offline sample data")

    async def lookup_many(self, ips: list[str]) -> dict[str, dict[str, Any]]:
        results: dict[str, dict[str, Any]] = {}
        if not ips:
            return results
        if not self.offline:
            try:
                async with httpx.AsyncClient(timeout=self.timeout, transport=self.transport) as client:
                    for start in range(0, len(ips), 100):
                        chunk = ips[start:start + 100]
                        response = await client.post(IP_API_BATCH_URL, params={"fields": IP_API_FIELDS},
                                                     json=chunk)
                        response.raise_for_status()
                        for ip, raw in zip(chunk, response.json(), strict=True):
                            results[ip] = assess(ip, raw, "ip-api.com (live)")
            except (httpx.HTTPError, ValueError):
                results.clear()
        for ip in ips:
            results.setdefault(ip, self.offline_lookup(ip))
        return results

"""Sample SIEM export used by the security triage playbook.

The sample is generated from a fixed seed, so every run sees the same ~400
alerts. The IP addresses are real public addresses (Tor exits, internet
scanners, cloud servers, big SaaS providers) so the Enricher's live lookups
return meaningful answers. 203.0.113.0/24 is a reserved documentation range:
public lookups return nothing for it, which is how the demo shows an agent
getting stuck.

Set GUARDIAN_ALERTS_FILE to a JSON list of alerts to triage your own export.
Run `python -m fetch_hack.guardian.alerts out.json` to save the sample.
"""

from __future__ import annotations

import json
import os
import random
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

Alert = dict[str, Any]

SAMPLE_DATASET = "sample"
SAMPLE_SIZE = 400

TOR_EXITS = ["185.220.101.4", "185.220.101.33", "185.220.102.8", "199.249.230.87", "171.25.193.25"]
SCANNERS = ["71.6.135.131", "66.240.205.34", "162.142.125.10", "89.248.165.52", "45.33.32.156"]
CLOUD_ATTACKERS = ["167.99.12.45", "104.248.50.87", "139.59.1.10", "159.89.174.87", "143.198.68.12"]
C2_SERVERS = ["5.188.10.176", "45.155.205.233"]
FOREIGN_LOGINS = ["41.58.100.20", "177.37.99.12", "36.110.12.3"]
CORP_VPN = ["203.0.113.10", "203.0.113.24"]
SAAS = ["8.8.8.8", "1.1.1.1", "140.82.112.3", "52.96.0.10", "142.250.72.14", "151.101.1.69"]
INTERNAL_SCANNER = "10.0.5.20"

USERS = ["alice.ng", "bob.ortiz", "carol.diaz", "dev.patel", "erin.walsh", "frank.liu", "grace.kim"]
SERVERS = ["srv-web-01", "srv-web-02", "srv-db-01", "srv-vpn-01", "srv-git-01"]
LAPTOPS = ["lt-alice", "lt-bob", "lt-carol", "lt-dev", "lt-erin", "lt-frank", "lt-grace"]

# rule, severity, weight, (ip pool or None), maker
RULES: list[tuple[str, str, int]] = [
    ("SSH brute force", "high", 70),
    ("Port scan detected", "medium", 60),
    ("Vulnerability scanner activity", "low", 55),
    ("DNS query to rare domain", "low", 45),
    ("Impossible travel login", "high", 30),
    ("Admin login outside business hours", "medium", 30),
    ("Phishing link clicked", "high", 35),
    ("Large outbound upload", "medium", 40),
    ("Malware beacon to known C2", "critical", 35),
]


def _alert(rng: random.Random, n: int, when: datetime, rule: str, severity: str) -> Alert:
    user = rng.choice(USERS)
    laptop = LAPTOPS[USERS.index(user)]
    alert: Alert = {
        "id": f"ALRT-{10000 + n}",
        "time": when.isoformat(timespec="seconds"),
        "rule": rule,
        "severity": severity,
        "src_ip": "",
        "dst_ip": "",
        "host": "",
        "user": "",
        "message": "",
    }
    match rule:
        case "SSH brute force":
            ip = rng.choice(TOR_EXITS + CLOUD_ATTACKERS)
            host = rng.choice(SERVERS[:3])
            tries = rng.randint(40, 900)
            alert.update(src_ip=ip, host=host, user=rng.choice(["root", "admin", "ubuntu"]),
                         message=f"{tries} failed SSH logins from {ip} to {host} in 10 minutes")
        case "Port scan detected":
            ip = rng.choice(SCANNERS + TOR_EXITS[:2])
            host = rng.choice(SERVERS)
            alert.update(src_ip=ip, host=host,
                         message=f"{ip} probed {rng.randint(200, 6000)} ports on {host}")
        case "Vulnerability scanner activity":
            host = rng.choice(SERVERS)
            alert.update(src_ip=INTERNAL_SCANNER, host=host,
                         message=f"Internal scanner {INTERNAL_SCANNER} ran weekly checks on {host}")
        case "DNS query to rare domain":
            resolver = rng.choice(SAAS[:2])
            domain = rng.choice(["cdn-metrics.io", "x7k2.top", "update-check.net", "telemetry.example.org"])
            alert.update(dst_ip=resolver, host=laptop, user=user,
                         message=f"{laptop} asked {resolver} for rare domain {domain}")
        case "Impossible travel login":
            ip = rng.choice(FOREIGN_LOGINS + CORP_VPN)
            alert.update(src_ip=ip, host="sso", user=user,
                         message=f"{user} signed in from {ip} 40 minutes after a login from San Jose")
        case "Admin login outside business hours":
            ip = rng.choice(CORP_VPN + ["10.0.8.15"])
            alert.update(src_ip=ip, host=rng.choice(SERVERS), user=f"{user}-admin",
                         message=f"{user}-admin logged in at 03:{rng.randint(10, 59)} from {ip}")
        case "Phishing link clicked":
            ip = rng.choice(CLOUD_ATTACKERS[:3])
            alert.update(dst_ip=ip, host=laptop, user=user,
                         message=f"{user} opened a link hosted on {ip} from a suspicious email")
        case "Large outbound upload":
            ip = rng.choice(["142.250.72.14", "140.82.112.3", "159.89.174.87", "143.198.68.12"])
            size = rng.randint(400, 9000)
            alert.update(dst_ip=ip, host=laptop, user=user,
                         message=f"{laptop} uploaded {size} MB to {ip}")
        case "Malware beacon to known C2":
            ip = rng.choice(C2_SERVERS)
            host = rng.choice(LAPTOPS[:3])
            alert.update(dst_ip=ip, host=host,
                         message=f"{host} contacted {ip} every 60 seconds over HTTPS")
    return alert


def generate_sample_alerts(count: int = SAMPLE_SIZE, seed: int = 1806) -> list[Alert]:
    rng = random.Random(seed)
    start = datetime(2026, 12, 4, 0, 0, tzinfo=timezone.utc)
    names = [r[0] for r in RULES]
    weights = [r[2] for r in RULES]
    severity = {r[0]: r[1] for r in RULES}
    alerts = []
    for n in range(count):
        rule = rng.choices(names, weights)[0]
        when = start + timedelta(seconds=rng.randint(0, 86_399))
        alerts.append(_alert(rng, n, when, rule, severity[rule]))
    alerts.sort(key=lambda a: a["time"])
    return alerts


def load_alerts(dataset: str = SAMPLE_DATASET) -> list[Alert]:
    if dataset == SAMPLE_DATASET:
        path = os.environ.get("GUARDIAN_ALERTS_FILE", "").strip()
        if not path:
            return generate_sample_alerts()
        dataset = path
    data = json.loads(Path(dataset).read_text())
    if not isinstance(data, list):
        raise ValueError("The alerts file must contain a JSON list of alerts.")
    return data


if __name__ == "__main__":
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "sample_siem_alerts.json")
    out.write_text(json.dumps(generate_sample_alerts(), indent=2))
    print(f"Wrote {SAMPLE_SIZE} alerts to {out}")

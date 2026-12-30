"""Render server credentials and trunk-scoped SIP routes for LiveKit CLI."""

import argparse
import ipaddress
import json
import os
import re
import tempfile
from pathlib import Path

import yaml

E164 = re.compile(r"\+[1-9][0-9]{7,14}")


def render(directory, key, secret, number, cidrs, trunk_id):
    if not E164.fullmatch(number) or not cidrs:
        raise ValueError("A dialable E.164 DID and carrier CIDRs are required")
    if len(secret) < 32 or not key:
        raise ValueError(
            "Set a LiveKit API key and secret of at least 32 characters for the secret"
        )
    networks = [ipaddress.ip_network(c.strip()) for c in cidrs]
    if any(n.prefixlen == 0 for n in networks):
        raise ValueError("Restrict the trunk to carrier addresses")
    if trunk_id and not re.fullmatch(r"ST_[A-Za-z0-9]+", trunk_id):
        raise ValueError("Use the trunk ID returned by LiveKit")
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    payloads = {
        "keys.yaml": yaml.safe_dump({key: secret}),
        "sip.yaml": yaml.safe_dump(
            {
                "api_key": key,
                "api_secret": secret,
                "ws_url": "ws://127.0.0.1:7880",
                "redis": {"address": "127.0.0.1:6379"},
                "sip_port": 5060,
                "rtp_port": "10000-10100",
                "use_external_ip": True,
            }
        ),
        "inbound.json": json.dumps(
            {
                "trunk": {
                    "name": "twin-inbound",
                    "numbers": [number],
                    "allowed_addresses": [str(n) for n in networks],
                }
            },
            indent=2,
        ),
    }
    if trunk_id:
        payloads["dispatch.json"] = json.dumps(
            {
                "dispatch_rule": {
                    "name": "twin-per-caller",
                    "trunk_ids": [trunk_id],
                    "rule": {"dispatchRuleIndividual": {"roomPrefix": "twin-"}},
                    "roomConfig": {"agents": [{"agentName": "twin-voice"}]},
                }
            },
            indent=2,
        )
    # Older dispatch files must never be applied to a newly rendered trunk by accident.
    elif (directory / "dispatch.json").exists():
        raise ValueError(
            "Use a fresh output directory or specify the intended trunk ID"
        )
    for name, body in payloads.items():
        with tempfile.NamedTemporaryFile("w", dir=directory, delete=False) as f:
            f.write(body + "\n")
        os.replace(f.name, directory / name)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--directory", type=Path, default=Path("infra/generated"))
    p.add_argument("--number", required=True)
    p.add_argument("--carrier-cidr", action="append", required=True)
    p.add_argument("--trunk-id")
    a = p.parse_args()
    render(
        a.directory,
        os.environ["LIVEKIT_API_KEY"],
        os.environ["LIVEKIT_API_SECRET"],
        a.number,
        a.carrier_cidr,
        a.trunk_id,
    )

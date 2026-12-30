"""Answer one private SIP call and publish a test tone without a carrier or voice account."""

import asyncio
import json
import secrets
import subprocess
import tempfile
from pathlib import Path

import httpx
import yaml
from google.protobuf.json_format import ParseDict
from livekit import api

from integrations.routes import render

ROOT = Path(__file__).resolve().parents[1]
MEDIA = ROOT / "tests/media"


def docker(*args, **kwargs):
    return subprocess.run(["docker", *args], check=True, text=True, **kwargs)


async def exercise(url, key, secret, directory, project):
    for _ in range(60):
        try:
            if (await asyncio.to_thread(httpx.get, url, timeout=1)).is_success:
                break
        except httpx.HTTPError:
            pass
        await asyncio.sleep(0.5)
    network = project + "_default"
    subnet = docker(
        "network",
        "inspect",
        network,
        "--format",
        "{{(index .IPAM.Config 0).Subnet}}",
        capture_output=True,
    ).stdout.strip()
    number = "+12025550100"
    render(directory, key, secret, number, [subnet], None)
    async with api.LiveKitAPI(url, key, secret) as client:
        req = ParseDict(
            json.loads((directory / "inbound.json").read_text()),
            api.CreateSIPInboundTrunkRequest(),
        )
        inbound = await client.sip.create_inbound_trunk(req)
        render(directory, key, secret, number, [subnet], inbound.sip_trunk_id)
        req = ParseDict(
            json.loads((directory / "dispatch.json").read_text()),
            api.CreateSIPDispatchRuleRequest(),
        )
        rule = await client.sip.create_dispatch_rule(req)
        assert (
            list(rule.trunk_ids) == [inbound.sip_trunk_id]
            and rule.room_config.agents[0].agent_name == "twin-voice"
        )
        outbound = await client.sip.create_outbound_trunk(
            api.CreateSIPOutboundTrunkRequest(
                trunk=api.SIPOutboundTrunkInfo(
                    name="private loopback", address="sip", numbers=["+12025550101"]
                )
            )
        )
        await asyncio.sleep(
            3
        )  # Allow the SIP service to register its first capacity report.
        dial = asyncio.create_task(
            client.sip.create_sip_participant(
                api.CreateSIPParticipantRequest(
                    sip_trunk_id=outbound.sip_trunk_id,
                    sip_call_to=number,
                    room_name="internal-origin",
                    participant_identity="origin",
                    wait_until_answered=True,
                )
            )
        )
        try:
            async with asyncio.timeout(25):
                while True:
                    rooms = (await client.room.list_rooms(api.ListRoomsRequest())).rooms
                    dest = next(
                        (r.name for r in rooms if r.name.startswith("twin-")), None
                    )
                    if dest:
                        break
                    if dial.done():
                        dial.result()
                    await asyncio.sleep(0.1)
            token = (
                api.AccessToken(key, secret)
                .with_identity("media-check")
                .with_grants(api.VideoGrants(room=dest, room_join=True))
                .to_jwt()
            )
            token_path = directory / "media-token"
            token_path.write_text(token)
            # This media client has only an internal Docker network and talks to the test edge.
            unsets = [
                item
                for k in (
                    "HTTP_PROXY",
                    "HTTPS_PROXY",
                    "ALL_PROXY",
                    "http_proxy",
                    "https_proxy",
                    "all_proxy",
                )
                for item in ("-u", k)
            ]
            media = asyncio.create_task(
                asyncio.to_thread(
                    docker,
                    "run",
                    "--rm",
                    "--network",
                    network,
                    "-v",
                    str(MEDIA) + ":/test:ro",
                    "-v",
                    str(token_path) + ":/run/twin-test-token:ro",
                    "--workdir",
                    "/test",
                    "node:24-bookworm-slim",
                    "env",
                    *unsets,
                    "node",
                    "publish.mjs",
                    timeout=45,
                )
            )
            try:
                peer = await asyncio.wait_for(dial, 40)
                assert peer.participant_identity == "origin"
                await media
            finally:
                await asyncio.gather(media, return_exceptions=True)
            print(
                "Private SIP answered. The inbound dispatch room accepted the WebRTC test track."
            )
        finally:
            dial.cancel()
            await asyncio.gather(dial, return_exceptions=True)


def main():
    if not (MEDIA / "node_modules/@livekit/rtc-node").exists():
        raise SystemExit("Run npm ci --prefix tests/media first")
    project = "twincheck" + secrets.token_hex(4)
    key = "fixture"
    secret = secrets.token_hex(32)
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        # Service configs are derived from the deployed files; substitute private DNS and ephemeral test keys.
        render(folder, key, secret, "+12025550100", ["192.0.2.1/32"], None)
        edge = yaml.safe_load((ROOT / "livekit.yaml").read_text())
        edge["redis"]["address"] = "redis:6379"
        edge["rtc"]["use_external_ip"] = False
        (folder / "edge.yaml").write_text(yaml.safe_dump(edge))
        sip = yaml.safe_load((folder / "sip.yaml").read_text())
        sip.update(ws_url="ws://edge:7880", use_external_ip=False)
        sip["redis"]["address"] = "redis:6379"
        (folder / "test-sip.yaml").write_text(yaml.safe_dump(sip))
        images = yaml.safe_load((ROOT / "infra/compose.yaml").read_text())["services"]
        services = {
            "redis": {"image": images["redis"]["image"]},
            "edge": {
                "image": images["livekit"]["image"],
                "command": ["--config", "/config.yaml"],
                "volumes": [
                    str(folder / "edge.yaml") + ":/config.yaml:ro",
                    str(folder / "keys.yaml") + ":/run/twin/keys.yaml:ro",
                ],
                "networks": ["default", "management"],
                "ports": ["127.0.0.1::7880"],
            },
            "sip": {
                "image": images["sip"]["image"],
                "command": ["--config", "/config.yaml"],
                "volumes": [str(folder / "test-sip.yaml") + ":/config.yaml:ro"],
            },
        }
        for svc in services.values():
            svc["environment"] = {
                "NO_PROXY": "localhost,127.0.0.1,edge,sip,redis",
                "no_proxy": "localhost,127.0.0.1,edge,sip,redis",
            }
        config = folder / "compose.yaml"
        config.write_text(
            yaml.safe_dump(
                {
                    "services": services,
                    "networks": {"default": {"internal": True}, "management": {}},
                }
            )
        )
        compose = ["compose", "-p", project, "-f", str(config)]
        try:
            docker(*compose, "up", "-d")
            host = docker(
                *compose, "port", "edge", "7880", capture_output=True
            ).stdout.strip()
            asyncio.run(exercise("http://" + host, key, secret, folder, project))
        finally:
            docker(*compose, "down")


if __name__ == "__main__":
    main()

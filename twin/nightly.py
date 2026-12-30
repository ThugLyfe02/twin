"""Run yesterday's review at the configured UTC hour, with restart recovery."""

import asyncio
from datetime import UTC, datetime, timedelta

from .analysis import arena


async def watch(vault, hour=2):
    while True:
        current = datetime.now(UTC)
        last_run = current.replace(hour=hour, minute=0, second=0, microsecond=0)
        if current < last_run:
            last_run -= timedelta(days=1)
        day = (last_run.date() - timedelta(days=1)).isoformat()
        marker = "nightly:" + day
        if not vault.job(marker):
            report = await asyncio.to_thread(arena, vault, day)
            vault.job(marker, {"reviewed": report["built_at"]})
        await asyncio.sleep(
            min(60, max(1, (last_run + timedelta(days=1) - current).total_seconds()))
        )

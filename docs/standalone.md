# Running aiodollin without Home Assistant

Use one account owner. Stop the integration before running another client against
the same account. Signing in can displace an existing session, including the phone.
The managed connection is opt-in. HA keeps its own scheduler and cooperative mode.

Use Python 3.12+ and install the client dependencies in a virtual environment.
From the repository root, save the example as `watch.py` and provide credentials
through your application's normal secret store.

```bash
python -m pip install httpx cryptography
PYTHONPATH=custom_components/holabrain python watch.py
```

```python
import asyncio
import os

import httpx
from aiodollin import DollinClient, InMemoryTokenStore


async def main():
    async with httpx.AsyncClient() as http:
        client = DollinClient.create(
            http, InMemoryTokenStore(), region="eu", country="RU",
            account=os.environ["HOLABRAIN_ACCOUNT"],
            password=os.environ["HOLABRAIN_PASSWORD"],
        )
        async with client.connect(poll_interval=60) as connection:
            devices = {d.thing_code: d for d in connection.devices}
            async for event in connection.events():
                print(devices[event.thing_code].model, event.source,
                      event.online, event.fields.get("power"))


asyncio.run(main())
```

On entry the client loads the inventory and requests the state of each appliance.
A failed individual read can recover on a later update. A missing inventory or
authentication failure is reported to the caller. Reopen the context to rediscover
appliances. The caller owns the injected HTTP client.

Each event contains the merged snapshot for one appliance. The stream has one
consumer and buffers 256 snapshots. A slow reader loses the oldest snapshots.
Check `connection.diagnostics()` for `dropped`, `poll_errors`, `renew_errors` and
the `sse` counters, state and last disconnect reason. Exit the context to cancel
and join both background tasks.

Set `poll_interval=None` to keep the initial reads and automatic token renewal
without periodic status queries. The SSE client reconnects after 30 seconds,
resumes with its in-memory cursor and acknowledges accepted events. The server
does not guarantee replay. Only verified EU accounts support SSE. Without SSE
the client continues polling, or ends the iterator after the initial snapshots
if polling is disabled. Authentication errors during maintenance reach the event
consumer. Do not start a second `client.sse.async_run()` on the same client.

"""One cancellable WebSocket per explicitly enabled PC Stream session.

Use DingTalk SDK event dispatch and ACK generation. Keep I/O asynchronous and
bounded so a gateway reconnect cannot block the local dashboard or its shutdown.
https://opensource.dingtalk.com/developerpedia/docs/learn/stream/protocol/
"""

import asyncio
import json
import time
from urllib.parse import quote_plus

import dingtalk_stream as ding
import httpx
import websockets

WSS = "wss://wss-open-connection.dingtalk.com"


def connection_url(response):
    endpoint, ticket = response.get("endpoint"), response.get("ticket")
    if (
        endpoint not in (WSS + "/connect", WSS + ":443/connect")
        or not isinstance(ticket, str)
        or not ticket
    ):
        raise ValueError("unexpected Stream gateway")
    return endpoint + "?ticket=" + quote_plus(ticket)


async def connect_url(client):
    async with httpx.AsyncClient(trust_env=False, timeout=8, follow_redirects=False) as gateway:
        response = await gateway.post(
            ding.DingTalkStreamClient.OPEN_CONNECTION_API,
            json={
                "clientId": client.credential.client_id,
                "clientSecret": client.credential.client_secret,
                "subscriptions": [{"topic": ding.ChatbotMessage.TOPIC, "type": "CALLBACK"}],
                "ua": "keepwork-cloudops-pc/1.0",
            },
        )
        response.raise_for_status()
        return connection_url(response.json())


async def listen(client, state, register=connect_url, connect=websockets.connect):
    client.pre_start()
    delay = 3
    while True:
        try:
            state["mode"] = "connecting"
            async with asyncio.timeout(12):
                url = await register(client)
            async with connect(
                url,
                proxy=None,
                open_timeout=10,
                close_timeout=3,
                ping_interval=30,
                ping_timeout=15,
                max_size=1024 * 1024,
            ) as ws:
                client.websocket = ws
                state.update(mode="subscribed", connected_at=int(time.time()))
                delay = 3
                async for frame in ws:
                    result = await client.route_message(json.loads(frame))
                    if result == client.TAG_DISCONNECT:
                        break
        except asyncio.CancelledError:
            raise
        except Exception:
            # Errors can carry the session ticket or enterprise data. Never retain their text.
            state["failures"] += 1
        finally:
            client.websocket = None
            state["mode"] = "stopped"
        await asyncio.sleep(delay)
        delay = min(60, delay * 2)

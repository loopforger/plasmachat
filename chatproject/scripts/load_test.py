"""Async WebSocket load-test script (N concurrent clients, avg & p95 latency).

Usage example:
    python scripts/load_test.py --base-url http://127.0.0.1:8000 --clients 15 --messages 5
"""
import argparse
import asyncio
from dataclasses import dataclass, field
import http.cookiejar
import json
import math
import statistics
import time
import urllib.error
import urllib.parse
import urllib.request
from urllib.parse import urlparse

import websockets


@dataclass
class ClientResult:
    latencies_ms: list[float] = field(default_factory=list)
    errors: int = 0


def _http_session_setup(base_url: str, username: str, password: str, room_name: str) -> tuple[str, int]:
    """Synchronously register/login via Django session auth and join the target room."""
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))

    def get_cookie(name: str) -> str:
        for c in jar:
            if c.name == name:
                return c.value
        return ""

    def post_form(path: str, payload: dict[str, str]) -> tuple[int, str]:
        data = urllib.parse.urlencode(payload).encode()
        req = urllib.request.Request(
            f"{base_url}{path}",
            data=data,
            headers={"Referer": f"{base_url}{path}"},
            method="POST",
        )
        with opener.open(req, timeout=15) as resp:
            return resp.status, resp.geturl()

    # 1. Fetch CSRF cookie and attempt login; register if user doesn't exist yet.
    opener.open(f"{base_url}/accounts/login/", timeout=15).read()
    csrf = get_cookie("csrftoken")
    _, final_url = post_form(
        "/accounts/login/",
        {"username": username, "password": password, "csrfmiddlewaretoken": csrf},
    )

    if "/accounts/login/" in final_url:
        opener.open(f"{base_url}/accounts/register/", timeout=15).read()
        csrf = get_cookie("csrftoken")
        post_form(
            "/accounts/register/",
            {
                "full_name": f"Load User {username}",
                "username": username,
                "email": "",
                "password1": password,
                "password2": password,
                "csrfmiddlewaretoken": csrf,
            },
        )

    session_id = get_cookie("sessionid")
    csrf = get_cookie("csrftoken")
    if not session_id:
        raise RuntimeError(f"Failed to authenticate load-test user '{username}'.")

    # 2. Find or create the public load-test room, then ensure membership.
    rooms_req = urllib.request.Request(f"{base_url}/api/rooms/", method="GET")
    with opener.open(rooms_req, timeout=15) as resp:
        rooms = json.loads(resp.read().decode())

    room = next((r for r in rooms if not r["is_private"] and r["name"] == room_name), None)
    if room is None:
        create_req = urllib.request.Request(
            f"{base_url}/api/rooms/",
            data=json.dumps({"name": room_name}).encode(),
            headers={
                "Content-Type": "application/json",
                "X-CSRFToken": csrf,
                "Referer": base_url,
            },
            method="POST",
        )
        try:
            with opener.open(create_req, timeout=15) as resp:
                room = json.loads(resp.read().decode())
        except urllib.error.HTTPError:
            # Another concurrent client may have created the room first; re-fetch list.
            with opener.open(f"{base_url}/api/rooms/", timeout=15) as resp:
                rooms = json.loads(resp.read().decode())
            room = next((r for r in rooms if not r["is_private"] and r["name"] == room_name), None)

    if room is None:
        raise RuntimeError(f"Could not find or create room '{room_name}'.")

    if not room["is_member"]:
        join_req = urllib.request.Request(
            f"{base_url}/api/rooms/{room['id']}/join/",
            data=b"{}",
            headers={
                "Content-Type": "application/json",
                "X-CSRFToken": csrf,
                "Referer": base_url,
            },
            method="POST",
        )
        opener.open(join_req, timeout=15).read()

    return session_id, int(room["id"])


async def _run_client(
    client_idx: int,
    base_url: str,
    ws_url: str,
    room_id: int,
    session_id: str,
    messages_count: int,
    ready_event: asyncio.Event,
    connected_counter: list[int],
    total_clients: int,
) -> ClientResult:
    result = ClientResult()
    parsed = urlparse(base_url)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    headers = {"Cookie": f"sessionid={session_id}", "Origin": origin}

    try:
        async with websockets.connect(ws_url, additional_headers=headers, open_timeout=15) as ws:
            connected_counter[0] += 1
            if connected_counter[0] >= total_clients:
                ready_event.set()
            await ready_event.wait()

            pending: dict[str, float] = {}

            async def sender():
                for seq in range(messages_count):
                    tag = f"lt:{client_idx}:{seq}"
                    pending[tag] = time.perf_counter()
                    await ws.send(
                        json.dumps(
                            {
                                "type": "chat.message",
                                "room_id": room_id,
                                "content": tag,
                            }
                        )
                    )
                    # Small stagger stays under the 10 msgs / 10s per-user rate limit.
                    await asyncio.sleep(0.15)

            async def receiver():
                deadline = time.perf_counter() + max(15.0, messages_count * 1.5)
                while len(result.latencies_ms) < messages_count and time.perf_counter() < deadline:
                    remaining = max(0.1, deadline - time.perf_counter())
                    try:
                        raw = await asyncio.wait_for(ws.recv(), timeout=remaining)
                    except asyncio.TimeoutError:
                        break
                    data = json.loads(raw)
                    if data.get("type") == "chat.message":
                        tag = data.get("message", {}).get("content", "")
                        sent_at = pending.pop(tag, None)
                        if sent_at is not None:
                            result.latencies_ms.append((time.perf_counter() - sent_at) * 1000.0)
                    elif data.get("type") == "error":
                        result.errors += 1

            await asyncio.gather(sender(), receiver())
    except Exception as exc:
        print(f"[client-{client_idx}] error: {exc}")
        result.errors += 1
        connected_counter[0] += 1
        if connected_counter[0] >= total_clients:
            ready_event.set()

    return result


async def run_load_test(base_url: str, clients: int, messages: int, room_name: str):
    base_url = base_url.rstrip("/")
    parsed = urlparse(base_url)
    ws_scheme = "wss" if parsed.scheme == "https" else "ws"
    ws_url = f"{ws_scheme}://{parsed.netloc}/ws/chat/"

    print(f"Preparing {clients} user sessions against {base_url}...")
    setup_sem = asyncio.Semaphore(4)

    async def setup_one(idx: int):
        async with setup_sem:
            return await asyncio.to_thread(
                _http_session_setup,
                base_url,
                f"loaduser_{idx}",
                "LoadTestPass123!",
                room_name,
            )

    sessions = await asyncio.gather(*[setup_one(i) for i in range(clients)])

    ready_event = asyncio.Event()
    connected_counter = [0]
    t_start = time.perf_counter()

    results = await asyncio.gather(
        *[
            _run_client(
                i,
                base_url,
                ws_url,
                room_id,
                session_id,
                messages,
                ready_event,
                connected_counter,
                clients,
            )
            for i, (session_id, room_id) in enumerate(sessions)
        ]
    )
    elapsed = time.perf_counter() - t_start

    all_latencies = [lat for r in results for lat in r.latencies_ms]
    total_errors = sum(r.errors for r in results)
    expected = clients * messages

    print("\n--- Load Test Summary ---")
    print(f"Target URL       : {ws_url}")
    print(f"Concurrent users : {clients}")
    print(f"Messages/client  : {messages} (total expected: {expected})")
    print(f"Acked messages   : {len(all_latencies)}")
    print(f"Errors           : {total_errors}")
    print(f"Total duration   : {elapsed:.2f}s")

    if all_latencies:
        sorted_lat = sorted(all_latencies)
        p95_idx = min(len(sorted_lat) - 1, math.ceil(0.95 * len(sorted_lat)) - 1)
        print(f"Avg latency      : {statistics.mean(sorted_lat):.2f} ms")
        print(f"Median (p50)     : {statistics.median(sorted_lat):.2f} ms")
        print(f"p95 latency      : {sorted_lat[p95_idx]:.2f} ms")
        print(f"Max latency      : {sorted_lat[-1]:.2f} ms")
        print(f"Throughput       : {len(all_latencies) / elapsed:.2f} msg/s")


def main():
    parser = argparse.ArgumentParser(description="WebSocket chat load test")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000", help="Server HTTP(S) base URL")
    parser.add_argument("--clients", type=int, default=10, help="Number of concurrent WebSocket clients")
    parser.add_argument("--messages", type=int, default=5, help="Messages sent per client")
    parser.add_argument("--room", default="load-test-room", help="Public room name to join")
    args = parser.parse_args()

    asyncio.run(run_load_test(args.base_url, args.clients, args.messages, args.room))


if __name__ == "__main__":
    main()

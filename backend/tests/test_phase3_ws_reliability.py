import time
import pytest
from starlette.websockets import WebSocketState

from app.core.websocket_manager import ConnectionManager


class _FakeWs:
    def __init__(self, *, disconnected: bool = False, fail_send: bool = False):
        self.accepted = False
        self.closed_codes = []
        self.sent = []
        self.fail_send = fail_send
        self.client_state = WebSocketState.DISCONNECTED if disconnected else WebSocketState.CONNECTED
        self.application_state = WebSocketState.DISCONNECTED if disconnected else WebSocketState.CONNECTED

    async def accept(self, subprotocol=None):
        self.accepted = True

    async def close(self, code: int = 1000, reason: str = ""):
        self.closed_codes.append((code, reason))
        self.client_state = WebSocketState.DISCONNECTED
        self.application_state = WebSocketState.DISCONNECTED

    async def send_text(self, data: str):
        if self.fail_send:
            raise RuntimeError("broken pipe")
        self.sent.append(data)


@pytest.mark.asyncio
async def test_duplicate_connection_replaced_for_same_user_and_channel():
    mgr = ConnectionManager()
    ws1 = _FakeWs()
    ws2 = _FakeWs()
    ws_other = _FakeWs()

    await mgr.connect(ws1, "slots_5", user_id=101, role="user")
    await mgr.connect(ws_other, "slots_5", user_id=202, role="user")
    await mgr.connect(ws2, "slots_5", user_id=101, role="user")

    assert ws1.closed_codes == [(1000, "Replaced by newer connection")]
    assert ws2 in mgr.active_connections["slots_5"]
    assert ws_other in mgr.active_connections["slots_5"]
    assert ws1 not in mgr.active_connections["slots_5"]
    assert len(mgr.active_connections["slots_5"]) == 2


@pytest.mark.asyncio
async def test_cleanup_stale_and_expired_connections():
    mgr = ConnectionManager()
    now = time.time()
    ws_valid = _FakeWs()
    ws_expired = _FakeWs()
    ws_disconnected = _FakeWs(disconnected=True)

    await mgr.connect(ws_valid, "booking_updates", user_id=1, exp=now + 600)
    await mgr.connect(ws_expired, "booking_updates", user_id=2, exp=now - 10)
    await mgr.connect(ws_disconnected, "slots_1", user_id=3, exp=now + 600)

    removed = await mgr.cleanup_stale_connections(now_ts=now)
    assert removed == 2
    assert ws_expired.closed_codes == [(1008, "Token expired")]
    assert mgr.active_connections.get("booking_updates") == [ws_valid]
    assert "slots_1" not in mgr.active_connections


@pytest.mark.asyncio
async def test_broadcast_removes_dead_sockets_without_breaking_live_ones():
    mgr = ConnectionManager()
    ws_dead = _FakeWs(fail_send=True)
    ws_live = _FakeWs()

    await mgr.connect(ws_dead, "slots_9", user_id=1)
    await mgr.connect(ws_live, "slots_9", user_id=2)

    await mgr.broadcast("slots_9", {"type": "slot_booked", "slot_id": 12})
    assert len(ws_live.sent) == 1
    assert mgr.active_connections["slots_9"] == [ws_live]


@pytest.mark.asyncio
async def test_disconnect_user_closes_all_user_channels_only():
    mgr = ConnectionManager()
    ws_u1_a = _FakeWs()
    ws_u1_b = _FakeWs()
    ws_u2 = _FakeWs()

    await mgr.connect(ws_u1_a, "slots_1", user_id=1)
    await mgr.connect(ws_u1_b, "booking_updates", user_id=1)
    await mgr.connect(ws_u2, "booking_updates", user_id=2)

    await mgr.disconnect_user(1, code=1008, reason="Logged out")
    assert ws_u1_a.closed_codes == [(1008, "Logged out")]
    assert ws_u1_b.closed_codes == [(1008, "Logged out")]
    assert ws_u2.closed_codes == []
    assert "slots_1" not in mgr.active_connections
    assert mgr.active_connections["booking_updates"] == [ws_u2]

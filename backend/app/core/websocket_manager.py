import json
import time
from typing import Dict, Iterable, List, Optional, Set
from fastapi import WebSocket
from starlette.websockets import WebSocketState


class ConnectionManager:
    def __init__(self):
        # Map channels (e.g. 'scoreboard', 'slots_1', 'chat_1') to lists of WebSockets
        self.active_connections: Dict[str, List[WebSocket]] = {}
        self.connection_meta: Dict[WebSocket, dict] = {}

    async def connect(
        self,
        websocket: WebSocket,
        channel: str,
        *,
        user_id: Optional[int] = None,
        role: Optional[str] = None,
        owner_status: Optional[str] = None,
        exp: Optional[float] = None,
        owned_turf_ids: Optional[Iterable[int]] = None,
        handles: Optional[Iterable[str]] = None,
        subprotocol: Optional[str] = None,
    ):
        if subprotocol:
            await websocket.accept(subprotocol=subprotocol)
        else:
            await websocket.accept()
        if channel not in self.active_connections:
            self.active_connections[channel] = []
        if user_id is not None:
            existing_same_user = [
                old_ws
                for old_ws in list(self.active_connections[channel])
                if self.connection_meta.get(old_ws, {}).get("user_id") == user_id
            ]
            for old_ws in existing_same_user:
                try:
                    await old_ws.close(code=1000, reason="Replaced by newer connection")
                except Exception:
                    pass
                self.disconnect(old_ws, channel)
            if channel not in self.active_connections:
                self.active_connections[channel] = []
        self.active_connections[channel].append(websocket)
        self.connection_meta[websocket] = {
            "channel": channel,
            "user_id": user_id,
            "role": (role or "").strip().lower(),
            "owner_status": (owner_status or "").strip().lower(),
            "exp": exp,
            "owned_turf_ids": set(owned_turf_ids or ()),
            "handles": set(handles or ()),
        }

    def disconnect(self, websocket: WebSocket, channel: str):
        self.connection_meta.pop(websocket, None)
        if channel in self.active_connections:
            if websocket in self.active_connections[channel]:
                self.active_connections[channel].remove(websocket)
            if not self.active_connections[channel]:
                del self.active_connections[channel]

    def update_connection_auth(
        self,
        websocket: WebSocket,
        *,
        role: Optional[str] = None,
        owner_status: Optional[str] = None,
        owned_turf_ids: Optional[Iterable[int]] = None,
    ):
        meta = self.connection_meta.get(websocket)
        if not meta:
            return
        if role is not None:
            meta["role"] = role.strip().lower()
        if owner_status is not None:
            meta["owner_status"] = owner_status.strip().lower()
        if owned_turf_ids is not None:
            meta["owned_turf_ids"] = set(owned_turf_ids)

    async def disconnect_user(
        self,
        user_id: int,
        code: int = 1008,
        reason: str = "Session revoked",
    ):
        targets: list[tuple[WebSocket, str]] = [
            (ws, meta.get("channel", ""))
            for ws, meta in list(self.connection_meta.items())
            if meta.get("user_id") == user_id
        ]
        for ws, channel in targets:
            try:
                await ws.close(code=code, reason=reason)
            except Exception:
                pass
            self.disconnect(ws, channel)

    async def _send_to_sockets(self, channel: str, sockets: List[WebSocket], message: dict):
        if not sockets:
            return
        data = json.dumps(message)
        dead_connections: List[WebSocket] = []
        for connection in sockets:
            try:
                await connection.send_text(data)
            except Exception:
                dead_connections.append(connection)
        for dead in dead_connections:
            self.disconnect(dead, channel)

    async def cleanup_stale_connections(self, now_ts: Optional[float] = None) -> int:
        """Close and remove disconnected or JWT-expired WebSocket connections."""
        now = time.time() if now_ts is None else now_ts
        stale: list[tuple[WebSocket, str, bool]] = []
        for ws, meta in list(self.connection_meta.items()):
            channel = meta.get("channel", "")
            exp = meta.get("exp")
            is_expired = False
            if exp is not None:
                try:
                    is_expired = now >= float(exp)
                except (TypeError, ValueError):
                    is_expired = True
            is_disconnected = (
                getattr(ws, "client_state", None) == WebSocketState.DISCONNECTED
                or getattr(ws, "application_state", None) == WebSocketState.DISCONNECTED
            )
            if is_expired or is_disconnected:
                stale.append((ws, channel, is_expired))

        for ws, channel, is_expired in stale:
            if is_expired:
                try:
                    await ws.close(code=1008, reason="Token expired")
                except Exception:
                    pass
            self.disconnect(ws, channel)
        return len(stale)

    async def broadcast(self, channel: str, message: dict):
        if channel in self.active_connections:
            await self._send_to_sockets(
                channel,
                list(self.active_connections[channel]),
                message,
            )

    async def broadcast_to_users(
        self,
        channel: str,
        user_ids: Iterable[int],
        message: dict,
    ):
        allowed_ids: Set[int] = {int(uid) for uid in user_ids if uid is not None}
        if not allowed_ids or channel not in self.active_connections:
            return
        targets = [
            ws
            for ws in list(self.active_connections[channel])
            if self.connection_meta.get(ws, {}).get("user_id") in allowed_ids
        ]
        await self._send_to_sockets(channel, targets, message)

    async def send_to_user(self, user_id: int, message: dict):
        await self.broadcast(f"user_{user_id}", message)

    async def broadcast_booking_request_for_turf(
        self,
        turf_id: Optional[int],
        owner_id: Optional[int],
        message: dict,
    ):
        channel = "booking_requests"
        if channel not in self.active_connections:
            return
        targets: List[WebSocket] = []
        for ws in list(self.active_connections[channel]):
            meta = self.connection_meta.get(ws, {})
            role = meta.get("role")
            if role == "admin":
                targets.append(ws)
                continue
            if role == "owner" and meta.get("owner_status") == "approved":
                uid = meta.get("user_id")
                owned = meta.get("owned_turf_ids", set())
                if (owner_id is not None and uid == owner_id) or (
                    turf_id is not None and turf_id in owned
                ):
                    targets.append(ws)
        await self._send_to_sockets(channel, targets, message)

    async def broadcast_booking_update(
        self,
        message: dict,
        *,
        target_user_ids: Optional[Iterable[int]] = None,
        owner_id: Optional[int] = None,
        turf_id: Optional[int] = None,
        public: bool = False,
    ):
        channel = "booking_updates"
        if channel not in self.active_connections:
            return
        if public:
            await self.broadcast(channel, message)
            return
        allowed_users: Set[int] = {int(uid) for uid in (target_user_ids or ()) if uid is not None}
        targets: List[WebSocket] = []
        for ws in list(self.active_connections[channel]):
            meta = self.connection_meta.get(ws, {})
            role = meta.get("role")
            uid = meta.get("user_id")
            if role == "admin":
                targets.append(ws)
                continue
            if uid is not None and uid in allowed_users:
                targets.append(ws)
                continue
            if owner_id is not None and uid == owner_id:
                targets.append(ws)
                continue
            if (
                turf_id is not None
                and role == "owner"
                and meta.get("owner_status") == "approved"
                and turf_id in meta.get("owned_turf_ids", set())
            ):
                targets.append(ws)
        await self._send_to_sockets(channel, targets, message)


ws_manager = ConnectionManager()

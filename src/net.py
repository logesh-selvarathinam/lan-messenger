"""
LAN Messenger - network layer (no server needed).

How it works (same idea as IP Messenger):
  * UDP broadcast on port 45454  -> find who is online ("hello" / "bye")
  * TCP on port 45455            -> deliver text messages and images directly
                                    to the other device, with an "OK" receipt

Everything runs on asyncio, inside the same event loop as the Flet UI,
so the UI can be updated safely from the callbacks.
"""

import asyncio
import json
import socket
import struct
import time
import uuid

APP_TAG = "lanmsg"
PROTO_VERSION = 1
UDP_PORT = 45454
TCP_PORT = 45455
HELLO_EVERY = 5          # seconds between "I'm here" broadcasts
OFFLINE_AFTER = 16       # seconds without hello -> peer is offline
MAX_FILE_BYTES = 25 * 1024 * 1024
CONNECT_TIMEOUT = 5


def local_ip() -> str:
    """Best guess of this device's Wi-Fi IP (no packet is actually sent)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def broadcast_targets() -> list[str]:
    """255.255.255.255 plus the /24 broadcast of our Wi-Fi IP.
    The directed one helps on Windows PCs that have extra (virtual) adapters."""
    targets = ["255.255.255.255"]
    ip = local_ip()
    if not ip.startswith("127."):
        targets.append(".".join(ip.split(".")[:3] + ["255"]))
    return targets


class Peer:
    def __init__(self, pid, name, ip, tcp_port):
        self.id = pid
        self.name = name
        self.ip = ip
        self.tcp_port = tcp_port
        self.last_seen = time.time()

    @property
    def online(self) -> bool:
        return time.time() - self.last_seen < OFFLINE_AFTER


class _UdpProtocol(asyncio.DatagramProtocol):
    def __init__(self, node: "LanNode"):
        self.node = node

    def datagram_received(self, data, addr):
        try:
            msg = json.loads(data.decode("utf-8"))
        except Exception:
            return
        if msg.get("app") != APP_TAG:
            return
        self.node._on_udp(msg, addr[0])


class LanNode:
    """
    Callbacks (set by the UI):
      on_peers_changed()                      -> peer list / online state changed
      on_message(peer_id, header, payload)    -> a text or image arrived
    """

    def __init__(self, my_id: str, my_name: str):
        self.my_id = my_id
        self.my_name = my_name
        self.peers: dict[str, Peer] = {}
        self.tcp_port = TCP_PORT
        self.on_peers_changed = lambda: None
        self.on_message = lambda pid, header, payload: None
        self._udp = None
        self._server = None
        self._tasks: list[asyncio.Task] = []

    # ---------- start / stop ----------
    async def start(self):
        loop = asyncio.get_running_loop()

        # TCP server (fall back to any free port if 45455 is taken)
        try:
            self._server = await asyncio.start_server(self._handle_tcp, "0.0.0.0", TCP_PORT)
        except OSError:
            self._server = await asyncio.start_server(self._handle_tcp, "0.0.0.0", 0)
        self.tcp_port = self._server.sockets[0].getsockname()[1]

        # UDP socket for discovery
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.bind(("0.0.0.0", UDP_PORT))
        sock.setblocking(False)
        self._udp, _ = await loop.create_datagram_endpoint(lambda: _UdpProtocol(self), sock=sock)

        self._tasks.append(asyncio.create_task(self._hello_loop()))
        self._tasks.append(asyncio.create_task(self._offline_watch()))

    def stop(self):
        try:
            self._broadcast({"type": "bye"})
        except Exception:
            pass
        for t in self._tasks:
            t.cancel()
        if self._udp:
            self._udp.close()
        if self._server:
            self._server.close()

    # ---------- discovery ----------
    def _packet(self, kind: str) -> bytes:
        return json.dumps({
            "app": APP_TAG, "v": PROTO_VERSION, "type": kind,
            "id": self.my_id, "name": self.my_name, "tcp": self.tcp_port,
        }).encode("utf-8")

    def _broadcast(self, extra: dict):
        data = self._packet(extra["type"])
        for target in broadcast_targets():
            try:
                self._udp.sendto(data, (target, UDP_PORT))
            except OSError:
                pass

    def say_hello(self):
        if self._udp:
            self._broadcast({"type": "hello"})

    def hello_to(self, ip: str):
        """Manually add a device by IP (if broadcast is blocked on the network)."""
        if self._udp:
            self._udp.sendto(self._packet("hello"), (ip, UDP_PORT))

    def rename(self, new_name: str):
        self.my_name = new_name
        self.say_hello()

    async def _hello_loop(self):
        while True:
            self.say_hello()
            await asyncio.sleep(HELLO_EVERY)

    async def _offline_watch(self):
        was = {}
        while True:
            await asyncio.sleep(3)
            now = {pid: p.online for pid, p in self.peers.items()}
            if now != was:
                was = now
                self.on_peers_changed()

    def _on_udp(self, msg: dict, ip: str):
        pid = msg.get("id")
        if not pid or pid == self.my_id:
            return
        kind = msg.get("type")
        if kind == "bye":
            if pid in self.peers:
                self.peers[pid].last_seen = 0
                self.on_peers_changed()
            return
        self._touch_peer(pid, msg.get("name") or ip, ip, int(msg.get("tcp") or TCP_PORT))
        if kind == "hello":
            # answer directly, so the sender finds us even if
            # broadcasts don't reach it (common on some phones)
            try:
                self._udp.sendto(self._packet("hello_reply"), (ip, UDP_PORT))
            except OSError:
                pass

    def _touch_peer(self, pid, name, ip, tcp_port):
        p = self.peers.get(pid)
        changed = False
        if p is None:
            self.peers[pid] = Peer(pid, name, ip, tcp_port)
            changed = True
        else:
            changed = (not p.online) or p.name != name or p.ip != ip
            p.name, p.ip, p.tcp_port = name, ip, tcp_port
            p.last_seen = time.time()
        if changed:
            self.on_peers_changed()

    # ---------- sending ----------
    async def _send_frame(self, peer: Peer, header: dict, payload: bytes = b"") -> bool:
        header = {**header, "from": self.my_id, "name": self.my_name,
                  "tcp": self.tcp_port, "size": len(payload)}
        hbytes = json.dumps(header).encode("utf-8")
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(peer.ip, peer.tcp_port), CONNECT_TIMEOUT)
        except (OSError, asyncio.TimeoutError):
            return False
        try:
            writer.write(struct.pack(">I", len(hbytes)) + hbytes)
            if payload:
                writer.write(payload)
            await writer.drain()
            ack = await asyncio.wait_for(reader.readexactly(2), 30)
            return ack == b"OK"
        except (OSError, asyncio.TimeoutError, asyncio.IncompleteReadError):
            return False
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass

    async def send_text(self, peer_id: str, text: str, to_all=False) -> bool:
        peer = self.peers.get(peer_id)
        if not peer:
            return False
        return await self._send_frame(peer, {
            "type": "text", "msg_id": uuid.uuid4().hex, "text": text, "to_all": to_all})

    async def send_image(self, peer_id: str, filename: str, data: bytes, to_all=False) -> bool:
        peer = self.peers.get(peer_id)
        if not peer or len(data) > MAX_FILE_BYTES:
            return False
        return await self._send_frame(peer, {
            "type": "image", "msg_id": uuid.uuid4().hex, "filename": filename, "to_all": to_all},
            data)

    # ---------- receiving ----------
    async def _handle_tcp(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        ip = writer.get_extra_info("peername")[0]
        try:
            (hlen,) = struct.unpack(">I", await asyncio.wait_for(reader.readexactly(4), 15))
            if hlen > 64 * 1024:
                return
            header = json.loads((await reader.readexactly(hlen)).decode("utf-8"))
            size = int(header.get("size", 0))
            if size > MAX_FILE_BYTES:
                return
            payload = await asyncio.wait_for(reader.readexactly(size), 120) if size else b""
            writer.write(b"OK")
            await writer.drain()
        except Exception:
            return
        finally:
            writer.close()

        pid = header.get("from")
        if not pid or pid == self.my_id:
            return
        self._touch_peer(pid, header.get("name") or ip, ip, int(header.get("tcp") or TCP_PORT))
        self.on_message(pid, header, payload)

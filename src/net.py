"""
LAN Messenger - network layer (no server needed), protocol v2 with end-to-end encryption.

  * UDP broadcast on port 45454  -> find who is online ("hello" / "bye"), carries each
                                    device's PUBLIC key only (safe to share)
  * TCP on port 45455            -> encrypted messages and photos, sent straight to the
                                    other device

Security rules:
  * Nothing is ever sent unencrypted, and nothing is sent to a device you haven't verified.
  * A device's key is pinned the first time it is seen. If it later shows up with a
    different key, it is blocked until you verify it again.
  * Incoming messages from unverified devices are refused (never shown or saved).
  * Each sealed message carries a time and an id, so a recorded message can't be replayed.

Everything runs on asyncio inside the Flet UI's event loop.
"""

import asyncio
import collections
import json
import os
import socket
import struct
import time
import uuid

import crypto

APP_TAG = "lanmsg"
PROTO_VERSION = 2
UDP_PORT = 45454
TCP_PORT = 45455
HELLO_EVERY = 5          # seconds between "I'm here" broadcasts
OFFLINE_AFTER = 16       # seconds without hello -> peer is offline
MAX_FILE_BYTES = 2 * 1024 * 1024 * 1024   # 2 GB per file
CHUNK = 1024 * 1024                      # files travel in 1 MB encrypted chunks
MAX_CLOCK_SKEW = 24 * 3600  # seconds; much older/newer sealed messages are refused (anti-replay)
                            # (generous, so devices whose clocks are a bit off still work)
CONNECT_TIMEOUT = 5

# replies on the TCP connection
R_GO, R_OK, R_NOT_TRUSTED, R_KEY_MISMATCH, R_BAD = b"GO", b"OK", b"NT", b"KX", b"BD"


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
    targets = ["255.255.255.255"]
    ip = local_ip()
    if not ip.startswith("127."):
        targets.append(".".join(ip.split(".")[:3] + ["255"]))
    return targets


class Peer:
    def __init__(self, pid, name, ip, tcp_port, pub):
        self.id = pid
        self.name = name
        self.ip = ip
        self.tcp_port = tcp_port
        self.pub = pub                # public key it announced most recently
        self.last_seen = time.time()

    @property
    def online(self) -> bool:
        return time.time() - self.last_seen < OFFLINE_AFTER


class _UdpProtocol(asyncio.DatagramProtocol):
    def __init__(self, node: "LanNode"):
        self.node = node

    def datagram_received(self, data, addr):
        if len(data) > 4096:
            return
        try:
            msg = json.loads(data.decode("utf-8"))
        except Exception:
            return
        if msg.get("app") != APP_TAG or msg.get("v") != PROTO_VERSION:
            return
        self.node._on_udp(msg, addr[0])


class LanNode:
    """
    trust: {peer_id: {"pub": base64 key, "trusted": bool, "name": str}}  (loaded/saved by the UI)

    Callbacks (set by the UI):
      on_peers_changed()                   peer list / online / key state changed
      on_message(peer_id, inner, path)     a verified, decrypted text (path None) or file
                                           (saved, decrypted, at `path` inside recv_dir) arrived
      on_progress(peer_id, msg_id, done, total)  receiving a file
      on_trust_changed()                   trust store changed -> save it
      on_request(peer_id, reason)          an unverified device (or one whose key changed)
                                           tried to message us: reason "unverified" | "key_changed"
    """

    def __init__(self, my_id: str, my_name: str, identity: crypto.Identity, trust: dict):
        self.my_id = my_id
        self.my_name = my_name
        self.identity = identity
        self.trust = trust
        self.peers: dict[str, Peer] = {}
        self.tcp_port = TCP_PORT
        self.on_peers_changed = lambda: None
        self.on_message = lambda pid, inner, path: None
        self.on_progress = lambda pid, msg_id, done, total: None
        self.recv_dir = "."
        self.last_error = ""
        self.on_trust_changed = lambda: None
        self.on_request = lambda pid, reason: None
        self._seen = collections.OrderedDict()   # msg ids already accepted (anti-replay)
        self._udp = None
        self._server = None
        self._tasks: list[asyncio.Task] = []

    # ---------- trust ----------
    def is_trusted(self, pid: str) -> bool:
        t = self.trust.get(pid)
        return bool(t and t.get("trusted")) and not self.key_changed(pid)

    def key_changed(self, pid: str) -> bool:
        t, p = self.trust.get(pid), self.peers.get(pid)
        return bool(t and p and p.pub and p.pub != t.get("pub"))

    def pub_for(self, pid: str) -> str | None:
        """Key to show in the safety code: the device's current key."""
        p = self.peers.get(pid)
        if p and p.pub:
            return p.pub
        t = self.trust.get(pid)
        return t.get("pub") if t else None

    def safety_code(self, pid: str) -> str | None:
        pub = self.pub_for(pid)
        return crypto.safety_code(self.identity.public_b64, pub) if pub else None

    def set_trusted(self, pid: str, trusted: bool):
        """Called after the user compared the safety code. Pins the device's current key."""
        pub = self.pub_for(pid)
        if not pub:
            return
        name = self.peers[pid].name if pid in self.peers else self.trust.get(pid, {}).get("name", "")
        self.trust[pid] = {"pub": pub, "trusted": trusted, "name": name}
        self.on_trust_changed()
        self.on_peers_changed()

    def _pin_if_new(self, pid: str, pub: str, name: str):
        if pid not in self.trust:
            self.trust[pid] = {"pub": pub, "trusted": False, "name": name}
            self.on_trust_changed()

    # ---------- start / stop ----------
    async def start(self):
        loop = asyncio.get_running_loop()
        try:
            self._server = await asyncio.start_server(self._handle_tcp, "0.0.0.0", TCP_PORT)
        except OSError:
            self._server = await asyncio.start_server(self._handle_tcp, "0.0.0.0", 0)
        self.tcp_port = self._server.sockets[0].getsockname()[1]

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
            self._broadcast("bye")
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
            "pub": self.identity.public_b64,
        }).encode("utf-8")

    def _broadcast(self, kind: str):
        data = self._packet(kind)
        for target in broadcast_targets():
            try:
                self._udp.sendto(data, (target, UDP_PORT))
            except OSError:
                pass

    def say_hello(self):
        if self._udp:
            self._broadcast("hello")

    def hello_to(self, ip: str):
        if self._udp:
            try:
                self._udp.sendto(self._packet("hello"), (ip, UDP_PORT))
            except OSError:
                pass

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
        pid = str(msg.get("id") or "")[:64]
        if not pid or pid == self.my_id:
            return
        if msg.get("type") == "bye":
            if pid in self.peers:
                self.peers[pid].last_seen = 0
                self.on_peers_changed()
            return
        pub = msg.get("pub")
        try:
            if not isinstance(pub, str) or len(crypto.b64d(pub)) != 32:
                return
        except Exception:
            return
        name = str(msg.get("name") or ip)[:30]
        self._touch_peer(pid, name, ip, int(msg.get("tcp") or TCP_PORT), pub)
        if msg.get("type") == "hello":
            try:
                self._udp.sendto(self._packet("hello_reply"), (ip, UDP_PORT))
            except OSError:
                pass

    def _touch_peer(self, pid, name, ip, tcp_port, pub):
        self._pin_if_new(pid, pub, name)
        p = self.peers.get(pid)
        if p is None:
            self.peers[pid] = Peer(pid, name, ip, tcp_port, pub)
            changed = True
        else:
            changed = (not p.online) or p.name != name or p.ip != ip or p.pub != pub
            p.name, p.ip, p.tcp_port, p.pub = name, ip, tcp_port, pub
            p.last_seen = time.time()
        if changed:
            self.on_peers_changed()

    # ---------- sending ----------
    #
    # Frame on the TCP connection:
    #   [4-byte len][header JSON]            who is sending + their public key (not secret)
    #   [4-byte len][sealed meta]            encrypted: text / file name, size, type, time, id
    #   <- receiver answers GO, or NT / KX / BD and closes
    #   [4-byte len][sealed chunk] x N       encrypted file content, 1 MB per chunk
    #   <- receiver answers OK once the whole file is saved
    #
    async def _send(self, pid: str, inner: dict, src=None, size: int = 0, progress=None) -> str:
        """Returns 'ok', 'not_verified' (we haven't verified them), 'offline',
        'untrusted' (they haven't verified us yet), 'key_changed', 'rejected'."""
        peer = self.peers.get(pid)
        if not self.is_trusted(pid):
            return "not_verified"
        if not peer:
            return "offline"
        cipher = self.identity.cipher_for(self.trust[pid]["pub"])
        msg_id = uuid.uuid4().hex
        inner = {**inner, "name": self.my_name, "ts": time.time(), "msg_id": msg_id, "size": size}
        header = json.dumps({"v": PROTO_VERSION, "from": self.my_id, "pub": self.identity.public_b64,
                             "tcp": self.tcp_port}).encode("utf-8")
        meta = crypto.seal(cipher, json.dumps(inner).encode("utf-8"), header)

        self.last_error = ""
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(peer.ip, peer.tcp_port), CONNECT_TIMEOUT)
        except (OSError, asyncio.TimeoutError) as ex:
            self.last_error = f"Can't connect to {peer.ip}:{peer.tcp_port} ({type(ex).__name__})"
            return "offline"
        f = None
        try:
            writer.write(struct.pack(">I", len(header)) + header + struct.pack(">I", len(meta)) + meta)
            await writer.drain()
            ack = await asyncio.wait_for(reader.readexactly(2), 20)
            if ack != R_GO:
                return {R_NOT_TRUSTED: "untrusted", R_KEY_MISMATCH: "key_changed"}.get(ack, "rejected")
            if size:
                f = open(src, "rb") if isinstance(src, str) else None
                done, index = 0, 0
                while done < size:
                    chunk = f.read(CHUNK) if f else src[done:done + CHUNK]
                    if not chunk:                      # file got shorter while sending
                        self.last_error = "The file changed while it was being sent"
                        return "rejected"
                    aad = header + msg_id.encode() + struct.pack(">Q", index)
                    sealed = crypto.seal(cipher, chunk, aad)
                    writer.write(struct.pack(">I", len(sealed)) + sealed)
                    await writer.drain()
                    done += len(chunk)
                    index += 1
                    if progress:
                        progress(done, size)
            ack = await asyncio.wait_for(reader.readexactly(2), 120)
            if ack != R_OK:
                return "rejected"
            # the receipt is sealed with our shared key: only the real device can make it
            (rlen,) = struct.unpack(">I", await asyncio.wait_for(reader.readexactly(4), 20))
            if rlen > 256:
                return "rejected"
            receipt = crypto.open_sealed(cipher, await asyncio.wait_for(reader.readexactly(rlen), 20),
                                         b"receipt" + header)
            if receipt != msg_id.encode():
                self.last_error = f"{peer.ip} sent a receipt that isn't from {peer.name}"
                return "rejected"
            return "ok"
        except (OSError, asyncio.TimeoutError, asyncio.IncompleteReadError) as ex:
            self.last_error = f"Connection to {peer.ip} dropped ({type(ex).__name__})"
            return "offline"
        finally:
            if f:
                f.close()
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass

    async def send_text(self, pid: str, text: str, to_all=False) -> str:
        return await self._send(pid, {"type": "text", "text": text, "to_all": to_all})

    async def send_file(self, pid: str, src, filename: str, size: int, kind: str,
                        to_all=False, progress=None) -> str:
        """src: a file path (streamed from disk) or bytes. kind: image | video | file."""
        if size <= 0 or size > MAX_FILE_BYTES:
            return "rejected"
        return await self._send(pid, {"type": "file", "filename": filename, "kind": kind, "to_all": to_all},
                                src, size, progress)

    async def probe(self, pid: str) -> str:
        """Connection check: can we open a TCP connection to this device?"""
        p = self.peers.get(pid)
        if not p:
            return "not found"
        try:
            _, w = await asyncio.wait_for(asyncio.open_connection(p.ip, p.tcp_port), CONNECT_TIMEOUT)
            w.close()
            return "ok"
        except asyncio.TimeoutError:
            return "timed out (blocked by a firewall?)"
        except OSError as ex:
            return f"refused ({ex.strerror or type(ex).__name__})"

    # ---------- receiving ----------
    async def _handle_tcp(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        ip = writer.get_extra_info("peername")[0]
        result = None
        tmp = None
        try:
            (hlen,) = struct.unpack(">I", await asyncio.wait_for(reader.readexactly(4), 15))
            if hlen > 4096:
                return
            hbytes = await reader.readexactly(hlen)
            (mlen,) = struct.unpack(">I", await asyncio.wait_for(reader.readexactly(4), 15))
            if mlen > 64 * 1024:
                return
            meta_blob = await asyncio.wait_for(reader.readexactly(mlen), 15)
            header = json.loads(hbytes.decode("utf-8"))
            if header.get("v") != PROTO_VERSION:
                return
            reply, pid, inner, cipher = self._open_meta(header, hbytes, meta_blob, ip)
            if reply != R_GO:
                writer.write(reply)
                await writer.drain()
                return
            size = int(inner.get("size") or 0)
            if size < 0 or size > MAX_FILE_BYTES:
                writer.write(R_BAD)
                return
            writer.write(R_GO)
            await writer.drain()

            path = None
            if size:
                os.makedirs(self.recv_dir, exist_ok=True)
                tmp = os.path.join(self.recv_dir, f".incoming-{uuid.uuid4().hex}")
                msg_id = str(inner["msg_id"])
                done, index = 0, 0
                with open(tmp, "wb") as f:
                    while done < size:
                        (clen,) = struct.unpack(">I", await asyncio.wait_for(reader.readexactly(4), 60))
                        if clen > CHUNK + 64:
                            raise ValueError("chunk too big")
                        sealed = await asyncio.wait_for(reader.readexactly(clen), 60)
                        aad = hbytes + msg_id.encode() + struct.pack(">Q", index)
                        chunk = crypto.open_sealed(cipher, sealed, aad)
                        if chunk is None or done + len(chunk) > size:
                            raise ValueError("bad chunk")       # tampered, reordered or too long
                        f.write(chunk)
                        done += len(chunk)
                        index += 1
                        try:
                            self.on_progress(pid, msg_id, done, size)
                        except Exception:
                            pass                                # a UI hiccup must not kill the transfer
            receipt = crypto.seal(cipher, str(inner["msg_id"]).encode(), b"receipt" + hbytes)
            writer.write(R_OK + struct.pack(">I", len(receipt)) + receipt)
            await writer.drain()
            if size:
                path, tmp = tmp, None
            result = (pid, inner, path)
        except Exception:
            return
        finally:
            writer.close()
            if tmp and os.path.exists(tmp):
                try:
                    os.remove(tmp)
                except OSError:
                    pass
        if result:
            self.on_message(*result)

    def _open_meta(self, header: dict, hbytes: bytes, blob: bytes, ip: str):
        """Checks trust and decrypts the meta part. Returns (reply, pid, inner, cipher)."""
        bad = (R_BAD, None, None, None)
        pid = str(header.get("from") or "")[:64]
        pub = header.get("pub")
        if not pid or pid == self.my_id or not isinstance(pub, str):
            return bad
        pin = self.trust.get(pid)
        if pin is None:
            # first contact over TCP: remember its key, but accept nothing yet
            try:
                if len(crypto.b64d(pub)) != 32:
                    return bad
            except Exception:
                return bad
            self._pin_if_new(pid, pub, "")
            if pid in self.peers:
                self.peers[pid].pub = pub
            self.on_request(pid, "unverified")
            return (R_NOT_TRUSTED, None, None, None)
        if pin["pub"] != pub:
            if pid in self.peers:
                self.peers[pid].pub = pub
            self.on_peers_changed()
            self.on_request(pid, "key_changed")
            return (R_KEY_MISMATCH, None, None, None)
        if not pin.get("trusted"):
            self.on_request(pid, "unverified")
            return (R_NOT_TRUSTED, None, None, None)

        cipher = self.identity.cipher_for(pin["pub"])
        plain = crypto.open_sealed(cipher, blob, hbytes)
        if plain is None:
            return bad                                   # tampered, or not really that device
        try:
            inner = json.loads(plain.decode("utf-8"))
        except Exception:
            return bad
        msg_id = str(inner.get("msg_id") or "")
        if (not msg_id or msg_id in self._seen
                or abs(time.time() - float(inner.get("ts") or 0)) > MAX_CLOCK_SKEW):
            return bad                                   # replayed or very old message
        self._seen[msg_id] = True
        while len(self._seen) > 5000:
            self._seen.popitem(last=False)
        p = self.peers.get(pid)
        name = str(inner.get("name") or (p.name if p else ip))[:30]
        self._touch_peer(pid, name, ip, int(header.get("tcp") or TCP_PORT), pub)
        return (R_GO, pid, inner, cipher)

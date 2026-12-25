"""LAN Messenger network + encryption test suite (two nodes A and B in one process).
Run:  python tests/test_network.py   (needs: pip install cryptography)"""
import asyncio, hashlib, json, os, socket, struct, sys, time, shutil
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))
import net, crypto

RESULTS = []
def check(name, cond, detail=""):
    RESULTS.append((name, bool(cond), detail))
    print(("PASS " if cond else "FAIL ") + name + (f"  [{detail}]" if detail and not cond else ""), flush=True)

def sha(b): return hashlib.sha256(b).hexdigest()

class Box:
    def __init__(self, name):
        self.name = name
        self.id_ = crypto.Identity()
        self.n = net.LanNode(name + "-id", name, self.id_, {})
        self.n.recv_dir = f"/tmp/suite-{name}"
        shutil.rmtree(self.n.recv_dir, ignore_errors=True)
        self.got, self.reqs, self.prog = [], [], []
        self.n.on_message = lambda pid, inner, path: self.got.append((inner, path))
        self.n.on_request = lambda pid, r: self.reqs.append(r)
        self.n.on_progress = lambda pid, mid, d, t: self.prog.append((d, t))

async def wait_for(cond, t=8):
    end = time.time() + t
    while time.time() < end:
        if cond(): return True
        await asyncio.sleep(0.1)
    return cond()

async def main():
    A, B = Box("A"), Box("B")
    await A.n.start(); await B.n.start()
    # ---------- discovery ----------
    ok = await wait_for(lambda: "B-id" in A.n.peers and "A-id" in B.n.peers)
    check("discovery: both find each other by broadcast", ok)
    check("discovery: public keys exchanged", A.n.peers["B-id"].pub == B.id_.public_b64)
    check("safety codes match on both sides", A.n.safety_code("B-id") == B.n.safety_code("A-id"),
          f"{A.n.safety_code('B-id')} vs {B.n.safety_code('A-id')}")
    # ---------- trust ----------
    check("unverified: refuse to send", await A.n.send_text("B-id", "x") == "not_verified")
    A.n.set_trusted("B-id", True)
    r = await A.n.send_text("B-id", "x")
    check("one-sided trust: receiver refuses (untrusted)", r == "untrusted", r)
    check("one-sided trust: receiver shown a request", "unverified" in B.reqs)
    check("one-sided trust: nothing delivered", not B.got)
    B.n.set_trusted("A-id", True)
    # ---------- text ----------
    for text in ["hi", "வணக்கம் 👋 emoji ✓", "x" * 50000, "line1\nline2\ttab \"quotes\" {json}"]:
        r = await A.n.send_text("B-id", text)
        ok = await wait_for(lambda: B.got and B.got[-1][0].get("text") == text, 3)
        check(f"text delivered: {text[:20]!r} ({len(text)} chars)", r == "ok" and ok, r)
    r = await B.n.send_text("A-id", "reply")
    check("text other direction", r == "ok" and await wait_for(lambda: A.got and A.got[-1][0]["text"] == "reply", 3), r)
    # ---------- files ----------
    for label, size in [("1 byte", 1), ("exactly 1 chunk", net.CHUNK), ("chunk+1", net.CHUNK + 1),
                        ("3.5 chunks", int(3.5 * net.CHUNK)), ("150 MB", 150 * 1024 * 1024)]:
        data = os.urandom(size)
        src = f"/tmp/suite-src-{size}"
        open(src, "wb").write(data)
        B.got.clear(); t = time.time()
        r = await A.n.send_file("B-id", src, "file.bin", size, "file")
        ok = await wait_for(lambda: B.got, 5)
        good = ok and B.got[-1][1] and sha(open(B.got[-1][1], "rb").read()) == sha(data)
        check(f"file {label}: arrives identical", r == "ok" and good, f"{r} {time.time()-t:.1f}s")
        os.remove(src)
    check("empty file refused", await A.n.send_file("B-id", b"", "e.txt", 0, "file") == "rejected")
    check("file > 2 GB refused", await A.n.send_file("B-id", b"x", "big", net.MAX_FILE_BYTES + 1, "file") == "rejected")
    # bytes source
    B.got.clear(); data = os.urandom(2_500_000)
    r = await A.n.send_file("B-id", data, "photo.jpg", len(data), "image")
    check("file from memory (bytes)", r == "ok" and await wait_for(lambda: B.got, 3) and sha(open(B.got[-1][1],"rb").read()) == sha(data), r)
    check("file meta has name/kind", B.got[-1][0].get("filename") == "photo.jpg" and B.got[-1][0].get("kind") == "image")
    check("receiver got progress callbacks", len(B.prog) > 0)
    # sender progress
    prog = []
    data = os.urandom(5 * net.CHUNK)
    r = await A.n.send_file("B-id", data, "p.bin", len(data), "file", progress=lambda d, t: prog.append(d))
    check("sender progress reaches 100%", r == "ok" and prog and prog[-1] == len(data), f"{prog[-3:]}")
    # wrong declared size (src shorter than size)
    before = set(os.listdir(B.n.recv_dir)); B.got.clear()
    r = await A.n.send_file("B-id", b"abc", "short.bin", 10, "file")
    await asyncio.sleep(0.5)
    left = [f for f in set(os.listdir(B.n.recv_dir)) - before] + [p for _, p in B.got]
    check("short source: fails cleanly, no temp left", r != "ok" and not left, f"{r} {left}")
    # ---------- concurrency ----------
    B.got.clear(); A.got.clear()
    blobs = [os.urandom(3_000_000 + i) for i in range(4)]
    rs = await asyncio.gather(*[A.n.send_file("B-id", b, f"c{i}.bin", len(b), "file") for i, b in enumerate(blobs)],
                              *[B.n.send_text("A-id", f"m{i}") for i in range(10)])
    await wait_for(lambda: len(B.got) >= 4 and len(A.got) >= 10, 10)
    hashes = sorted(sha(open(p, "rb").read()) for _, p in B.got)
    check("4 parallel files + 10 texts both ways", all(r == "ok" for r in rs) and hashes == sorted(sha(b) for b in blobs)
          and len(A.got) == 10, str(rs))
    # ---------- receiver crashes mid-transfer ----------
    big = os.urandom(60 * net.CHUNK); src = "/tmp/suite-big"; open(src, "wb").write(big)
    before = set(os.listdir(B.n.recv_dir)); B.got.clear()
    count = {"n": 0}
    def crash(pid, mid, d, t):
        count["n"] += 1
        if count["n"] == 10:
            raise asyncio.CancelledError()   # connection task dies like a crash
    B.n.on_progress = crash
    t0 = time.time()
    r = await asyncio.wait_for(A.n.send_file("B-id", src, "big.bin", len(big), "file"), 200)
    await asyncio.sleep(0.5)
    left = list(set(os.listdir(B.n.recv_dir)) - before)
    check("receiver dies mid-transfer: sender reports failure quickly", r != "ok" and time.time() - t0 < 30, f"{r} {time.time()-t0:.1f}s")
    check("receiver dies mid-transfer: partial file deleted, nothing shown", not left and not B.got, str(left))
    B.n.on_progress = lambda pid, mid, d, t: B.prog.append((d, t))
    # sender dies mid-transfer
    before = set(os.listdir(B.n.recv_dir))
    task = asyncio.create_task(A.n.send_file("B-id", src, "big.bin", len(big), "file",
                                             progress=lambda d, t: (_ for _ in ()).throw(asyncio.CancelledError()) if d > 8 * net.CHUNK else None))
    try:
        await asyncio.wait_for(task, 60)
    except BaseException:
        pass
    await asyncio.sleep(1)
    left = list(set(os.listdir(B.n.recv_dir)) - before)
    check("sender dies mid-transfer: receiver deletes partial file", not left, str(left))
    os.remove(src)
    # clock 2 hours off still works
    real_time = time.time
    hb2 = None
    # ---------- connection refused / offline ----------
    real_port = A.n.peers["B-id"].tcp_port
    A.n.peers["B-id"].tcp_port = 1   # nothing listens there
    r = await A.n.send_text("B-id", "x")
    check("connection refused -> 'offline' with reason", r == "offline" and "Can't connect" in A.n.last_error, f"{r} {A.n.last_error}")
    check("probe reports refused", (await A.n.probe("B-id")).startswith("refused"))
    A.n.peers["B-id"].tcp_port = real_port
    # ---------- clocks a few hours apart ----------
    orig = net.time.time
    net.time.time = lambda: orig() - 3 * 3600      # A's clock 3 hours behind
    r = await A.n.send_text("B-id", "clock test")
    net.time.time = orig
    check("devices with clocks 3 hours apart still work", r == "ok", r)
    # ---------- fake receipt ----------
    import types
    # attacker redirects A's view of B to a fake server that answers GO/OK without the real key
    async def fake_server(rd, wr):
        try:
            (hl,) = struct.unpack(">I", await rd.readexactly(4)); await rd.readexactly(hl)
            (ml,) = struct.unpack(">I", await rd.readexactly(4)); await rd.readexactly(ml)
            wr.write(b"GO"); await wr.drain(); await asyncio.sleep(0.2)
            wr.write(b"OK" + struct.pack(">I", 40) + os.urandom(40)); await wr.drain()
        except Exception: pass
        wr.close()
    fsrv = await asyncio.start_server(fake_server, "0.0.0.0", 0)
    real = A.n.peers["B-id"].tcp_port
    A.n.peers["B-id"].tcp_port = fsrv.sockets[0].getsockname()[1]
    r = await A.n.send_text("B-id", "to impostor")
    A.n.peers["B-id"].tcp_port = real; fsrv.close()
    check("attack: impostor can't fake the 'delivered' receipt", r == "rejected", r)
    # ---------- attacks ----------
    # helper raw sender
    async def raw(frames, wait_reply=True):
        rd, wr = await asyncio.open_connection("127.0.0.1", B.n.tcp_port)
        for f in frames: wr.write(f)
        await wr.drain()
        try:
            rep = await asyncio.wait_for(rd.read(2), 5)
        except Exception as e:
            rep = b"<timeout>"
        wr.close(); return rep
    def frame(header: dict, meta: bytes):
        h = json.dumps(header).encode()
        return [struct.pack(">I", len(h)) + h + struct.pack(">I", len(meta)) + meta], h
    cipher = A.id_.cipher_for(B.id_.public_b64)
    def good_meta(h, extra=None, ts=None, mid="m-" + os.urandom(4).hex()):
        inner = {"type": "text", "text": "injected", "name": "A", "ts": ts or time.time(), "msg_id": mid, "size": 0}
        inner.update(extra or {})
        return crypto.seal(cipher, json.dumps(inner).encode(), h)
    hdr = {"v": 2, "from": "A-id", "pub": A.id_.public_b64, "tcp": A.n.tcp_port}
    B.got.clear()
    # 1 tampered ciphertext
    fr, h = frame(hdr, b"")
    m = bytearray(good_meta(json.dumps(hdr).encode())); m[20] ^= 1
    fr, _ = frame(hdr, bytes(m))
    check("attack: tampered message refused", await raw(fr) == net.R_BAD and not B.got)
    # 2 replay of a valid message
    hb = json.dumps(hdr).encode(); mm = good_meta(hb, mid="replay-1"); fr, _ = frame(hdr, mm)
    r1 = await raw(fr); r2 = await raw(fr)
    check("attack: replayed message refused (2nd copy)", r1 == net.R_GO and r2 == net.R_BAD, f"{r1} {r2}")
    await asyncio.sleep(0.3); n_inj = len(B.got)
    # 3 spoof: attacker claims A's id with own key
    evil = crypto.Identity()
    eh = {"v": 2, "from": "A-id", "pub": evil.public_b64, "tcp": 1}
    ehb = json.dumps(eh).encode()
    em = crypto.seal(evil.cipher_for(B.id_.public_b64), json.dumps({"type":"text","text":"evil","ts":time.time(),"msg_id":"e1","size":0}).encode(), ehb)
    fr, _ = frame(eh, em)
    check("attack: impostor with A's id but other key -> blocked (KX)", await raw(fr) == net.R_KEY_MISMATCH)
    check("attack: impostor's message not delivered", len(B.got) == n_inj)
    # restore A's announced key after the impostor attempt
    B.n.peers["A-id"].pub = A.id_.public_b64
    # 4 impostor uses A's real public key but not A's private key
    fake = crypto.Identity()
    em = crypto.seal(fake.cipher_for(B.id_.public_b64), json.dumps({"type":"text","text":"evil","ts":time.time(),"msg_id":"e2","size":0}).encode(), hb)
    fr, _ = frame(hdr, em)
    check("attack: impostor with A's public key (no private key) refused", await raw(fr) == net.R_BAD)
    # 5 old message (clock)
    fr, _ = frame(hdr, good_meta(hb, ts=time.time() - 3 * 86400))
    check("attack: 3-day-old message refused", await raw(fr) == net.R_BAD)
    # 6 garbage
    check("garbage bytes on TCP don't crash", await raw([b"\xff" * 100]) in (b"", b"<timeout>"))
    check("huge header length refused", await raw([struct.pack(">I", 10**9)]) == b"")
    check("v1 (old app) frame ignored", (await raw(frame({"v": 1, "from": "A-id"}, b"x")[0])) == b"")
    # 7 tampered file chunk (meta ok, chunk flipped)
    data = os.urandom(net.CHUNK + 10); mid = "chunkatk"
    meta = good_meta(hb, extra={"type": "file", "filename": "f", "kind": "file", "size": len(data)}, mid=mid)
    c0 = bytearray(crypto.seal(cipher, data[:net.CHUNK], hb + mid.encode() + struct.pack(">Q", 0))); c0[50] ^= 1
    before = set(os.listdir(B.n.recv_dir))
    rd, wr = await asyncio.open_connection("127.0.0.1", B.n.tcp_port)
    h0 = json.dumps(hdr).encode()
    wr.write(struct.pack(">I", len(h0)) + h0 + struct.pack(">I", len(meta)) + meta); await wr.drain()
    go = await rd.read(2)
    wr.write(struct.pack(">I", len(c0)) + bytes(c0)); await wr.drain()
    try: rep = await asyncio.wait_for(rd.read(2), 5)
    except Exception: rep = b"<t>"
    wr.close(); await asyncio.sleep(0.3)
    left = list(set(os.listdir(B.n.recv_dir)) - before)
    check("attack: tampered file chunk -> transfer dropped, temp deleted", go == b"GO" and rep != b"OK" and not left, f"{go} {rep} {left}")
    # 8 UDP spoof/garbage
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.sendto(b"\x00garbage", ("127.0.0.1", net.UDP_PORT))
    s.sendto(json.dumps({"app":"lanmsg","v":2,"type":"hello","id":"X","name":"bad","pub":"!!notbase64"}).encode(), ("127.0.0.1", net.UDP_PORT))
    s.sendto(json.dumps({"app":"lanmsg","v":1,"type":"hello","id":"OLD","name":"old app","tcp":1}).encode(), ("127.0.0.1", net.UDP_PORT))
    await asyncio.sleep(0.5)
    check("UDP garbage / bad key / old-version hello ignored", "X" not in A.n.peers and "OLD" not in A.n.peers)
    # ---------- key change & re-verify ----------
    B2 = crypto.Identity()
    A.n._on_udp({"app":"lanmsg","v":2,"type":"hello","id":"B-id","name":"B","tcp":B.n.tcp_port,"pub":B2.public_b64}, "127.0.0.1")
    check("key change detected", A.n.key_changed("B-id") and not A.n.is_trusted("B-id"))
    check("key change: sending blocked", await A.n.send_text("B-id", "x") == "not_verified")
    code_new = A.n.safety_code("B-id")
    check("key change: new safety code differs", code_new != crypto.safety_code(A.id_.public_b64, B.id_.public_b64))
    A.n._on_udp({"app":"lanmsg","v":2,"type":"hello","id":"B-id","name":"B","tcp":B.n.tcp_port,"pub":B.id_.public_b64}, "127.0.0.1")
    check("original key back -> trusted again", A.n.is_trusted("B-id"))
    A.n.set_trusted("B-id", False)
    check("stop trusting works", await A.n.send_text("B-id", "x") == "not_verified")
    A.n.set_trusted("B-id", True)
    check("re-trust works", await A.n.send_text("B-id", "back") == "ok")
    # ---------- offline / bye ----------
    B.n._tasks[0].cancel(); await asyncio.sleep(0.1)    # pause B's regular hellos for this check
    B.n._broadcast("bye"); await asyncio.sleep(0.5)
    check("bye -> peer offline", not A.n.peers["B-id"].online)
    B.n.say_hello(); await asyncio.sleep(0.5)
    check("hello again -> online", A.n.peers["B-id"].online)
    B.n._tasks[0] = asyncio.create_task(B.n._hello_loop())
    # ---------- manual add by IP / hello reply ----------
    # (two copies on ONE machine can't get each other's unicast replies on the same port,
    #  so test the reply logic directly: a hello must trigger a hello_reply to the sender)
    sent = []
    orig_sendto = B.n._udp.sendto
    B.n._udp.sendto = lambda data, addr: sent.append((json.loads(data)["type"], addr))
    B.n._on_udp({"app":"lanmsg","v":2,"type":"hello","id":"A-id","name":"A","tcp":A.n.tcp_port,"pub":A.id_.public_b64}, "10.1.2.3")
    B.n._udp.sendto = orig_sendto
    check("hello from a new address gets a direct reply (add by IP)", ("hello_reply", ("10.1.2.3", net.UDP_PORT)) in sent, str(sent))
    del A.n.peers["B-id"]
    check("device found again after being forgotten", await wait_for(lambda: "B-id" in A.n.peers, 7))
    A.n.stop(); B.n.stop()
    print(f"\n{sum(r[1] for r in RESULTS)}/{len(RESULTS)} passed")
asyncio.run(main())

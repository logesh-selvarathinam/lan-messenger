"""
LAN Messenger - chat and share images with every device on the same Wi-Fi.
No internet, no server, no account. Works like IP Messenger.

Run on PC:     flet run src/main.py      (or: python src/main.py)
Build APK:     flet build apk
"""

import asyncio
import json
import os
import socket
import time
import uuid
from pathlib import Path

import flet as ft

from net import MAX_FILE_BYTES, LanNode, local_ip

ALL = "__everyone__"
SEED = ft.Colors.INDIGO

# ---------------- storage ----------------
DATA_DIR = Path(os.getenv("FLET_APP_STORAGE_DATA") or (Path.home() / ".lan-messenger"))
IMG_DIR = DATA_DIR / "images"
HIST_DIR = DATA_DIR / "history"
for d in (DATA_DIR, IMG_DIR, HIST_DIR):
    d.mkdir(parents=True, exist_ok=True)
SETTINGS = DATA_DIR / "settings.json"


def load_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def save_json(path: Path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def safe_name(name: str) -> str:
    keep = "".join(c for c in name if c.isalnum() or c in "._-")
    return keep[-60:] or "image.jpg"


class History:
    """Chat history, one JSON file per chat (peer id or 'everyone')."""

    def __init__(self):
        self._cache: dict[str, list] = {}

    def get(self, chat: str) -> list:
        if chat not in self._cache:
            self._cache[chat] = load_json(HIST_DIR / f"{safe_name(chat)}.json", [])
        return self._cache[chat]

    def add(self, chat: str, msg: dict):
        msgs = self.get(chat)
        msgs.append(msg)
        del msgs[:-500]                       # keep last 500 per chat
        save_json(HIST_DIR / f"{safe_name(chat)}.json", msgs)

    def save(self, chat: str):
        save_json(HIST_DIR / f"{safe_name(chat)}.json", self.get(chat))


def fmt_time(ts: float) -> str:
    t = time.localtime(ts)
    if time.strftime("%Y%m%d", t) == time.strftime("%Y%m%d"):
        return time.strftime("%I:%M %p", t).lstrip("0")
    return time.strftime("%d %b, %I:%M %p", t)


# ---------------- app ----------------
async def main(page: ft.Page):
    page.title = "LAN Messenger"
    page.theme = ft.Theme(color_scheme_seed=SEED)
    page.dark_theme = ft.Theme(color_scheme_seed=SEED)
    page.theme_mode = ft.ThemeMode.SYSTEM
    page.padding = 0

    settings = load_json(SETTINGS, {})
    first_run = "name" not in settings
    if "id" not in settings:
        settings["id"] = uuid.uuid4().hex
    if first_run:
        host = socket.gethostname()
        settings["name"] = host if host and host != "localhost" else "My Phone"
    save_json(SETTINGS, settings)

    node = LanNode(settings["id"], settings["name"])
    history = History()
    names: dict[str, str] = load_json(DATA_DIR / "names.json", {})   # last known peer names
    unread: dict[str, int] = {}
    state = {"chat": None}                     # chat open right now (None = people list)
    picker = ft.FilePicker()

    # ---------- helpers ----------
    def peer_name(pid: str) -> str:
        if pid == ALL:
            return "Everyone"
        p = node.peers.get(pid)
        return p.name if p else names.get(pid, "Unknown")

    def remember_names():
        changed = False
        for pid, p in node.peers.items():
            if names.get(pid) != p.name:
                names[pid] = p.name
                changed = True
        if changed:
            save_json(DATA_DIR / "names.json", names)

    def toast(text: str):
        page.show_dialog(ft.SnackBar(ft.Text(text), duration=2500))

    def avatar(name: str, online: bool, everyone=False):
        return ft.CircleAvatar(
            content=ft.Icon(ft.Icons.GROUPS) if everyone else ft.Text(name[:1].upper(), weight=ft.FontWeight.BOLD),
            bgcolor=ft.Colors.PRIMARY_CONTAINER if online else ft.Colors.SURFACE_CONTAINER_HIGHEST,
            color=ft.Colors.ON_PRIMARY_CONTAINER,
            badge=ft.Badge(small_size=10, bgcolor=ft.Colors.GREEN) if (online and not everyone) else None,
        )

    # ---------- people list (home) ----------
    people_list = ft.ListView(expand=True, spacing=2, padding=ft.Padding.symmetric(vertical=6))
    my_info = ft.Text(size=12, color=ft.Colors.ON_SURFACE_VARIANT)

    def refresh_people():
        remember_names()
        my_info.value = f"You: {node.my_name}  •  {local_ip()}"
        online = sorted([p for p in node.peers.values() if p.online], key=lambda p: p.name.lower())
        offline_ids = [pid for pid in names if pid not in {p.id for p in online} and history.get(pid)]

        def tile(pid, title, subtitle, is_online, everyone=False):
            count = unread.get(pid, 0)
            last = history.get(pid)[-1] if history.get(pid) else None
            preview = subtitle
            if last:
                preview = ("You: " if last["dir"] == "out" else "") + (
                    "Photo" if last["kind"] == "image" else last["text"])
            return ft.ListTile(
                leading=avatar(title, is_online, everyone),
                title=ft.Text(title, weight=ft.FontWeight.W_600),
                subtitle=ft.Text(preview, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
                trailing=ft.Container(
                    ft.Text(str(count), size=12, color=ft.Colors.ON_PRIMARY, weight=ft.FontWeight.BOLD),
                    bgcolor=ft.Colors.PRIMARY, border_radius=12,
                    padding=ft.Padding.symmetric(horizontal=8, vertical=2),
                ) if count else None,
                on_click=lambda e, pid=pid: open_chat(pid),
            )

        items = [tile(ALL, "Everyone", f"{len(online)} device(s) online", True, everyone=True)]
        if online:
            items.append(section("Online"))
            items += [tile(p.id, p.name, f"{p.ip}  •  online", True) for p in online]
        if offline_ids:
            items.append(section("Offline"))
            items += [tile(pid, names[pid], "offline", False) for pid in offline_ids]
        if not online:
            items.append(ft.Container(
                ft.Column([
                    ft.Icon(ft.Icons.WIFI_FIND, size=48, color=ft.Colors.ON_SURFACE_VARIANT),
                    ft.Text("Looking for devices on this Wi-Fi…", text_align=ft.TextAlign.CENTER),
                    ft.Text("Open LAN Messenger on another phone or PC connected to the same Wi-Fi.",
                            size=12, color=ft.Colors.ON_SURFACE_VARIANT, text_align=ft.TextAlign.CENTER),
                ], horizontal_alignment=ft.CrossAxisAlignment.CENTER, spacing=8),
                padding=30))
        people_list.controls = items

    def section(text):
        return ft.Container(ft.Text(text, size=12, weight=ft.FontWeight.BOLD, color=ft.Colors.PRIMARY),
                            padding=ft.Padding.only(left=16, top=10, bottom=2))

    # ---------- dialogs ----------
    def rename_dialog(e=None):
        field = ft.TextField(label="Your name (others will see this)", value=node.my_name, autofocus=True)

        def save(_):
            name = (field.value or "").strip()[:30]
            if name:
                settings["name"] = name
                save_json(SETTINGS, settings)
                node.rename(name)
                page.pop_dialog()
                refresh_people()
                page.update()

        field.on_submit = save
        page.show_dialog(ft.AlertDialog(
            title=ft.Text("Your name"), content=field, modal=first_run,
            actions=[ft.FilledButton("Save", on_click=save)]))

    def add_ip_dialog(e=None):
        field = ft.TextField(label="IP address, e.g. 192.168.1.20", autofocus=True,
                             keyboard_type=ft.KeyboardType.NUMBER)

        def go(_):
            ip = (field.value or "").strip()
            if ip:
                node.hello_to(ip)
                page.pop_dialog()
                toast(f"Asked {ip} to connect…")

        field.on_submit = go
        page.show_dialog(ft.AlertDialog(
            title=ft.Text("Add device by IP"),
            content=ft.Column([
                ft.Text("Use this only if a device doesn't show up automatically.", size=12),
                field], tight=True),
            actions=[ft.TextButton("Cancel", on_click=lambda _: page.pop_dialog()),
                     ft.FilledButton("Connect", on_click=go)]))

    def rescan(e=None):
        node.say_hello()
        toast("Searching the Wi-Fi…")

    home = ft.View(
        route="/",
        padding=0,
        appbar=ft.AppBar(
            title=ft.Column([ft.Text("LAN Messenger", weight=ft.FontWeight.BOLD), my_info], spacing=0, tight=True),
            actions=[
                ft.IconButton(ft.Icons.REFRESH, tooltip="Search again", on_click=rescan),
                ft.IconButton(ft.Icons.ADD_LINK, tooltip="Add device by IP", on_click=add_ip_dialog),
                ft.IconButton(ft.Icons.EDIT, tooltip="Change your name", on_click=rename_dialog),
            ],
        ),
        controls=[people_list],
    )

    # ---------- chat screen ----------
    chat_list = ft.ListView(expand=True, spacing=6, padding=12, auto_scroll=True)
    chat_title = ft.Text(weight=ft.FontWeight.BOLD)
    chat_status = ft.Text(size=12, color=ft.Colors.ON_SURFACE_VARIANT)
    input_box = ft.TextField(hint_text="Type a message", expand=True, border_radius=24,
                             content_padding=ft.Padding.symmetric(horizontal=16, vertical=10),
                             multiline=True, min_lines=1, max_lines=5, shift_enter=True)

    def status_icon(msg):
        if msg["dir"] != "out":
            return None
        s = msg.get("status")
        if s == "sending":
            return ft.ProgressRing(width=10, height=10, stroke_width=1.5)
        if s == "failed":
            return ft.Icon(ft.Icons.ERROR_OUTLINE, size=14, color=ft.Colors.ERROR, tooltip="Not delivered")
        return ft.Icon(ft.Icons.DONE_ALL, size=14, color=ft.Colors.PRIMARY, tooltip="Delivered")

    def show_full_image(path: str):
        try:
            data = Path(path).read_bytes()
        except OSError:
            return toast("Image file not found")
        page.show_dialog(ft.AlertDialog(
            content=ft.Image(src=data, fit=ft.BoxFit.CONTAIN),
            content_padding=6,
            actions=[ft.TextButton("Close", on_click=lambda _: page.pop_dialog())]))

    def bubble(msg) -> ft.Control:
        mine = msg["dir"] == "out"
        parts = []
        if not mine and state["chat"] == ALL:
            parts.append(ft.Text(msg.get("from_name", ""), size=12, weight=ft.FontWeight.BOLD,
                                 color=ft.Colors.PRIMARY))
        if msg["kind"] == "image":
            try:
                img = ft.Image(src=Path(msg["file"]).read_bytes(), width=230, fit=ft.BoxFit.CONTAIN,
                               border_radius=10)
            except OSError:
                img = ft.Text("[image missing]", italic=True)
            parts.append(ft.GestureDetector(img, on_tap=lambda e, p=msg["file"]: show_full_image(p)))
        else:
            parts.append(ft.Text(msg["text"], selectable=True))
        meta = [ft.Text(fmt_time(msg["ts"]), size=10, color=ft.Colors.ON_SURFACE_VARIANT)]
        icon = status_icon(msg)
        if icon:
            meta.append(icon)
        parts.append(ft.Row(meta, spacing=4, tight=True))
        box = ft.Container(
            ft.Column(parts, spacing=4, tight=True,
                      horizontal_alignment=ft.CrossAxisAlignment.END if mine else ft.CrossAxisAlignment.START),
            bgcolor=ft.Colors.PRIMARY_CONTAINER if mine else ft.Colors.SURFACE_CONTAINER_HIGH,
            padding=ft.Padding.symmetric(horizontal=12, vertical=8),
            border_radius=ft.BorderRadius.only(
                top_left=16, top_right=16,
                bottom_left=16 if mine else 4, bottom_right=4 if mine else 16),
        )
        return ft.Row([ft.Container(box, max_width=320)],
                      alignment=ft.MainAxisAlignment.END if mine else ft.MainAxisAlignment.START)

    def update_chat_header():
        chat = state["chat"]
        chat_title.value = peer_name(chat)
        if chat == ALL:
            n = sum(1 for p in node.peers.values() if p.online)
            chat_status.value = f"{n} device(s) online"
        else:
            p = node.peers.get(chat)
            chat_status.value = f"online  •  {p.ip}" if (p and p.online) else "offline"

    def render_chat():
        chat_list.controls = [bubble(m) for m in history.get(state["chat"])]

    chat_view = ft.View(
        route="/chat",
        padding=0,
        appbar=ft.AppBar(title=ft.Column([chat_title, chat_status], spacing=0, tight=True)),
        controls=[
            chat_list,
            ft.Container(
                ft.Row([
                    ft.IconButton(ft.Icons.IMAGE_OUTLINED, tooltip="Send a photo", on_click=lambda e: pick_image()),
                    input_box,
                    ft.IconButton(ft.Icons.SEND, tooltip="Send", on_click=lambda e: send_text()),
                ], vertical_alignment=ft.CrossAxisAlignment.END),
                padding=ft.Padding.only(left=4, right=4, bottom=8, top=4),
            ),
        ],
    )

    def open_chat(pid: str):
        state["chat"] = pid
        unread[pid] = 0
        update_chat_header()
        render_chat()
        if chat_view not in page.views:
            page.views.append(chat_view)
        page.update()

    def close_chat():
        state["chat"] = None
        if chat_view in page.views:
            page.views.remove(chat_view)
        refresh_people()
        page.update()

    page.on_view_pop = lambda e: close_chat()

    # ---------- sending ----------
    def targets_for(chat: str) -> list[str]:
        if chat == ALL:
            return [p.id for p in node.peers.values() if p.online]
        return [chat]

    async def deliver(chat: str, msg: dict, send_one):
        targets = targets_for(chat)
        if not targets:
            msg["status"] = "failed"
        else:
            results = await asyncio.gather(*(send_one(pid) for pid in targets))
            msg["status"] = "sent" if all(results) else "failed"
        history.save(chat)
        if state["chat"] == chat:
            render_chat()
        if msg["status"] == "failed":
            toast("Couldn't deliver — is the other device online?" if chat != ALL
                  else "Not delivered to everyone")
        page.update()

    def send_text():
        text = (input_box.value or "").strip()
        chat = state["chat"]
        if not text or chat is None:
            return
        input_box.value = ""
        msg = {"id": uuid.uuid4().hex, "dir": "out", "kind": "text", "text": text,
               "ts": time.time(), "status": "sending"}
        history.add(chat, msg)
        chat_list.controls.append(bubble(msg))
        page.update()
        page.run_task(deliver, chat, msg,
                      lambda pid: node.send_text(pid, text, to_all=(chat == ALL)))

    input_box.on_submit = lambda e: send_text()

    async def pick_image():
        chat = state["chat"]
        files = await picker.pick_files(file_type=ft.FilePickerFileType.IMAGE,
                                        allow_multiple=True, with_data=True)
        for f in files or []:
            data = f.bytes
            if data is None and f.path:
                data = Path(f.path).read_bytes()
            if not data:
                continue
            if len(data) > MAX_FILE_BYTES:
                toast(f"{f.name} is too big (max 25 MB)")
                continue
            path = IMG_DIR / f"{int(time.time() * 1000)}_{safe_name(f.name)}"
            path.write_bytes(data)
            msg = {"id": uuid.uuid4().hex, "dir": "out", "kind": "image", "file": str(path),
                   "ts": time.time(), "status": "sending"}
            history.add(chat, msg)
            if state["chat"] == chat:
                chat_list.controls.append(bubble(msg))
            page.update()
            page.run_task(deliver, chat, msg,
                          lambda pid, n=f.name, d=data: node.send_image(pid, n, d, to_all=(chat == ALL)))

    # ---------- receiving ----------
    def on_message(pid: str, header: dict, payload: bytes):
        chat = ALL if header.get("to_all") else pid
        msg = {"id": header.get("msg_id") or uuid.uuid4().hex, "dir": "in",
               "from_name": header.get("name", ""), "ts": time.time()}
        if header.get("type") == "image":
            path = IMG_DIR / f"{int(time.time() * 1000)}_{safe_name(header.get('filename', 'image.jpg'))}"
            path.write_bytes(payload)
            msg.update(kind="image", file=str(path))
        else:
            msg.update(kind="text", text=header.get("text", ""))
        history.add(chat, msg)

        if state["chat"] == chat:
            chat_list.controls.append(bubble(msg))
        else:
            unread[chat] = unread.get(chat, 0) + 1
            preview = "Photo" if msg["kind"] == "image" else msg["text"][:60]
            toast(f"{header.get('name', 'Someone')}: {preview}")
            refresh_people()
        page.update()

    def on_peers_changed():
        refresh_people()
        if state["chat"]:
            update_chat_header()
        page.update()

    node.on_message = on_message
    node.on_peers_changed = on_peers_changed

    # ---------- start ----------
    page.views.clear()
    page.views.append(home)
    try:
        await node.start()
    except OSError as ex:
        page.show_dialog(ft.AlertDialog(
            title=ft.Text("Network error"),
            content=ft.Text(f"Couldn't open the network ports.\n\n{ex}\n\n"
                            "Close other copies of LAN Messenger and try again.")))
    refresh_people()
    page.update()

    async def _shutdown(e=None):
        node.stop()
    page.on_close = _shutdown

    if first_run:
        rename_dialog()


if __name__ == "__main__":
    ft.run(main)

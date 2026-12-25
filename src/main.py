"""
LAN Messenger - chat and share photos, videos, PDFs and any file with every device on the same Wi-Fi.
No internet, no server, no account, no chat history. Works like IP Messenger.
Messages live only while the app is open. Received files are kept in a temporary folder
(wiped on every start and exit) and are saved only when you tap Save.
Everything is end-to-end encrypted (X25519 + AES-256-GCM) between verified devices.

Run on PC:     flet run src/main.py      (or: python src/main.py)
Build APK:     flet build apk
"""

import asyncio
import json
import mimetypes
import os
import shutil
import socket
import subprocess
import sys
import time
import uuid
from pathlib import Path

import flet as ft

import crypto
import installer
import updates
from build_info import BUILD
from net import MAX_FILE_BYTES, TCP_PORT, UDP_PORT, LanNode, local_ip

ALL = "__everyone__"
SEED = ft.Colors.INDIGO

# ---------------- storage ----------------
DATA_DIR = Path(os.getenv("FLET_APP_STORAGE_DATA") or (Path.home() / ".lan-messenger"))
ON_ANDROID = installer.available()
# received files wait here until you tap Save; wiped on every start and exit
TEMP_DIR = DATA_DIR / "temp"


def wipe_temp():
    shutil.rmtree(TEMP_DIR, ignore_errors=True)
    TEMP_DIR.mkdir(parents=True, exist_ok=True)


DATA_DIR.mkdir(parents=True, exist_ok=True)
wipe_temp()

IMAGE_EXT = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".heic", ".heif"}
VIDEO_EXT = {".mp4", ".mkv", ".mov", ".avi", ".webm", ".3gp", ".m4v"}
SETTINGS = DATA_DIR / "settings.json"
TRUST = DATA_DIR / "trust.json"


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
    keep = "".join(c for c in name if c.isalnum() or c in "._- ").strip(" .")
    return keep[-80:] or "file"


def kind_of(name: str) -> str:
    ext = Path(name).suffix.lower()
    return "image" if ext in IMAGE_EXT else "video" if ext in VIDEO_EXT else "file"


def mime_of(name: str) -> str:
    return mimetypes.guess_type(name)[0] or "application/octet-stream"


def human_size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit in ("B", "KB") else f"{n:.1f} {unit}"
        n /= 1024


def unique_path(folder: Path, name: str) -> Path:
    name = safe_name(name)
    p = folder / name
    stem, ext = p.stem, p.suffix
    i = 1
    while p.exists():
        p = folder / f"{stem} ({i}){ext}"
        i += 1
    return p


def file_icon(name: str, kind: str):
    ext = Path(name).suffix.lower()
    if kind == "video":
        return ft.Icons.MOVIE
    if kind == "image":
        return ft.Icons.IMAGE
    if ext == ".pdf":
        return ft.Icons.PICTURE_AS_PDF
    if ext in {".mp3", ".m4a", ".wav", ".aac", ".ogg", ".opus"}:
        return ft.Icons.AUDIOTRACK
    if ext in {".zip", ".rar", ".7z"}:
        return ft.Icons.FOLDER_ZIP
    if ext == ".apk":
        return ft.Icons.ANDROID
    if ext in {".doc", ".docx", ".txt", ".xls", ".xlsx", ".ppt", ".pptx", ".csv"}:
        return ft.Icons.DESCRIPTION
    return ft.Icons.INSERT_DRIVE_FILE


class History:
    """Chat messages for this session only: kept in memory, never written to disk."""

    def __init__(self):
        self._chats: dict[str, list] = {}

    def get(self, chat: str) -> list:
        return self._chats.setdefault(chat, [])

    def add(self, chat: str, msg: dict):
        msgs = self.get(chat)
        msgs.append(msg)
        del msgs[:-300]

    def save(self, chat: str):
        pass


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
    if "key" not in settings:                      # this device's private key, never leaves it
        settings["key"] = crypto.Identity().private_b64()
    save_json(SETTINGS, settings)
    try:
        os.chmod(SETTINGS, 0o600)
    except OSError:
        pass

    identity = crypto.Identity(settings["key"])
    node = LanNode(settings["id"], settings["name"], identity, load_json(TRUST, {}))
    node.recv_dir = str(TEMP_DIR)
    sharer = ft.Share()
    launcher = ft.UrlLauncher()
    incoming: dict[str, dict] = {}            # msg_id -> {"done", "total", "name"} while receiving
    if ON_ANDROID:
        installer.cleanup()
    history = History()
    unread: dict[str, int] = {}
    state = {"chat": None}                     # chat open right now (None = people list)
    picker = ft.FilePicker()

    # ---------- helpers ----------
    def peer_name(pid: str) -> str:
        if pid == ALL:
            return "Everyone"
        p = node.peers.get(pid)
        return p.name if p else node.trust.get(pid, {}).get("name") or "Unknown"

    def toast(text: str):
        # floats above the message box (bottom margin), so it never blocks typing or the Send button
        page.show_dialog(ft.SnackBar(ft.Text(text), duration=3000, behavior=ft.SnackBarBehavior.FLOATING,
                                     margin=ft.Margin.only(left=12, right=12, bottom=80),
                                     dismiss_direction=ft.DismissDirection.HORIZONTAL))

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
        my_info.value = f"You: {node.my_name}  •  {local_ip()}"
        online = sorted([p for p in node.peers.values() if p.online], key=lambda p: p.name.lower())

        def tile(pid, title, subtitle, is_online, everyone=False):
            count = unread.get(pid, 0)
            last = history.get(pid)[-1] if history.get(pid) else None
            preview = subtitle
            if last:
                preview = ("You: " if last["dir"] == "out" else "") + preview_of(last)
            badges = []
            if not everyone:
                if node.key_changed(pid):
                    badges.append(ft.Icon(ft.Icons.GPP_BAD, color=ft.Colors.ERROR, size=20,
                                          tooltip="Security key changed - verify again"))
                    preview = "Security key changed - tap to verify again"
                elif node.is_trusted(pid):
                    badges.append(ft.Icon(ft.Icons.LOCK, color=ft.Colors.PRIMARY, size=16,
                                          tooltip="Verified - end-to-end encrypted"))
                else:
                    badges.append(ft.Text("Verify", size=12, color=ft.Colors.PRIMARY, weight=ft.FontWeight.BOLD))
                    if not last:
                        preview = "Not verified yet - tap to verify"
            if count:
                badges.append(ft.Container(
                    ft.Text(str(count), size=12, color=ft.Colors.ON_PRIMARY, weight=ft.FontWeight.BOLD),
                    bgcolor=ft.Colors.PRIMARY, border_radius=12,
                    padding=ft.Padding.symmetric(horizontal=8, vertical=2)))
            return ft.ListTile(
                leading=avatar(title, is_online, everyone),
                title=ft.Text(title, weight=ft.FontWeight.W_600),
                subtitle=ft.Text(preview, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
                trailing=ft.Row(badges, tight=True, spacing=8) if badges else None,
                on_click=lambda e, pid=pid: open_chat(pid),
            )

        n_ok = sum(1 for p in online if node.is_trusted(p.id))
        items = [tile(ALL, "Everyone", f"{n_ok} verified device(s) online", True, everyone=True)]
        if online:
            items.append(section("Online"))
            items += [tile(p.id, p.name, f"{p.ip}  •  online", True) for p in online]
        # devices that went offline but have messages in this session stay listed until the app closes
        gone = sorted([p for p in node.peers.values() if not p.online and history.get(p.id)],
                      key=lambda p: p.name.lower())
        if gone:
            items.append(section("Offline"))
            items += [tile(p.id, p.name, "offline", False) for p in gone]
        if not online and not gone:
            items.append(ft.Container(
                ft.Column([
                    ft.Icon(ft.Icons.WIFI_FIND, size=48, color=ft.Colors.ON_SURFACE_VARIANT),
                    ft.Text("Looking for devices on this Wi-Fi…", text_align=ft.TextAlign.CENTER),
                    ft.Text("Open LAN Messenger on another phone or PC connected to the same Wi-Fi.",
                            size=12, color=ft.Colors.ON_SURFACE_VARIANT, text_align=ft.TextAlign.CENTER),
                ], horizontal_alignment=ft.CrossAxisAlignment.CENTER, spacing=8),
                padding=30))
        people_list.controls = items

    def preview_of(m) -> str:
        return {"image": "Photo", "video": "Video"}.get(m["kind"]) or (
            f"File: {m.get('name', '')}" if m["kind"] == "file" else m.get("text", ""))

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

    async def connection_check(e=None):
        lines = ft.Column(spacing=6, tight=True, scroll=ft.ScrollMode.AUTO)

        def row(ok, title, detail=""):
            icon = ft.Icon(ft.Icons.CHECK_CIRCLE if ok else (ft.Icons.ERROR if ok is False else ft.Icons.INFO),
                           size=18, color=ft.Colors.GREEN if ok else (ft.Colors.ERROR if ok is False else ft.Colors.PRIMARY))
            lines.controls.append(ft.Row([icon, ft.Column([ft.Text(title, size=13, weight=ft.FontWeight.W_600),
                                                           ft.Text(detail, size=12, color=ft.Colors.ON_SURFACE_VARIANT)]
                                                          if detail else [ft.Text(title, size=13, weight=ft.FontWeight.W_600)],
                                                          spacing=0, expand=True)],
                                         vertical_alignment=ft.CrossAxisAlignment.START))

        ip = local_ip()
        row(not ip.startswith("127."), f"This device: {ip}",
            "Connected to a network" if not ip.startswith("127.") else "No Wi-Fi network found - connect to Wi-Fi")
        row(node.tcp_port == TCP_PORT, f"Listening for messages on port {node.tcp_port}",
            "" if node.tcp_port == TCP_PORT else f"Port {TCP_PORT} was busy; another copy of the app may be open")
        page.show_dialog(ft.AlertDialog(title=ft.Text("Connection check"),
                                        content=ft.Container(lines, width=340, height=360),
                                        actions=[ft.FilledButton("Close", on_click=lambda _: page.pop_dialog())]))
        page.update()
        online = [p for p in node.peers.values() if p.online]
        if not online:
            row(False, "No other devices found",
                "Open the app on the other device. Both must be on the same Wi-Fi (not a guest network). "
                "Try 'Add device by IP'.")
        for p in online:
            r = await node.probe(p.id)
            trusted = node.is_trusted(p.id)
            detail = f"{p.ip}:{p.tcp_port} - " + ("can connect" if r == "ok" else r)
            if r == "ok" and node.key_changed(p.id):
                detail += " - security key changed: open the chat and verify again"
            elif r == "ok" and not trusted:
                detail += " - not verified yet (open the chat and verify the code)"
            if r != "ok":
                detail += (". If it's a Windows PC: allow LAN Messenger / Python in Windows Firewall "
                           "and set the Wi-Fi to 'Private network'.")
            row(r == "ok" and trusted if r == "ok" else False, p.name, detail)
            page.update()
        if node.last_error:
            row(None, "Last sending error", node.last_error)
        page.update()

    def about_dialog(e=None):
        page.show_dialog(ft.AlertDialog(
            title=ft.Text("LAN Messenger"),
            content=ft.Text(f"Build {BUILD or 'dev'}\n\nShare messages, photos, videos and files over Wi-Fi. "
                            "No internet or server. Everything is end-to-end encrypted between verified devices.\n\n"
                            "Nothing is stored: messages disappear when you close the app, and files are "
                            "saved only when you tap Save."),
            actions=[ft.TextButton("Check for updates",
                                   on_click=lambda e: (page.pop_dialog(),
                                                       page.run_task(updates.check, page, toast, launcher, True))),
                     ft.FilledButton("Close", on_click=lambda e: page.pop_dialog())]))

    home = ft.View(
        route="/",
        padding=0,
        appbar=ft.AppBar(
            title=ft.Column([ft.Text("LAN Messenger", weight=ft.FontWeight.BOLD), my_info], spacing=0, tight=True),
            actions=[
                ft.IconButton(ft.Icons.REFRESH, tooltip="Search again", on_click=rescan),
                ft.PopupMenuButton(items=[
                    ft.PopupMenuItem(content="Add device by IP", icon=ft.Icons.ADD_LINK, on_click=add_ip_dialog),
                    ft.PopupMenuItem(content="Change your name", icon=ft.Icons.EDIT, on_click=rename_dialog),
                    ft.PopupMenuItem(content="Connection check", icon=ft.Icons.NETWORK_CHECK,
                                     on_click=lambda e: page.run_task(connection_check)),
                    ft.PopupMenuItem(content="Check for updates", icon=ft.Icons.SYSTEM_UPDATE,
                                     on_click=lambda e: page.run_task(updates.check, page, toast, launcher, True)),
                    ft.PopupMenuItem(content="About", icon=ft.Icons.INFO_OUTLINE, on_click=about_dialog),
                ]),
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
            pr = msg.get("progress")
            if pr is not None and msg["kind"] != "text":
                return ft.Text(f"{int(pr * 100)}%", size=10, color=ft.Colors.ON_SURFACE_VARIANT)
            return ft.ProgressRing(width=10, height=10, stroke_width=1.5)
        if s == "failed":
            return ft.Icon(ft.Icons.ERROR_OUTLINE, size=14, color=ft.Colors.ERROR, tooltip="Not delivered")
        return ft.Icon(ft.Icons.DONE_ALL, size=14, color=ft.Colors.PRIMARY, tooltip="Delivered")

    def open_file(msg):
        path = msg.get("file", "")
        if not path or not os.path.exists(path):
            return toast("That file isn't on this device anymore")
        try:
            if ON_ANDROID:
                installer.open_file(path, mime_of(path))
            elif sys.platform.startswith("win"):
                os.startfile(path)                           # opens with the default Windows app
            elif sys.platform == "darwin":
                subprocess.Popen(["open", path])
            else:
                subprocess.Popen(["xdg-open", path])
        except Exception as ex:
            toast(f"No app found to open this file ({type(ex).__name__})")

    async def save_file(msg):
        """Save a received file where the user chooses. Only then is it kept."""
        path = msg.get("file", "")
        if not path or not os.path.exists(path):
            return toast("That file is gone - files are only kept until the app closes")
        name = msg.get("name") or Path(path).name
        try:
            if ON_ANDROID:
                if os.path.getsize(path) > 300 * 1024 * 1024:
                    # very big videos: hand them to Android's share sheet ("Save to Files", Drive...)
                    await sharer.share_files([ft.ShareFile(path=path, mime_type=mime_of(name), name=name)])
                    return
                data = await asyncio.to_thread(Path(path).read_bytes)
                dest = await picker.save_file(file_name=name, src_bytes=data)
                if not dest:
                    return
            else:
                dest = await picker.save_file(file_name=name, initial_directory=str(Path.home() / "Downloads"))
                if not dest:
                    return
                await asyncio.to_thread(shutil.copyfile, path, dest)
        except Exception as ex:
            return toast(f"Couldn't save ({type(ex).__name__})")
        msg["saved"] = True
        toast(f"Saved {name}")
        render_chat()
        page.update()

    def bubble(msg) -> ft.Control:
        mine = msg["dir"] == "out"
        parts = []
        if not mine and state["chat"] == ALL:
            parts.append(ft.Text(msg.get("from_name", ""), size=12, weight=ft.FontWeight.BOLD,
                                 color=ft.Colors.PRIMARY))
        if msg["kind"] == "text":
            parts.append(ft.Text(msg["text"], selectable=True))
        else:
            fpath = msg.get("file", "")
            exists = bool(fpath) and os.path.exists(fpath)
            thumb = msg.get("thumb") or fpath
            if msg["kind"] == "image" and thumb and os.path.exists(thumb) and os.path.getsize(thumb) < 20_000_000:
                try:
                    parts.append(ft.GestureDetector(
                        ft.Image(src=Path(thumb).read_bytes(), width=230, fit=ft.BoxFit.CONTAIN, border_radius=10),
                        on_tap=lambda e, m=msg: open_file(m)))
                except OSError:
                    pass
            name = msg.get("name") or Path(fpath).name
            info = human_size(msg.get("size", 0))
            parts.append(ft.Row([
                ft.Icon(file_icon(name, msg["kind"]), size=30, color=ft.Colors.PRIMARY),
                ft.Column([ft.Text(name, size=13, weight=ft.FontWeight.W_600, max_lines=2,
                                   overflow=ft.TextOverflow.ELLIPSIS),
                           ft.Text(info, size=11, color=ft.Colors.ON_SURFACE_VARIANT)], spacing=0, expand=True),
            ], spacing=8, width=240))
            if msg.get("status") == "sending" and msg.get("progress") is not None:
                parts.append(ft.ProgressBar(value=msg["progress"], width=240))
            if exists and not mine:
                saved = msg.get("saved")
                parts.append(ft.Row([
                    ft.TextButton("Open", icon=ft.Icons.OPEN_IN_NEW, on_click=lambda e, m=msg: open_file(m)),
                    ft.TextButton("Saved" if saved else "Save", icon=ft.Icons.CHECK if saved else ft.Icons.DOWNLOAD,
                                  on_click=lambda e, m=msg: page.run_task(save_file, m)),
                ], spacing=0, tight=True))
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

    # ---------- verification (safety code) ----------
    verify_title = ft.Text(weight=ft.FontWeight.BOLD, size=16)
    verify_text = ft.Text(size=13, text_align=ft.TextAlign.CENTER)
    verify_code = ft.Text(size=26, weight=ft.FontWeight.BOLD, font_family="monospace",
                          selectable=True, text_align=ft.TextAlign.CENTER)
    verify_icon = ft.Icon(ft.Icons.SHIELD_OUTLINED, size=36, color=ft.Colors.PRIMARY)

    def trust_current(e=None):
        pid = state["chat"]
        if pid and pid != ALL and node.pub_for(pid):
            node.set_trusted(pid, True)
            update_chat_header()
            toast("Verified. Messages with this device are end-to-end encrypted.")
            page.update()

    verify_panel = ft.Container(
        ft.Column([
            verify_icon, verify_title, verify_text, verify_code,
            ft.FilledButton("Codes match - trust this device", icon=ft.Icons.VERIFIED_USER,
                            on_click=trust_current),
            ft.Text("If the codes are different, don't trust it: someone may be pretending to be that device.",
                    size=11, color=ft.Colors.ON_SURFACE_VARIANT, text_align=ft.TextAlign.CENTER),
        ], horizontal_alignment=ft.CrossAxisAlignment.CENTER, spacing=10, tight=True),
        padding=20, margin=12, border_radius=16, bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
        visible=False,
    )

    def show_code_dialog(e=None):
        pid = state["chat"]
        if not pid or pid == ALL:
            return

        def untrust(_):
            node.set_trusted(pid, False)
            page.pop_dialog()
            update_chat_header()
            page.update()

        page.show_dialog(ft.AlertDialog(
            title=ft.Text("Encryption"),
            content=ft.Column([
                ft.Text("Messages and photos with this device are end-to-end encrypted "
                        "(X25519 + AES-256-GCM). Only your two devices can read them."),
                ft.Text("Safety code (should match on the other device):", size=12),
                ft.Text(node.safety_code(pid) or "-", size=22, weight=ft.FontWeight.BOLD,
                        font_family="monospace", selectable=True),
            ], tight=True, spacing=10),
            actions=[ft.TextButton("Stop trusting", on_click=untrust),
                     ft.FilledButton("Close", on_click=lambda _: page.pop_dialog())]))

    security_btn = ft.IconButton(ft.Icons.LOCK, tooltip="Encryption details", on_click=show_code_dialog)

    def update_chat_header():
        chat = state["chat"]
        chat_title.value = peer_name(chat)
        if chat == ALL:
            n = sum(1 for p in node.peers.values() if p.online and node.is_trusted(p.id))
            chat_status.value = f"{n} verified device(s) online  •  encrypted"
            verify_panel.visible = False
            input_row.visible = True
            security_btn.visible = False
            return
        p = node.peers.get(chat)
        where = f"online  •  {p.ip}" if (p and p.online) else "offline"
        changed = node.key_changed(chat)
        trusted = node.is_trusted(chat)
        code = node.safety_code(chat)
        security_btn.visible = trusted
        if trusted:
            chat_status.value = f"{where}  •  encrypted"
            verify_panel.visible = False
            input_row.visible = True
            return
        input_row.visible = False
        verify_panel.visible = True
        chat_status.value = where
        if not code:
            verify_icon.name = ft.Icons.SHIELD_OUTLINED
            verify_icon.color = ft.Colors.PRIMARY
            verify_title.value = "Waiting for this device"
            verify_text.value = "Open LAN Messenger on that device so the two can exchange keys."
            verify_code.value = ""
        elif changed:
            verify_icon.name = ft.Icons.GPP_BAD
            verify_icon.color = ft.Colors.ERROR
            verify_title.value = "Security key changed"
            verify_text.value = (f"{peer_name(chat)} now has a different key. This happens if the app was "
                                 "reinstalled - or if someone is pretending to be it. Check the code on that "
                                 "device before trusting it again.")
            verify_code.value = code
        else:
            verify_icon.name = ft.Icons.SHIELD_OUTLINED
            verify_icon.color = ft.Colors.PRIMARY
            verify_title.value = f"Verify {peer_name(chat)}"
            verify_text.value = (f"Open this chat on {peer_name(chat)} too. If both screens show the same code, "
                                 "tap the button on both devices.")
            verify_code.value = code

    def render_chat():
        chat_list.controls = [bubble(m) for m in history.get(state["chat"])]

    input_row = ft.Container(
        ft.Row([
            ft.IconButton(ft.Icons.PHOTO_LIBRARY_OUTLINED, tooltip="Send photos or videos",
                          on_click=lambda e: page.run_task(pick_files, True)),
            ft.IconButton(ft.Icons.ATTACH_FILE, tooltip="Send any file (PDF, documents...)",
                          on_click=lambda e: page.run_task(pick_files, False)),
            input_box,
            ft.IconButton(ft.Icons.SEND, tooltip="Send", on_click=lambda e: send_text()),
        ], vertical_alignment=ft.CrossAxisAlignment.END),
        padding=ft.Padding.only(left=4, right=4, bottom=8, top=4),
    )

    chat_view = ft.View(
        route="/chat",
        padding=0,
        appbar=ft.AppBar(title=ft.Column([chat_title, chat_status], spacing=0, tight=True),
                         actions=[security_btn]),
        controls=[chat_list, verify_panel, input_row],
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
            return [p.id for p in node.peers.values() if p.online and node.is_trusted(p.id)]
        return [chat]

    async def deliver(chat: str, msg: dict, send_one):
        targets = targets_for(chat)
        results = await asyncio.gather(*(send_one(pid) for pid in targets)) if targets else []
        msg["status"] = "sent" if results and all(r == "ok" for r in results) else "failed"
        history.save(chat)
        if state["chat"] == chat:
            render_chat()
        if msg["status"] == "failed":
            if not targets:
                toast("No verified devices online" if chat == ALL else "This device isn't verified")
            elif "untrusted" in results:
                toast("Not delivered: the other device hasn't verified you yet. "
                      "Ask them to open your chat and tap 'Codes match'.")
            elif "key_changed" in results:
                toast("Not delivered: the other device sees a different key for you. Verify again on both devices.")
            elif chat == ALL:
                toast(f"Delivered to {results.count('ok')} of {len(results)} devices")
            else:
                toast("Couldn't deliver - is the other device online?")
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

    last_draw = {"t": 0.0}

    def redraw_soon(chat):
        """Re-render the open chat at most ~4 times a second (for progress bars)."""
        now = time.time()
        if state["chat"] == chat and now - last_draw["t"] > 0.25:
            last_draw["t"] = now
            render_chat()
            page.update()

    async def pick_files(media: bool):
        chat = state["chat"]
        if chat is None:
            return
        files = await picker.pick_files(
            file_type=ft.FilePickerFileType.MEDIA if media else ft.FilePickerFileType.ANY,
            allow_multiple=True)
        for f in files or []:
            if not f.path or not os.path.exists(f.path):
                toast(f"Couldn't read {f.name}")
                continue
            size = os.path.getsize(f.path)
            if size == 0:
                continue
            if size > MAX_FILE_BYTES:
                toast(f"{f.name} is too big (max 2 GB)")
                continue
            kind = kind_of(f.name)
            msg = {"id": uuid.uuid4().hex, "dir": "out", "kind": kind, "name": f.name, "size": size,
                   "file": f.path, "ts": time.time(), "status": "sending", "progress": 0.0}
            history.add(chat, msg)
            if state["chat"] == chat:
                chat_list.controls.append(bubble(msg))
            page.update()

            def make_sender(m=msg, c=chat):
                def prog(done, total):
                    m["progress"] = done / total
                    redraw_soon(c)
                return lambda pid: node.send_file(pid, m["file"], m["name"], m["size"], m["kind"],
                                                  to_all=(c == ALL), progress=prog)
            page.run_task(deliver, chat, msg, make_sender())

    # ---------- receiving ----------
    def on_progress(pid: str, msg_id: str, done: int, total: int):
        now = time.time()
        info = incoming.setdefault(msg_id, {"t": 0.0})
        if done < total and now - info["t"] < 0.5:
            return
        info["t"] = now
        if state["chat"] in (pid, ALL):
            chat_status.value = f"Receiving a file… {int(done * 100 / total)}%  ({human_size(total)})"
            page.update()

    def on_message(pid: str, header: dict, path):
        chat = ALL if header.get("to_all") else pid
        msg = {"id": header.get("msg_id") or uuid.uuid4().hex, "dir": "in",
               "from_name": header.get("name", ""), "ts": time.time()}
        incoming.pop(msg["id"], None)
        if header.get("type") == "file" and path:
            name = safe_name(str(header.get("filename") or "file"))
            final = unique_path(TEMP_DIR, name)
            try:
                os.replace(path, final)
            except OSError:
                final = Path(path)
            msg.update(kind=kind_of(name), name=name, size=os.path.getsize(final), file=str(final))
        else:
            msg.update(kind="text", text=str(header.get("text", "")))
        history.add(chat, msg)
        if state["chat"]:
            update_chat_header()

        if state["chat"] == chat:
            chat_list.controls.append(bubble(msg))
        else:
            unread[chat] = unread.get(chat, 0) + 1
            toast(f"{header.get('name', 'Someone')}: {preview_of(msg)[:60]}")
            refresh_people()
        page.update()

    def on_peers_changed():
        refresh_people()
        if state["chat"]:
            update_chat_header()
        page.update()

    def on_request(pid: str, reason: str):
        name = peer_name(pid) if pid in node.peers else "A device"
        if reason == "key_changed":
            toast(f"{name}'s security key changed. Its message was blocked - open the chat to verify.")
        else:
            toast(f"{name} wants to send you a message. Open their chat and verify the code first.")
        refresh_people()
        if state["chat"] == pid:
            update_chat_header()
        page.update()

    node.on_message = on_message
    node.on_progress = on_progress
    node.on_peers_changed = on_peers_changed
    node.on_request = on_request
    node.on_trust_changed = lambda: save_json(TRUST, node.trust)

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
        wipe_temp()
    page.on_close = _shutdown

    if first_run:
        rename_dialog()
    else:
        page.run_task(updates.check, page, toast, launcher)


if __name__ == "__main__":
    ft.run(main)

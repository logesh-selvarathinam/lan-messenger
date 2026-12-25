"""
In-app updates: the app asks GitHub for the newest release of this (public) repo.
If its build number is higher than ours, it offers to download the right APK with a
progress bar and opens Android's own "Update" screen. Chat history and keys are kept,
because every build is signed with the same key.
On a Windows PC it downloads the new setup file, runs it (it closes the app, installs and
reopens it). If the app isn't installed with the setup file, it opens the release page instead.
"""

import asyncio
import json
import os
import platform
import ssl
import subprocess
import sys
import tempfile
import urllib.request

import flet as ft

import installer
from build_info import BUILD

REPO = "logesh-selvarathinam/lan-messenger"
API = f"https://api.github.com/repos/{REPO}/releases/latest"
PAGE = f"https://github.com/{REPO}/releases/latest"


def _ctx():
    try:
        import certifi  # Android's Python has no CA store of its own
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


def _latest() -> dict:
    req = urllib.request.Request(API, headers={"Accept": "application/vnd.github+json",
                                               "User-Agent": "LanMessenger-updater"})
    with urllib.request.urlopen(req, timeout=15, context=_ctx()) as r:
        return json.loads(r.read().decode("utf-8"))


def _build_of(tag: str) -> int:
    try:
        return int(str(tag).rsplit("-", 1)[-1])
    except ValueError:
        return 0


def _is_32bit() -> bool:
    m = (platform.machine() or "").lower()
    return m.startswith("arm") and "64" not in m


ON_WINDOWS = sys.platform.startswith("win")


def _installed_with_setup() -> bool:
    """True when running from the installed app (it has an Inno Setup uninstaller next to it)."""
    if not ON_WINDOWS:
        return False
    folders = {os.path.dirname(os.path.abspath(sys.executable))}
    if sys.argv and sys.argv[0]:
        folders.add(os.path.dirname(os.path.abspath(sys.argv[0])))
    for env in ("ProgramFiles", "ProgramFiles(x86)"):
        if os.environ.get(env):
            folders.add(os.path.join(os.environ[env], "LAN Messenger"))
    for folder in folders:
        try:
            if any(n.lower().startswith("unins") and n.lower().endswith(".exe") for n in os.listdir(folder)):
                return True
        except OSError:
            pass
    return False


def _pick_setup(rel: dict):
    for a in rel.get("assets", []):
        if a.get("name", "").lower().endswith(".exe") and "setup" in a["name"].lower():
            return a
    return None


def _download(url, path, progress):
    req = urllib.request.Request(url, headers={"User-Agent": "LanMessenger-updater"})
    with urllib.request.urlopen(req, timeout=60, context=_ctx()) as r, open(path, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        done = 0
        while True:
            chunk = r.read(256 * 1024)
            if not chunk:
                break
            f.write(chunk)
            done += len(chunk)
            progress(done, total)


def _pick_asset(rel: dict):
    apks = [a for a in rel.get("assets", []) if a.get("name", "").endswith(".apk")]
    want_32 = _is_32bit()
    for a in apks:
        if ("32bit" in a["name"]) == want_32:
            return a
    return apks[0] if apks else None


async def check(page: ft.Page, toast, launcher: ft.UrlLauncher, manual=False):
    if not BUILD and not manual:
        return                                    # running from source: don't nag
    try:
        rel = await asyncio.to_thread(_latest)
    except Exception:
        if manual:
            toast("Couldn't check for updates. Are you connected to the internet?")
        return
    latest = _build_of(rel.get("tag_name", ""))
    if latest <= BUILD:
        if manual:
            toast(f"You're on the latest version (build {BUILD})")
        return
    asset = _pick_setup(rel) if ON_WINDOWS else _pick_asset(rel)
    notes = [ln.strip("-* ").strip() for ln in (rel.get("body") or "").splitlines() if ln.strip()][:8]

    async def update(e):
        page.pop_dialog()
        if installer.available() and asset:
            await _install_in_app(page, toast, launcher, asset)
        elif ON_WINDOWS and asset and _installed_with_setup():
            await _install_windows(page, toast, launcher, asset)
        else:
            await launcher.launch_url(PAGE)

    size = f"  •  {asset['size'] / 1048576:.0f} MB" if asset else ""
    body = [ft.Text(f"Build {latest}{size}  (you have build {BUILD})", size=12,
                    color=ft.Colors.ON_SURFACE_VARIANT)]
    body += [ft.Row([ft.Icon(ft.Icons.CHECK_CIRCLE, size=16, color=ft.Colors.GREEN),
                     ft.Text(x, size=13, expand=True)], spacing=8,
                    vertical_alignment=ft.CrossAxisAlignment.START) for x in notes]
    body.append(ft.Text("Your chats and verified devices are kept.", size=12,
                        color=ft.Colors.ON_SURFACE_VARIANT))
    page.show_dialog(ft.AlertDialog(
        title=ft.Text("Update available"),
        content=ft.Column(body, tight=True, spacing=8, width=320, scroll=ft.ScrollMode.AUTO),
        actions=[ft.TextButton("Later", on_click=lambda e: page.pop_dialog()),
                 ft.FilledButton("Update now", icon=ft.Icons.DOWNLOAD, on_click=update)]))


def _progress_dialog(page, title):
    bar = ft.ProgressBar(value=0)
    pct = ft.Text("0%", size=12)
    state = {"cancel": False, "p": -1}
    page.show_dialog(ft.AlertDialog(
        modal=True, title=ft.Text(title),
        content=ft.Column([ft.Text("Downloading the update…"), pct, bar], tight=True, spacing=10, width=300),
        actions=[ft.TextButton("Cancel", on_click=lambda e: state.update(cancel=True))]))

    def progress(done, total):
        if state["cancel"]:
            raise InterruptedError()
        p = int(done * 100 / total) if total else 0
        if p != state["p"]:
            state["p"] = p
            bar.value = p / 100 if total else None
            pct.value = f"{p}%  •  {done / 1048576:.1f} / {total / 1048576:.1f} MB"
            try:
                page.update()
            except Exception:
                pass
    return progress


async def _install_windows(page, toast, launcher, asset):
    progress = _progress_dialog(page, "Updating LAN Messenger")
    path = os.path.join(tempfile.gettempdir(), asset["name"])
    try:
        await asyncio.to_thread(_download, asset["browser_download_url"], path, progress)
    except InterruptedError:
        page.pop_dialog()
        return
    except Exception:
        page.pop_dialog()
        toast("Download failed. Opening the download page instead.")
        await launcher.launch_url(PAGE)
        return
    page.pop_dialog()
    page.show_dialog(ft.AlertDialog(modal=True, title=ft.Text("Installing…"),
                                    content=ft.Text("LAN Messenger will close and reopen in a moment.")))
    page.update()
    # /SILENT shows only a progress window; Windows asks once for permission (admin).
    subprocess.Popen([path, "/SILENT", "/SP-", "/NOCANCEL", "/CLOSEAPPLICATIONS"], close_fds=True)
    await asyncio.sleep(2)
    os._exit(0)                      # leave so the installer can replace the files


async def _install_in_app(page, toast, launcher, asset):
    link = asset["browser_download_url"]
    bar = ft.ProgressBar(value=0)
    pct = ft.Text("0%", size=12)
    status = ft.Text("Downloading the update…")
    state = {"cancel": False}
    dlg = ft.AlertDialog(modal=True, title=ft.Text("Updating LAN Messenger"),
                         content=ft.Column([status, pct, bar], tight=True, spacing=10, width=300),
                         actions=[ft.TextButton("Cancel", on_click=lambda e: state.update(cancel=True))])
    page.show_dialog(dlg)
    last = {"p": -1}

    def progress(done, total):
        if state["cancel"]:
            raise InterruptedError()
        p = int(done * 100 / total) if total else 0
        if p != last["p"]:
            last["p"] = p
            bar.value = p / 100 if total else None
            pct.value = f"{p}%  •  {done / 1048576:.1f} / {total / 1048576:.1f} MB"
            try:
                page.update()
            except Exception:
                pass

    try:
        path = await asyncio.to_thread(installer.apk_path)
        await asyncio.to_thread(installer.download, link, path, progress, _ctx())
    except InterruptedError:
        page.pop_dialog()
        return
    except Exception:
        page.pop_dialog()
        toast("Download failed. Opening it in the browser instead.")
        await launcher.launch_url(link)
        return
    page.pop_dialog()
    try:
        if not await asyncio.to_thread(installer.can_install):
            def go_install(e):
                try:
                    if installer.can_install():
                        installer.install(path)
                        page.pop_dialog()
                    else:
                        toast("Please allow 'Install unknown apps' for LAN Messenger first")
                        installer.open_unknown_sources_setting()
                except Exception:
                    page.pop_dialog()
            page.show_dialog(ft.AlertDialog(
                modal=True, title=ft.Text("One more step"),
                content=ft.Text("Allow LAN Messenger to install updates, then come back and tap Install."),
                actions=[ft.TextButton("Open settings",
                                       on_click=lambda e: installer.open_unknown_sources_setting()),
                         ft.FilledButton("Install", on_click=go_install)]))
            await asyncio.to_thread(installer.open_unknown_sources_setting)
            return
        await asyncio.to_thread(installer.install, path)
    except Exception:
        await launcher.launch_url(link)

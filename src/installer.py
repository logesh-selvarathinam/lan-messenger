"""(Adapted from Service Tracker.) In-app update install (Android): download the new APK inside the app, then open Android's own
"Install / Update" screen for it. No browser.

Uses pyjnius (Android Java APIs from Python, supported by Flet). The APK is shared with the system
installer through the FileProvider that Flet's Share feature (share_plus) already declares, so no
extra manifest entries are needed apart from the REQUEST_INSTALL_PACKAGES permission.
Any failure -> the caller falls back to the old browser download.
"""

import os
import urllib.request

APK_NAME = "LanMessenger-update.apk"
PROVIDER_SUFFIXES = (".flutter.share_provider", ".fileprovider", ".provider")


def available():
    return bool(os.getenv("MAIN_ACTIVITY_HOST_CLASS_NAME"))


def _activity():
    from jnius import autoclass
    return autoclass(os.getenv("MAIN_ACTIVITY_HOST_CLASS_NAME")).mActivity


def apk_path():
    """cache/share_plus/... is inside the folder share_plus's FileProvider is allowed to hand out."""
    act = _activity()
    folder = os.path.join(act.getCacheDir().getAbsolutePath(), "share_plus")
    os.makedirs(folder, exist_ok=True)
    return os.path.join(folder, APK_NAME)


def download(url, dest, progress=None, ctx=None):
    """Download with progress(done_bytes, total_bytes). Writes to a temp name, then renames."""
    tmp = dest + ".part"
    req = urllib.request.Request(url, headers={"User-Agent": "LanMessenger-updater"})
    with urllib.request.urlopen(req, timeout=30, context=ctx) as r, open(tmp, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        done = 0
        while True:
            chunk = r.read(256 * 1024)
            if not chunk:
                break
            f.write(chunk)
            done += len(chunk)
            if progress:
                progress(done, total)
    if total and os.path.getsize(tmp) != total:
        raise IOError("Download was cut off")
    with open(tmp, "rb") as f:
        if f.read(2) != b"PK":                      # an APK is a zip file
            raise IOError("Downloaded file is not an app")
    os.replace(tmp, dest)
    return dest


def can_install():
    """Android 8+: the user must allow 'Install unknown apps' for LAN Messenger once."""
    from jnius import autoclass
    act = _activity()
    if autoclass("android.os.Build$VERSION").SDK_INT < 26:
        return True
    return bool(act.getPackageManager().canRequestPackageInstalls())


def open_unknown_sources_setting():
    from jnius import autoclass
    act = _activity()
    Intent = autoclass("android.content.Intent")
    Settings = autoclass("android.provider.Settings")
    Uri = autoclass("android.net.Uri")
    i = Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES, Uri.parse("package:" + act.getPackageName()))
    i.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
    act.startActivity(i)


def install(path):
    """Open Android's installer for the downloaded APK."""
    from jnius import autoclass, cast
    act = _activity()
    Intent = autoclass("android.content.Intent")
    File = autoclass("java.io.File")
    FileProvider = autoclass("androidx.core.content.FileProvider")
    pkg = act.getPackageName()
    uri, last = None, None
    for suffix in PROVIDER_SUFFIXES:
        try:
            uri = FileProvider.getUriForFile(act, pkg + suffix, File(path))
            break
        except Exception as e:                      # authority not declared / path not covered
            last = e
    if uri is None:
        raise RuntimeError(f"No file provider: {last}")
    i = Intent(Intent.ACTION_VIEW)
    i.setDataAndType(uri, "application/vnd.android.package-archive")
    i.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION | Intent.FLAG_ACTIVITY_NEW_TASK)
    act.startActivity(i)


def open_file(path, mime="application/octet-stream"):
    """Open a received file (photo, video, PDF...) in the phone's own app for it."""
    import shutil
    from jnius import autoclass
    act = _activity()
    folder = os.path.join(act.getCacheDir().getAbsolutePath(), "share_plus")
    os.makedirs(folder, exist_ok=True)
    tmp = os.path.join(folder, os.path.basename(path))
    shutil.copyfile(path, tmp)
    Intent = autoclass("android.content.Intent")
    File = autoclass("java.io.File")
    FileProvider = autoclass("androidx.core.content.FileProvider")
    pkg = act.getPackageName()
    uri, last = None, None
    for suffix in PROVIDER_SUFFIXES:
        try:
            uri = FileProvider.getUriForFile(act, pkg + suffix, File(tmp))
            break
        except Exception as e:
            last = e
    if uri is None:
        raise RuntimeError(f"No file provider: {last}")
    i = Intent(Intent.ACTION_VIEW)
    i.setDataAndType(uri, mime)
    i.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION | Intent.FLAG_ACTIVITY_NEW_TASK)
    act.startActivity(Intent.createChooser(i, "Open with"))


def cleanup():
    """Remove an old downloaded update (called on start)."""
    try:
        p = apk_path()
        for f in (p, p + ".part"):
            if os.path.isfile(f):
                os.remove(f)
    except Exception:
        pass

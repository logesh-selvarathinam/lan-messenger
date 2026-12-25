# LAN Messenger

Chat and share photos, videos, PDFs and any file with every phone and PC on the same Wi-Fi, like IP Messenger.
No internet, no server and no account. Everything goes straight from one device to the other,
**end-to-end encrypted**.

## Features
- Finds devices on the Wi-Fi automatically and shows who is online
- One-to-one chats and an **Everyone** group chat
- Send **anything**: photos, videos, PDFs, documents, APKs... up to 2 GB per file, with a progress bar
- Open or share/save received files straight from the chat
- **End-to-end encryption** (X25519 + AES-256-GCM) with one-time device verification by safety code
- Blocks a device if its security key changes (someone pretending to be it)
- **In-app updates**: the app offers new versions itself
- **Connection check** (menu) shows why a device can't be reached

## Security
| | |
|---|---|
| Keys | Each device makes its own X25519 key pair on first run; the private key never leaves it |
| Encryption | Every message and every 1 MB file chunk is sealed with AES-256-GCM (fresh random nonce) |
| Verification | Compare the 12-digit safety code on both devices once, then tap **Codes match** |
| Unverified devices | Nothing is sent to them, and anything they send is refused |
| Key change | The device is blocked until you verify it again |
| Replay | Each message has an id and time; repeats and old messages are refused |
| Not hidden | Device names and IP addresses (needed to find each other) |

## How it works
| What | How |
|---|---|
| Finding devices | UDP broadcast on port **45454**, every 5 seconds ("hello"); a device answers directly ("hello_reply") |
| Messages & files | TCP on port **45455**, encrypted, streamed in 1 MB chunks straight to the other device |
| Offline | No hello for 16 seconds, or a "bye" when the app closes |

## Run on Windows
1. Install Python 3.10 or newer (tick "Add to PATH").
2. Double-click `run-on-pc.bat`. The first run installs Flet, so it takes a minute.
3. When Windows Firewall asks, allow **Private networks**.

Or from a terminal:
```
pip install -r requirements.txt
python src/main.py
```

## Build the Android APK
**GitHub (easiest):** push this folder to a GitHub repo. The `Build APK` workflow runs and
the APK is published under **Releases** (right side of the repo page): install `LanMessenger-build-N.apk`.

**Locally:** `pip install "flet[all]==1.1.4"` and then run `flet build apk`.

## If devices don't see each other
- Both devices must be on the **same Wi-Fi**. Guest networks usually block this.
- Turn off **AP / client isolation** in the router settings if it is on.
- On Windows, set the Wi-Fi to **Private network** (Settings → Network → Wi-Fi → your network)
  and allow Python through the firewall on private networks.
- Use **Add device by IP** (link icon at the top). Find the IP under the app title on the other device.
- Turn mobile data off on the phone while testing, so it isn't using a different network.

## Where data is kept
- PC: `C:\Users\<you>\.lan-messenger\`
- Android: inside the app's private storage

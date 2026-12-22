# LAN Messenger

Chat and share photos with every phone and PC on the same Wi-Fi, like IP Messenger.
No internet, no server and no account. Messages go straight from one device to the other.

## Features
- Finds devices on the Wi-Fi automatically and shows who is online or offline
- One-to-one chat and an **Everyone** group chat
- Send photos (several at once, up to 25 MB each); tap a photo to see it full size
- Delivery ticks, with an error icon if a message didn't get through
- Unread counts and a pop-up when a message arrives
- Chat history saved on each device (last 500 messages per chat)
- **Add device by IP** if a device doesn't show up automatically

## How it works
| What | How |
|---|---|
| Finding devices | UDP broadcast on port **45454**, every 5 seconds ("hello"); a device answers directly ("hello_reply") |
| Messages & photos | TCP on port **45455**, sent straight to the other device; the receiver replies `OK` |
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

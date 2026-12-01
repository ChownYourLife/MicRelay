# MicRelay — use your Android phone as a Windows microphone

MicRelay streams your phone's microphone to your PC over Wi-Fi. Windows apps
(Discord, Zoom, Teams, OBS, games) then see it as a normal microphone.

```
 Android phone                         Windows PC
┌──────────────────┐   Wi-Fi (UDP)   ┌──────────────────┐   ┌──── VB-CABLE (virtual audio driver) ────┐
│ MicRelay app     │ ──────────────▶ │ MicRelay app     │──▶│ "CABLE Input"  ═══▶  "CABLE Output"     │──▶ Discord, Zoom, OBS…
│ (server, mic)    │ ◀── keepalive ─ │ (client)         │   │  (playback)            (a microphone)   │
└──────────────────┘                 └──────────────────┘   └─────────────────────────────────────────┘
```

The phone is the **server**: it holds the microphone and waits on UDP port 50505.
The PC is the **client**: it finds the phone, connects with a 6-digit pairing code,
buffers the audio, and plays it into VB-CABLE.

Windows can't create a new microphone without a signed audio driver, so MicRelay
relies on the free **VB-CABLE** driver for that part. Most phone-as-mic tools work
the same way.

## What you need

- An Android phone with Android 6.0 or newer
- A Windows 10 or 11 PC
- Both on the same network: the same Wi-Fi, the phone's hotspot, or USB tethering
- [VB-CABLE](https://vb-audio.com/Cable/), free donationware from VB-Audio. The PC
  app installs it for you.

## Setup

### 1. Build and install the Android app

Pick one:

- **Android Studio:** open the `android` folder and press Run with the phone
  plugged in, or use *Build → Build APK(s)*. If Studio offers to upgrade Gradle or
  the Android Gradle plugin, accepting is fine.
- **GitHub Actions (no Android SDK needed):** push this folder to a GitHub
  repository. The *Build MicRelay* workflow builds the APK and the Windows EXE. You
  can download both from the run's *Artifacts* section.
- **Command line** (with the Android SDK installed): `cd android` then
  `gradlew assembleDebug`. The APK is `app/build/outputs/apk/debug/app-debug.apk`.

To install, copy the APK to the phone and open it, allowing "install unknown
apps" when asked. Or run `adb install app-debug.apk`.

> Building downloads Gradle and the Android Gradle plugin from Google's Maven
> repository. If that's blocked on your network, set a proxy in Android Studio
> (*Settings → HTTP Proxy*) or use the GitHub Actions route.

### 2. Run the Windows app and let it install VB-CABLE

Pick one:

- **From source:** install Python 3.9+ from python.org, then double-click
  `windows\run.bat`. The first run installs `numpy` and `sounddevice`.
- **As a single EXE:** double-click `windows\build_exe.bat`, which creates
  `windows\dist\MicRelay.exe`. Copy that file anywhere. Python is only needed to
  build it.
- **From GitHub Actions:** download the `MicRelay-windows` artifact, or the
  `.exe` from the repository's **Releases** page.

The first time it starts without VB-CABLE, MicRelay offers to install it; click
**Yes**. There's also an **Install VB-CABLE** button under *Send audio to*.
MicRelay downloads the official package from vb-audio.com, checks that its
installer is digitally signed by VB-Audio, and runs it. Windows then asks for
administrator permission and whether to install the driver: answer **Yes** and
**Install**. That driver prompt can't be skipped, by MicRelay or anyone else.

Afterwards Windows has a playback device called **CABLE Input** and a recording
device called **CABLE Output**, and MicRelay switches to CABLE Input by itself. If
they don't appear, restart the PC.

MicRelay doesn't bundle VB-CABLE, because VB-Audio's terms don't allow
redistributing it; it always comes straight from VB-Audio. If vb-audio.com can't
be reached from your network, download `VBCABLE_Driver_PackNN.zip` there yourself
and choose that file when MicRelay asks. On the command line:
`python -m micrelay_pc --install-vbcable [--zip FILE]`.

### 3. Connect

1. **On the phone:** open MicRelay and tap **Start**, allowing microphone and
   notification access. The app shows the phone's address and a 6-digit
   **pairing code**.
2. **On the PC:** open MicRelay. The phone appears in the list within a few
   seconds. Select it, type the pairing code and press **Connect**. If it doesn't
   appear, type the address shown on the phone instead.
3. Check that **Send audio to** says **CABLE Input (VB-Audio Virtual Cable)**.
4. In Discord, Zoom, OBS or Windows *Settings → System → Sound → Input*, choose
   **CABLE Output (VB-Audio Virtual Cable)** as the microphone.

The PC remembers each phone's code. Tick **Connect automatically when MicRelay
starts** to reconnect at startup. If the phone gets a new IP address later,
MicRelay finds it again by itself.

## Settings

| Where | Setting | What it does |
|---|---|---|
| Phone | Microphone mode | **Standard** (the phone's normal mic), **Voice** (noise and echo reduction, best for calls on speakers), **Raw** (no processing, best for music and recording) |
| Phone | Mute | Sends silence. Also available in the notification. |
| Phone | Keep screen on while running | On by default. Keeps the screen on while MicRelay is open, and darkens it after 30 s without a touch. Android slows Wi-Fi down when the screen is off, which makes the sound choppy. |
| PC | Latency buffer | Default 60 ms. Lower means less delay but more risk of dropouts. Try 30–40 ms on good 5 GHz Wi-Fi, or 100 ms or more if you hear crackles. |
| PC | Gain | Boosts or reduces the level (−12 to +30 dB). |
| PC | Mute | Silences the virtual microphone without disconnecting. |

## Tips

- **Lowest latency:** plug the phone into the PC by USB and turn on **USB
  tethering** in Android's hotspot settings. The phone app then lists a second
  address. Connect to that one.
- **No router?** Turn on the phone's hotspot and connect the PC to it.
- **Hear yourself:** in Windows *Sound Control Panel → Recording → CABLE Output →
  Properties → Listen*, tick *Listen to this device*.
- **Clear sound for long sessions:** leave MicRelay open on the phone instead of
  locking it. With **Keep screen on** (the default), it keeps the screen on but
  turns it black at minimum brightness after 30 seconds, so it uses very little
  battery. Tap the screen, or press Back, to see the controls again. Keeping the
  phone charging helps too.
- **If MicRelay stops in the background** (common on Xiaomi, Huawei, Samsung and
  OnePlus phones), set its battery usage to *Unrestricted* in Android's app
  settings.

## Troubleshooting

| Problem | Try this |
|---|---|
| The phone doesn't appear in the PC list | Make sure both are on the same network. Guest Wi-Fi and "AP isolation" block device-to-device traffic. Type the address shown on the phone instead. |
| "answered, but MicRelay isn't running there" | Tap **Start** in the phone app. |
| Stuck on "Connecting…" | A **VPN** on the phone or the PC may be capturing local traffic. Turn it off, or enable "bypass LAN" / "allow LAN traffic" in the VPN app. Also check that both devices really are on the same Wi-Fi. |
| "Wrong pairing code" | Type the code currently shown on the phone. Long-pressing it on the phone creates a new code. |
| Sound turns choppy when the phone's screen goes off | Keep MicRelay open with **Keep screen on** switched on, and don't press the power button; MicRelay darkens the screen itself. Android only allows Wi-Fi's low-latency mode while the app is on screen and the screen is on. |
| Crackles or short dropouts | Raise the latency buffer. Use 5 GHz Wi-Fi or USB tethering, and keep the phone near the router. |
| Too quiet | Raise **Gain** on the PC, or try **Standard** or **Voice** mode. Raw mode is quieter on many phones. |
| Others hear an echo | Use **Voice** mode on the phone, or headphones. |
| VB-CABLE install fails, or CABLE devices don't appear | Restart the PC first. If it still fails, install it by hand: unzip the pack from vb-audio.com, right-click `VBCABLE_Setup_x64.exe` → *Run as administrator* → *Install Driver*, then reboot. |
| An app can't use CABLE Output at all | In Windows *Settings → Privacy & security → Microphone*, turn on microphone access and "Let desktop apps access your microphone". |
| No sound in Discord or Zoom | The app's input must be **CABLE Output**. MicRelay's output must be **CABLE Input**. |
| SmartScreen or antivirus warns about MicRelay.exe | The EXE is unsigned, and PyInstaller builds are sometimes flagged. Run from source with `run.bat` instead. |

The PC app writes a log to `%APPDATA%\MicRelay\micrelay.log`.

## Releases

Every new version gets a GitHub release with both apps attached. To publish one,
raise `versionName` (and `versionCode`) in `android/app/build.gradle.kts` and
`__version__` in `windows/micrelay_pc/__init__.py` to the same new number and push
to `main`. When the builds and tests pass, CI creates the release `v<version>` with
`MicRelay-<version>-android.apk` and `MicRelay-<version>-windows.exe`. Pushes that
keep the version as it is don't create a release, and CI fails the release step if
the two version numbers disagree.

## Command line (PC)

From the `windows` folder:

```
python -m micrelay_pc --discover
python -m micrelay_pc --list-devices
python -m micrelay_pc --connect 192.168.1.23 --code 123456 --device "CABLE Input" --buffer 60
```

## Testing without a phone

- `python tools/fake_phone.py` pretends to be the phone. It streams a 440 Hz tone
  with pairing code `123456`. Connect the PC app to `127.0.0.1`.
  `--wav file.wav` loops a recording, and `--loss 2` drops 2 % of the packets.
- `python -m unittest discover -s windows/tests` runs the PC tests. They need only
  `numpy`; no audio hardware is required. They cover the protocol, the jitter
  buffer (clock drift, Wi-Fi jitter, stalls, resampling) and real network round
  trips.

## How it works

**Audio:** the phone records 16-bit mono PCM, at 48 kHz where available (44.1 or
16 kHz otherwise), in 10 ms packets. That's about 0.8 Mbit/s, which is negligible
on Wi-Fi.

**Delivery:** packets go over UDP, so a late packet never holds up the ones behind
it. Lost packets become a few milliseconds of silence.

**PC side:** a jitter buffer holds the latency target. It resamples to whatever
rate the output device runs at. It also adjusts the playback speed by tiny amounts
(typically under 0.05 %) to absorb the clock difference between phone and PC, so
the delay never creeps up.

**Firewall-friendly:** the PC always sends first, so Windows Firewall needs no
inbound rule.

**Several PCs:** up to 4 PCs can listen to the same phone at once, for example one
for a call and one for recording.

**Pairing:** the phone only streams to a PC that sends the right 6-digit code. It
answers wrong codes at most once per second, which makes guessing impractical.
Making a new code on the phone disconnects every PC that used the old one.

**Not encrypted:** the audio itself isn't encrypted. That's fine on your own
network, but avoid streaming sensitive conversations over public Wi-Fi.

### Protocol (v1)

All packets start with `"MR"`, a version byte (`1`) and a type byte. Integers are
big-endian. Audio samples are little-endian. `name` is a length byte followed by
UTF-8 text (at most 64 bytes).

| Type | Name | Direction | Body |
|---|---|---|---|
| 1 | DISCOVER | PC → broadcast | – |
| 2 | ANNOUNCE | phone → PC | u32 device id, u32 sample rate, u16 port, u8 flags (1 = busy), name |
| 3 | HELLO | PC → phone, every 1 s | u32 session, u32 pairing code, name |
| 4 | WELCOME | phone → PC | u32 session, u32 device id, u32 sample rate, u8 flags (1 = muted, 2 = mic error), name |
| 5 | REJECT | phone → PC | u32 session, u8 reason (1 = wrong code, 2 = already streaming to 4 PCs) |
| 6 | BYE | either way | u32 session |
| 16 | AUDIO | phone → PC, every 10 ms | u32 session, u32 sequence, u32 sample rate, u8 flags (1 = muted), u8 channels, PCM |

The phone forgets a PC after 4 s without a HELLO. The PC reports the connection
as lost after 2.5 s of silence and keeps retrying.

## Project layout

```
android/   Android app: Kotlin, no third-party libraries
           (AGP 8.7.3, Gradle 8.10.2, Kotlin 2.0.21, minSdk 23, targetSdk 35)
  app/src/main/java/com/micrelay/app/
    RelayServer.kt   network server (plain JVM code, testable off-device)
    MicService.kt    foreground service: microphone capture, wake/Wi-Fi locks, notification
    Mic.kt           AudioRecord setup and microphone modes
    MainActivity.kt  the screen
windows/   Windows app: Python 3.9+, tkinter, sounddevice, numpy
  micrelay_pc/
    client.py        session with the phone, packet loss handling
    jitter.py        jitter buffer, resampler, drift correction
    audio_out.py     output device selection (WASAPI, MME fallback)
    discovery.py     finds phones on the network
    app.py, gui.py, cli.py
  tests/             unit and end-to-end tests (no audio hardware needed)
tools/fake_phone.py  stand-in phone for testing
.github/workflows/   builds the APK and EXE on GitHub
```

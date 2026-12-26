# Voice Captions

Live English captions for any voice on your PC, plus labels for sounds such as burps, farts and laughs.
It works with VRChat, Discord, YouTube, games and other programs. Everything runs on your own PC.
No voice is sent to the internet. Text only leaves your PC when you send it to VRChat.

**New PC?** First do the steps in [Get it from GitHub](#get-it-from-github), near the end of this page.

## Start

1. Double click **Voice Captions** on your desktop, or **Voice Captions.exe** in this folder.
2. Wait until the light at the top is green and says **Listening** (a few seconds).
3. Play a video or join a VRChat world. The bars at the top move when sound comes in.

Keep **Voice Captions.exe** in this folder, together with the other files. It cannot start without them.
To have it in another place too, make a shortcut to it.

If the bars do not move, no sound is coming in. Check that your PC is not muted, or choose another
sound in **Settings > What to listen to**.

## Use it in VRChat

**To type replies:** in VRChat, open the **Action Menu > Options > OSC > Enabled**.
Then type in the box at the bottom and press Enter. The words show above your head.
If VRChat did not get your message, a red bar tells you, and the message says **Not sent**.

**To get captions only from VRChat** (not from music or videos on your PC):
**Settings > What to listen to > VRChat**.

**Other people's words** are not sent to the chatbox. You can turn that on in Settings,
but then everyone near you can read them. This includes words from Discord calls and videos,
unless you choose **VRChat** in **What to listen to**.

## Use it in VR with XSOverlay

1. Start SteamVR and XSOverlay.
2. In XSOverlay, add a new window and choose **Voice Captions**.
3. Pin it where you like, for example on your wrist or in front of you.

Do not minimise the window, or XSOverlay may not be able to show it.
Sounds also show as a small pop-up in VR. You can turn that off in Settings.

**If VR gets slow:** Settings > AI size > **Fast**. It uses about 1 GB of graphics memory, not 4 GB.

## What the captions mean

| You see | It means |
|---|---|
| Dim words | The person is still talking. The words can change. |
| White words | The sentence is finished. |
| **(?)** | The AI is not sure. This may be wrong. |
| **(speech not clear)** | Someone talked, but the AI could not understand it. |
| **(some words were missed)** | Some speech could not be translated. |

Swear words are not hidden.

## Good to know

- Captions can be wrong, sometimes also without a (?). Do not use them for medical or emergency talk.
- When people talk at the same time, you often get only the loudest person. It does not show who talks.
- When people answer each other very fast in two languages, the words of one of them can be missing.
- **All PC sound** means the speaker or headset that Windows uses now. If Discord is set to another one
  in its own settings, its words do not show. Set Discord's output device to **Default**.
- Sound labels are a guess by the AI. Many sounds are missed while someone is talking.
  **It is not a safety alarm.** Do not use it in place of a smoke alarm for deaf people.
- If one language comes out wrong again and again, choose it in **Settings > Spoken language**.
  Set it back to **Auto** when people speak different languages.

## Problems

| Problem | Try this |
|---|---|
| "Some files are missing or damaged" | Double click **Download Files.bat**. It gets only what is needed. |
| "Voice Captions is already open" | Look for it in the taskbar. |
| "The speech AI cannot start", or a Windows message about **vulkan-1.dll** | Install the newest driver for your graphics card and restart the PC. The card must support Vulkan. |
| VRChat does not show my text | Turn on OSC in VRChat (see above). |
| Something else | `log.txt` in this folder has the errors. It never has words that people said. |

## What it is made of

| Part | Made by | Licence |
|---|---|---|
| Whisper large-v3 and medium (speech AI) | OpenAI, files from the whisper.cpp project | MIT |
| whisper.cpp v1.8.4 (runs the AI on the AMD card) | ggml-org, built by the Lemonade project | MIT |
| YAMNet (sound labels) | Google, converted by audiomagic | Apache 2.0 |
| Silero VAD (hears when someone talks) | Silero | MIT |
| Qt for Python (the window) | The Qt Company | LGPL 3 |
| Python 3.12 (runs the program, in the folder `python`) | Python Software Foundation | PSF |

It needs Windows 11 and a graphics card with Vulkan. You do not need to install Python.

## Get it from GitHub

1. Sign in to GitHub first, because this page is private. Open **Releases** and download **VoiceCaptions.zip**.
   Do not use "Source code": that is only the code.
2. Right click the zip, choose **Extract All**, and open the folder **VoiceCaptions**.
3. Double click **Download Files.bat**. It gets the two big AI files (3.6 GB). They are too big for GitHub.
   This can take an hour. Wait until the window says **Finished. Everything is ready.**
   Do not open it two times. If it stops, open it again: it continues.
4. Double click **Voice Captions.exe**.

In steps 3 and 4, Windows may show a warning, because these files have no paid signature.
Choose **More info > Run anyway**, or **Run**. If Windows says **Smart App Control** blocked it,
there is no such button. The program cannot run on that PC while Smart App Control is on.

## Build it from the code

You need Python 3.12 from python.org.

1. Double click **Download Files.bat**. It gets all parts (about 3.8 GB).
2. Run `py -3.12 tools/make_exe.py`. It makes **Voice Captions.exe** and the folder `python`.
   With a file name behind it, such as `VoiceCaptions.zip`, it also makes the zip for a release.

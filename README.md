# Voice Captions

Live captions for any voice on your PC, plus labels for sounds such as burps, farts and laughs.
It works with VRChat, Discord, YouTube, games and other programs. Everything runs on your own PC.
Voice and translation stay on your PC. Sharing captions with VRChat and XSOverlay is optional.

> **This is a dev version (1.2.0-dev), not a finished program.** It was tested on only one PC:
> AMD Radeon RX 7900 XT, AMD Ryzen 7 7800X3D, Windows 11. NVIDIA and Intel should work, but **nobody has tested them yet**.
> If you try it, please [tell us how it went](#help-to-test).

**New PC?** First do the steps in [Get it from GitHub](#get-it-from-github), near the end of this page.

## Which PCs

| Part | What should work |
|---|---|
| Windows | Windows 11, 64-bit |
| Graphics card | A card with Vulkan and a new driver. **NVIDIA** GeForce RTX 30, 40 and 50 (newer ones probably too), **AMD** Radeon RX, **Intel** Arc. Tested until now: only the RX 7900 XT. |
| Graphics memory | 1 GB free for the **Fast** AI, 4 GB free for the **Best** AI. In VR, use **Fast** if the card has 8 GB or less. |
| Processor | **Every AMD Ryzen. Intel Core from 2013 or newer, and Core Ultra.** Some old or cheap ones (many Pentium and Celeron) cannot run it. The program tells you. |

The program chooses the fastest graphics card and the AI size by itself. Graphics chips inside the processor may work, but
captions can come late. Without a graphics card for Vulkan it does not work: the processor alone is too slow for live captions.

## Start

1. Double click **Voice Captions.exe** in this folder.
2. Wait until the light at the top is green and says **Listening** (a few seconds).
3. Play a video or join a VRChat world. The bars at the top move when sound comes in.

Keep **Voice Captions.exe** in this folder, together with the other files. It cannot start without them.
To have it in another place too, make a shortcut to it.

If the bars do not move, no sound is coming in. Check that your PC is not muted, or choose another
sound in **Settings > What to listen to**.

## Choose a caption language

Open **Settings > Caption language**. Choose **Korean**, **French** or another language.
Leave **Spoken language** on **Auto** if people speak different languages.

English is the default. It works without the extra translator.
For another language, the app checks its files. If anything is missing, look in Settings.
**Download and repair** shows progress and gets only the files listed above the button.
The first download is about 1.38 GB. It can continue after an interruption.
Keep the small engine ZIP so the app can repair missing translator files offline.

Dim words can appear in English while someone is speaking. The finished line changes to your language.
If translation fails, the English words stay visible. XSOverlay can show those words if you enable captions.
The VRChat chatbox gets finished translations only when you enable sharing.
If you chose another language and translation fails, the English fallback stays out of VRChat.
For common swear words, the app also shows the original English line in brackets if the translator softened it.
The chatbox gets the translation and the original swear words. The model can still miss some expressions.

Translation is experimental. It uses the English caption even when a person already speaks your chosen language.
A name, a number or slang can come out wrong. A language being listed does not mean it has been tested.
In a short text test, the translator alone used about 1.7 GB of extra graphics memory on a Radeon RX 7900 XT.
Switch back to English to stop it.

## Use it in VRChat

**To type replies:** in VRChat, open the **Action Menu > Options > OSC > Enabled**.
Then type in the box at the bottom and press Enter. The words show above your head.
If VRChat did not get your message, a red bar tells you, and the message says **Not sent**.

**To get captions only from VRChat** (not from music or videos on your PC):
**Settings > What to listen to > VRChat**.

**Other people's words** are not sent to the chatbox. You can turn that on in Settings,
but then everyone near you can read them. This includes words from Discord calls and videos,
unless you choose **VRChat** in **What to listen to**.
The words show above your head, like your own message. Swear words and wrong translations are sent too.
**Ask the people first.** VRChat's rules or the law in your country can forbid sharing what they say.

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

- Voice Captions does not save sound or captions.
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
| Missing speech or translation files | Choose **Download and repair** if offered. The app checks the files and tries again. |
| "Voice Captions is already open" | Look for it in the taskbar. |
| "No graphics card for the speech AI was found" | Install the newest driver for your graphics card and restart the PC. The card must support Vulkan. |
| "This PC's processor cannot run the speech AI" | The speech AI needs AMD Ryzen, or Intel Core from 2013 or newer (AVX2). |
| "The speech AI cannot start", or "The graphics card is too slow, or its driver hangs" | 1. Choose **Settings > AI size > Fast**. 2. Turn on **Safe graphics mode**. 3. Install the newest driver for your graphics card. 4. If nothing helps, please send a [test report](#help-to-test). |
| "The Fast AI is used until you open the program again" | The graphics card was too full or too slow for the **Best** AI. Close games, then open the program again. |
| Captions stop, repeat the same words, or make no sense | Turn on **Settings > AI size > Safe graphics mode**. |
| "There is not enough graphics memory" | Close other games and programs, or choose **Settings > AI size > Fast**. |
| A laptop uses the slow graphics chip | **Windows Settings > System > Display > Graphics**: add `whisper-server.exe` (in the folder `engine\bin\Release`) and choose **High performance**. Then close Voice Captions and open it again. |
| VRChat does not show my text | Turn on OSC in VRChat (see above). |
| Something else | `log.txt` in this folder has the errors. If the program did not open, look for `crash.txt`. They never have words that people said. But they can have a name, for example the name of your headset. Delete names before you send them. |

## Help to test

Every report helps, also "it works". We most need **NVIDIA RTX 30, 40 and 50**, **Intel** processors, and **laptops**.

1. In the program, open **Settings**, go to **About** at the end, and press **Copy PC info**.
   It has your Windows, processor, graphics card, driver and AI size. It has no names and no captions.
   If the program does not open, write down your processor and graphics card.
2. On GitHub, open **Issues > New issue > Test report**, paste it, and say what was good and what was wrong.
   Everyone on the internet can read your report.

## Licence

The code of Voice Captions is free for everyone: use it, change it and share it, also in your own programs ([MIT licence](LICENSE)).
The other parts have their own licences. All of them, with their sources, are in [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md).

This is an independent project. It is not made by, connected to or approved by VRChat, XSOverlay, Valve, Discord, OpenAI,
Google, Microsoft, Tencent, NVIDIA, AMD or Intel. The code was written with the help of AI (Claude and ChatGPT).

## What it is made of

| Part | Made by | Licence |
|---|---|---|
| Whisper large-v3 and medium (speech AI) | OpenAI, files from the whisper.cpp project | MIT |
| whisper.cpp, between 1.8.3 and 1.8.4 (runs the AI on the graphics card) | ggml-org, built by the Lemonade project | MIT |
| Optional Hy-MT3-1.8B Q4_K_M (caption translation) | Tencent | Apache 2.0 |
| Optional llama.cpp b13368 (runs the translator) | ggml-org | MIT and third-party notices |
| ONNX Runtime (runs the two small AIs; its usage reports to Microsoft are turned off) | Microsoft | MIT |
| YAMNet (sound labels) | Google, converted by audiomagic | Apache 2.0 |
| Silero VAD (hears when someone talks) | Silero | MIT |
| Qt® for Python (the window) | The Qt Company | LGPL 3 |
| Python 3.12 (runs the program, in the folder `python`) | Python Software Foundation | PSF |

You do not need to install Python.

## Get it from GitHub

1. Open **Releases** and download **VoiceCaptions.zip**. You do not need a GitHub account.
   Do not use "Source code": that is only the code.
2. Right click the zip, choose **Extract All**, and open the folder **VoiceCaptions**.
3. Open **Voice Captions.exe** and choose **Download and repair** to get the two speech models (about 3.6 GB).
   Wait for the app to finish. If the download stops, try again to continue it.

In step 3, Windows may show a warning, because these files have no paid signature.
Choose **More info > Run anyway**, or **Run**. If Windows says **Smart App Control** blocked it,
there is no such button. The program cannot run on that PC while Smart App Control is on.

## Build it from the code

You need Python 3.12 from python.org.

1. Double click **Download Files.bat**. It gets all parts (about 3.8 GB).
2. Run `py -3.12 tools/make_exe.py`. It makes **Voice Captions.exe** and the folder `python`.
   With a file name behind it, such as `VoiceCaptions.zip`, it also makes the zip for a release.

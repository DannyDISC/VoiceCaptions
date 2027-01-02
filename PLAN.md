# The plan

What is done, what comes next, and what we do not want. Do you want to help? Read [CONTRIBUTING.md](CONTRIBUTING.md) first.

Voice Captions is made first for deaf and hard of hearing people in VRChat. So everything must be **visible** (never only a sound),
the words must be simple, and the program must say it when something is broken.

## Done

| Version | What it brought |
|---|---|
| 1.3.0-dev | Typed replies in other languages, a second language in brackets, updates that you accept or ignore |
| 1.4.0-dev | A second language for captions, a third one for replies |
| 1.5.0-dev | Live translation while people talk, a warning in VR when captions stop, speak instead of typing |
| 1.6.0-dev | Our own caption panel in SteamVR: in front of you, on a hand, or pinned in the room |
| 1.7.0-dev | A computer voice says your typed words |
| 1.8.0-dev | Natural AI voices, a search for more voices, less graphics memory |
| 1.9.0-dev | Graphics engine by choice: Vulkan (start setting), ROCm or CUDA |
| 1.10.0-dev | Quick phrases, and "Reply in ..." with one tap |
| 1.12.0-dev | Private problem logs (off at first), Python 3.14. There was no public 1.11.0 |
| 1.13.0-dev | Live words in the VRChat chatbox (off at first) |
| 1.14.0-dev | The program itself in nine languages |
| 1.15.0-dev | My words, a gold star for your name in captions and VR, and a second check for unclear speech |

## 1.16.0-dev for testers

- **Older processors (Experimental)**. PCs without AVX2 automatically try a compatible speech library. The app still uses Vulkan. Captions may be slow.
- **Windows 10 22H2, 64-bit (Experimental)**. Try All PC sound with caption sharing off if capturing one app fails.
- Both features still need testing on real older PCs. Windows 11 with AVX2 remains the recommended setup.

## Next: 1.17.0-dev

- **Change the caption language quickly:** a button in the main window, so that you do not need to open Settings.

## Help we need now

- **My words:** try a correction and check whether the gold star appears when someone calls you in VR.
- **Older processors:** does the app reach Listening and show real captions? Try the Fast AI and tell us how long words take to appear.
- **Unclear speech:** compare the same noisy clip with **Check unclear speech again** on and off. Tell us if the words improve or arrive late.
- **NVIDIA:** the CUDA engine is not tested on a real card yet.
- **ROCm:** the full download with the button, and the speed while VRChat runs.
- **Microphone:** tested only with recorded voices, not yet by a person who speaks.
- **VR:** left hand, right hand, pin, and closing SteamVR while the panel is on.
- **Live words in VRChat:** do many live words make typed replies late?
- **Translations:** an AI wrote the texts of the program and the quick phrases. Native speakers should check them.

## Ideas for later

Not promised, and in no fixed order. Open an issue before you start one, so that two people do not build the same thing.

- Tests that run by themselves on GitHub.
- An easier first start: the small AI first (0.54 GB), the big one later.
- "Captions are late", with a button that makes them faster.
- A repair for older NVIDIA cards that are very slow with some PC settings (no Resizable BAR).
- A better translator for big graphics cards. Test it first.
- Arabic and Persian letters that look right in the VRChat chatbox.
- Search old captions, and a button to save them. Never by itself.
- An arrow: did the voice come from the left or the right?
- Voice 1, Voice 2: who is talking. Hard to do well, so test it first.
- Move the VR panel with the controller.
- Small updates of a few MB in place of the whole zip.
- Python 3.15, when onnxruntime has a file for it.

## Not planned, and why

- **Real player names from VRChat's data:** it could cost people their VRChat account.
- **Saving sound or captions by itself:** they are private words of other people.
- **A filter for swear words:** captions show what was really said.
- **Copies of real people's voices,** or voices of film characters and famous people.
- **The reply language changes by itself:** the AI can guess wrong, and everyone sees it.
- **Four languages in one reply:** a VRChat message has no room for it.

# Help to build Voice Captions

Thank you! Simple English is fine here. What comes next is in [PLAN.md](PLAN.md).
You do not write code? Test reports and better translations help a lot too: see [Help to test](README.md#help-to-test).

## How to send a change

1. Open an **issue** and say what you want to build, so that we can agree first.
2. Press **Fork** on GitHub, and make a branch in your copy from the newest `main`.
3. Make one change at a time, with a test for it.
4. Open a **pull request**. Say what changed, what you tested, and what you could not test.

The owner tries each change and decides what goes into a release. Your code gets the same [MIT licence](LICENSE).

## Start

You need Windows and Python 3.14 (64-bit). See [Build it from the code](README.md#build-it-from-the-code).

- `py -3.14 setup.py` gets all parts (about 1.8 GB). `py -3.14 run.py` starts the program.
- One test file: `py -3.14 tests/test_words.py`. Every file in `tests` runs like this.

## Where things are

| Part | Files in `voicecaptions` |
|---|---|
| Connects everything | `app.py` |
| Sound in, speech to text, names of sounds | `audio.py`, `mic.py`, `speech.py`, `sounds.py` |
| Spelling corrections and name marks | `my_words.py`, `settings.py` |
| Translation, and live translation | `translation.py`, `translation_files.py`, `languages.py`, `live.py` |
| The window, and its texts in nine languages | `ui.py`, `worded.py`, `words/` |
| VRChat chatbox, VR panel, XSOverlay | `vrchat.py`, `vr.py`, `vr_process.py`, `xsoverlay.py` |
| Computer voices | `voice.py`, `ai_voice.py`, `found_voice.py`, `voice_process.py` |
| Vulkan, ROCm, CUDA | `engines.py` |
| Updates | `updater.py`, `update_helper.py` |
| Problem logs, locked before they are sent | `problem_log.py`, `locked.py`, and the server in `log-server/` |

`tools/make_exe.py` builds the program and the zip for a release.

The experimental x64 speech library is in `voicecaptions/native/ggml-cpu.dll`. To reproduce it, see
`tools/build_compat.py`. It takes a local archive of the same Whisper source revision and checks the result against
the shipped file. Keep the standard AVX2 engine unchanged. Try both paths before a release.

## Rules

- **Visible:** never tell the person something only with a sound.
- **Ask first:** no download before the person presses a button that shows the size.
- **Off at first:** new things that other people can see or hear, or that send something to the internet.
- **Texts:** a new English text in the window needs an entry in all 8 files in `voicecaptions/words`. `tests/test_words.py` finds missing texts.
- **Quiet tests:** tests must not open windows, play sound, use the real microphone, or send to a real VRChat or SteamVR.
- **Licences:** a new part, AI model or voice needs a licence that lets everyone share it. Add it to [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md).
- **VRChat:** only its official OSC. Nothing that changes the game or reads its data.

## Private things

- Never put keys, passwords, tokens, email addresses, `settings.json` or log files into a commit, an issue or a picture.
- The key in the program is the **public** one. It can only lock logs. The private key is only with the owner, and nobody needs it to build or test.
- The log server is put online only by the owner. For your tests, run it on your own PC: `log-server/local.mjs`.
- Did you find a security problem? Do not write the details in a public issue. Ask the owner for a private way first.

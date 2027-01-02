# Voice Captions: live captions and translation for VRChat and Windows

**Voice Captions writes what people say, while they talk.** It is a free Windows program for deaf and hard of hearing people, and
for people whose friends speak another language. It works with VRChat, SteamVR, Discord, YouTube, games and every other sound of
your PC.

![The window of Voice Captions: people speak Japanese, German and Korean, and their words stand there in English and French, with a label for a laugh](https://raw.githubusercontent.com/DannyDISC/VoiceCaptions/main/docs/voice-captions.png)

*The captions in this picture are examples.*

**[Download the newest version](https://github.com/DannyDISC/VoiceCaptions/releases/latest)** (VoiceCaptions.zip, for Windows 11)

## What it can do

- **Live captions (speech to text)** for voices in many languages, with the name of the language beside them.
- **My words** fixes names you choose and puts a gold star on a caption when someone says your name.
- **Translation while people talk**, into one or two languages, for example English, Korean, Japanese, French or Spanish.
- **VRChat chatbox (OSC):** type or speak a reply, also in up to three other languages at once. If you turn it on, the captions of
  other people go there too.
- **Captions in VR:** a panel in SteamVR in front of you, in the room or on your hand, or pop-ups with XSOverlay.
- **Text to speech:** a computer voice says your typed words in VRChat.
- **Labels for sounds** such as laughs, knocks, burps and farts.
- **Private:** the speech AI and the translator run on your own PC. Sound and captions stay there. Only your own replies go to
  VRChat, and captions when you turn that on.
- **The program in 9 languages:** English, Deutsch, Español, Français, Português (Brasil), Русский, 日本語, 한국어 and 简体中文.

> **This is a dev version (1.17.0-dev) for testers.** Until now it ran on only two PCs: one with
> AMD Radeon RX 7900 XT, AMD Ryzen 7 7800X3D and Windows 11, and the PC of a tester with **NVIDIA GeForce RTX 4090** and a modern
> **Intel** processor. Others should work, but **nobody has tested them yet**.
> If you try it, please [tell us how it went](#help-to-test).

**New PC?** First do the steps in [Get it from GitHub](#get-it-from-github), near the end of this page.

## Which PCs

| Part | What should work |
|---|---|
| Windows | Windows 11, 64-bit. Windows 10 22H2, 64-bit, is experimental and untested. |
| Graphics card | A card with Vulkan and a new driver. **NVIDIA** GeForce RTX 30, 40 and 50 (newer ones probably too), **AMD** Radeon RX, **Intel** Arc. Tested until now: RX 7900 XT and RTX 4090. |
| Graphics memory | 1 GB free for the **Fast** AI, 2 GB free for the **Best** AI. Other languages than English need about 1.7 GB more, and the fast AI voice 3.6 GB more. In VR, use **Fast** if the card has 8 GB or less. |
| Processor | 64-bit Intel or AMD. AVX2 is recommended. Older processors without AVX2 automatically try **Experimental mode**. |

The program chooses the fastest graphics card and the AI size by itself. Graphics chips inside the processor may work, but
captions can come late. Without a graphics card for Vulkan it does not work: the processor alone is too slow for live captions.

On **Windows 10**, start with **What to listen to > All PC sound** or choose a headset. Keep caption sharing off
while testing because other apps may be heard. Capturing one app requires a [Windows audio feature](https://learn.microsoft.com/en-us/samples/microsoft/windows-classic-samples/applicationloopbackaudio-sample/)
that Microsoft lists for build 20348 or later. If one app fails, Voice Captions suggests a different source and waits for your choice.

### Experimental mode for older processors

When Windows reports that AVX2 is unavailable, including on processors with only AVX 1.0,
Voice Captions tries a compatible version of the speech library.
It still uses your graphics card and the same speech models. It needs about 60 MB of extra disk space for local
copies of the engine files and no extra download. PCs with AVX2 keep using the standard version.

If you see a yellow message and **Listening**, captions are running. The message goes away after a few seconds.
You can check the mode again under **Settings > AI size**. If captions arrive late, choose **Fast** and
turn off **Translate words while people talk**. Some older PCs may still be unable to run the speech AI.
We have tested this mode on a newer PC with the compatibility library selected. We still need tests on older hardware.

## Start

1. Double click **Voice Captions.exe** in this folder.
2. Wait until the light at the top is green and says **Listening** (a few seconds).
3. Play a video or join a VRChat world. The bars at the top move when sound comes in.

Keep **Voice Captions.exe** in this folder, together with the other files. It cannot start without them.
To have it in another place too, make a shortcut to it.

If the bars do not move, no sound is coming in. Check that your PC is not muted, or choose another
sound in **Settings > What to listen to**.

## The program in your language

The buttons, settings and messages can be in English, German, Spanish, French, Portuguese (Brazil), Russian, Japanese, Korean
or Chinese (simplified). At first the program uses the language of Windows. To change it, open **Settings** and press the first
row, with the globe: 🌐 **Language of the program**. This is only for the program. The language of the captions is a choice of its
own, see below.

An AI made these translations, and **nobody who speaks the languages has checked them yet**. If you see a mistake, please tell us:
**Issues > New issue**. This text, the message boxes when the program cannot start, and the problem logs are only in English.

## Choose a caption language

Press the button with the language in the top row of the main window, for example **English**. Then press **Korean**, **French** or
another one. New captions come in that language at once, or as soon as the translator is ready. In a small window the button has only
letters, such as **EN**. Languages that you used stay on this page, and **All languages** has the others. If you show two languages,
press the second one to make it the first: they change places.

The same choice is in **Settings > Caption language**.
Leave **Spoken language** on **Auto** if people speak different languages.

English is the default. It works without the extra translator.
For another language, the app checks its files. If anything is missing, look in Settings.
**Download and repair** shows progress and gets only the files listed above the button.
The first download is about 1.38 GB. It can continue after an interruption. Captions and [replies](#translate-your-replies) use the same files.
Keep the small engine ZIP so the app can repair missing translator files offline.

**Two languages at once:** turn on **Settings > Also show a second language** and choose one under it. It stands under each finished
line, a little smaller. You see fewer lines then. English as the second language is no extra work for your PC. Another one gives
the graphics card more work. When it is busy, the second language comes later or is missing. With English above and live
translation (see below), the second language also comes while people talk.

Dim words can appear in English while someone is speaking. The finished line changes to your language.

**Live translation:** turn on **Settings > Translate words while people talk**. Then the dim words are in your language too.
The darkest words are the newest. They can still change, and a half sentence can mean something else than the finished one.
It is more work for the graphics card. When the card is busy, live translation pauses by itself and a yellow bar says it.
Khmer, Lao, Burmese, Odia and Traditional Mongolian have only finished lines.
If translation fails, the English words stay visible. XSOverlay can show those words if you enable captions.
The VRChat chatbox gets finished translations only when you enable sharing.
The English words of a failed translation stay out of it, unless you chose English as one of your languages.
For common swear words, the app also shows the original English line in brackets if the translator softened it.
The chatbox gets the translation and the original swear words. The model can still miss some expressions.

Translation is experimental. It uses the English caption even when a person already speaks your chosen language.
A name, a number or slang can come out wrong. A language being listed does not mean it has been tested.
In a short text test, the translator alone used about 1.7 GB of extra graphics memory on a Radeon RX 7900 XT.
It runs only while captions or replies need it. To stop it, use only English for captions and turn off **Translate my replies**.

## When speech is unclear

**(speech not clear)** means the app detected a voice but could not get reliable words. Music, two people talking
at once or a wrong language guess can all make this happen. Tap that line and choose **Listening** to open Settings.

- In **What to listen to**, choose the app where people are talking, such as **VRChat**. This keeps other apps out.
- If everyone speaks the same language, choose it in **Spoken language**. Use **Auto** for a mix of languages.
- **Check unclear speech again** is on at first. When there is time, the app makes one extra attempt on this PC
  for unclear speech or a doubtful line with loud background noise. It reduces steady noise when it can measure it
  or trims the sound around the voice. This can take a little longer.
  If the second reading is good enough, you see the words with **(?)**. They can still be wrong.
  The app keeps these guesses out of the VRChat chatbox. This setting has no effect on your microphone.

## My words

1. Tap a caption and choose **Fix a word** (the pencil), or open **Settings > My words**.
2. Select the wrong name in the original English caption or type it under **The AI writes**. Enter the
   **Correct spelling**, check the example, then press **Save correction**. Use the pencil to edit a saved
   spelling or the bin to delete it.
3. Under **Names that call me**, add your name and any other spellings you see in captions, one at a time.
   A gold **★** marks the line in the window and on the VR panel. It can miss a call or mark somebody else.

Corrections apply to new live and finished captions before translation. They match whole words, ignoring capital
letters. For example, changing “rows” to “Rose” leaves “grows” alone. It also changes “rows” in “two rows of chairs”,
so use a longer phrase if needed. The translator keeps saved names in captions and replies. The app leaves the words
you type as you wrote them.

Both lists stay in `settings.json` on this PC. They are left out of logs and **Copy PC info**.
If you share captions, people can read the corrected spelling. The star stays private.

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

With two caption languages, the second one comes in brackets under the first. A long sentence is cut into messages with a
part of both. When people talk fast, or when it comes later than 2 seconds, the second language is left out.

**Words while people still talk:** turn on **Settings > VRChat chatbox > Also send words while people talk**. This is off
until you turn it on. Then VRChat shows the start of a sentence with "…", and the finished caption comes after it.

- **Unfinished words can be wrong**, and everyone near you can read them. A half sentence can mean something else.
- Only words that stayed the same two times are sent. The last finished caption stays above them when there is room.
- Your typed replies always go first. While you type, no unfinished words are sent.
- **VRChat then gets only your first caption language**, because the text changes often and two languages are hard to read.
  The second one stays in your own window.
- **Experimental:** with **Both languages while people talk** VRChat gets both. Both must be in the list below, one of them
  must be English, and **Translate words while people talk** must be on. Else the second one comes only with the finished
  caption.
- A long sentence shows only its last words until it is finished.
- It works for English, French, Spanish, Italian, Portuguese, Catalan, Galician, Romanian, Russian, Ukrainian, Belarusian,
  Bulgarian, Macedonian, Polish, Czech, Slovak, Slovenian, Croatian, Serbian, Swedish, Danish, Norwegian, Indonesian,
  Malay, Vietnamese and Greek. In other languages, such as Korean, Japanese and German, the end of a sentence can
  change its start too much. VRChat gets only the finished captions there.

## Send a ready sentence

Press **Phrases** at the reply box and then a sentence, for example "I am deaf. I read captions." It goes to VRChat at once.
It is a reply like the ones that you type: it is translated when you turned that on, and the computer voice says it.

The six sentences at the start have fixed translations in 14 languages, because the AI made some of them rude or wrong. For all
other sentences and languages, the AI translates. If you speak one of the languages, please tell us about mistakes.

Press **Change** to write your own sentences, up to 12. Press **Done** at the end. They are saved only on your PC, in `settings.json`.

## Translate your replies

You type in your own language, and the VRChat chatbox shows your words in one, two or three others. This is off until you turn it on.

1. Press **Translate: off** at the reply box. Turn on **Translate my replies** and choose a language, for example **Russian**.
2. If you like, turn on **Also show a second language**, for example English, and then **Also show a third language**.
   They come in brackets under the first one, so more people understand you.
3. Type and press Enter. The first time, the translator needs its files: see [Choose a caption language](#choose-a-caption-language).

| You see | It means |
|---|---|
| **Translating** | The translator is still working. Nothing was sent yet. |
| **Waiting** | Your words need no translation. They go out after the message before them. |
| **You typed** | Your own words. The green words above them were sent to VRChat. |
| **It means** | The sent words of the first language, translated back to your caption language. So you can notice a wrong translation. |
| **Not translated. Your own words were sent.** | The translation did not work, or it took longer than 7 seconds (15 when the translator had to start first). |
| **Korean did not work. The rest was sent.** | Only this language is missing. |
| **The first language did not work. Your own words were sent in its place.** | The other languages were sent too, under your own words. |
| **Sent in 2 parts** | It was too long for one message. The parts show one after the other. |
| **Partly sent** | VRChat was turned off in Settings while a long message was sent. |

**To answer only one time in another language:** press a caption of that person, and then **Reply in Korean** (or the language of
that caption). Only your next reply goes to Korean, also a ready sentence. After that, your usual choice is back.
To take it back before you send, press **Once · Cancel** at the reply box. The AI can be wrong about the language of a caption, so look at it first.
The button is not there for the language that your replies go to anyway. Without translation, that is the language that you type:
the one that you chose for the computer voice, or else the language of your captions.
This needs the translator too. If it was not running, your reply waits a few seconds for its start. It stops again about a minute after your reply.

**Short messages are best.** One VRChat message has room for 144 letters. For three languages in one message, type up to
about 45 letters, for two up to about 70. A longer text is sent in parts, often 2 or 3, one after the other.
Shared captions of other people wait at least 8 seconds after your message, so some of them can be missing.

**Languages in Arabic letters look broken in the VRChat chatbox**, for example Arabic, Persian and Urdu.
The program shows a note at these languages. In its own window they look right.

**Translations can be wrong.** A sentence can get another meaning, or sound rude. **It means** shows many mistakes, but not all.
Short, simple sentences without slang work best. Languages that few people speak come out wrong more often, even in easy sentences.

## Speak instead of typing

For people who can speak. Your voice becomes text, is translated when you want that, and goes to the VRChat chatbox. You need no keyboard.

1. Turn on **Settings > Speak instead of typing > Show the microphone button**.
2. Choose **The language that I speak**. For short sentences this is better than Auto.
3. If you like, choose other languages at **Translate my words**. They are the same as for typed replies.
4. Close Settings, press **Speak**, and speak. A short pause ends a sentence, and then it is sent. Press the button again to turn the microphone off.

| You see | It means |
|---|---|
| **Speak now** | The microphone is on. The green bars move when it hears you. |
| Your words beside the button | What the AI heard so far. This was not sent yet. |
| **Not sent, not clear** | The AI was not sure, so nobody got these words. Say it again. |

- **Everyone near you can read your words**, and the AI can write a wrong one. If you want to read them first, turn off
  **Send each sentence at once**: then they come into the reply box, and you press Send.
- The microphone is always off when the program starts. Your voice stays on this PC and is never saved.
- Use a headset. A microphone that hears the speakers would send other people's words as yours.
- This button is not the microphone of VRChat. VRChat can be muted or not, both work.
- If it stays silent: look in Windows under **Settings > Privacy & security > Microphone**, and choose the right one under **Microphone**.

**You only want to speak or type, and need no captions?** Turn off **Settings > Listening > Show captions of other people**.
Then the AI for captions and sounds is not loaded, and your game has more graphics memory. The speech AI is loaded only when
you press **Speak**, and unloaded about a minute after you turn the microphone off. **Pause** does the same for captions: after about a minute
the AI is unloaded, and **Resume** loads it again, which takes some seconds.

## Computer voice

A computer voice can say your typed words, so people in VRChat **hear** you. This helps with people who do not read the
chatbox. You choose the voice:

| Voice | Languages | Download | Needs |
|---|---|---|---|
| **Windows** | About 35, each one is added in Windows | No, or small | Nothing. It can sound like a robot |
| **Fast AI voice** | 41 | 2.0 GB | 3.6 GB of free graphics memory, or only the processor |
| **Big AI voice** | 27 | 3.6 GB | 7.8 GB of free graphics memory, so a card with 24 GB in VR |
| **Found voices** | About 35 | About 114 MB each | Nothing. They sound simpler |

The AI voices sound more natural. To get one, turn on the computer voice and press **Download** in the same place. Each has
a man (Milo) and a woman (Mia). They work on your PC, without the internet, and your words are not sent anywhere.

**Find more voices** (at the end of the same place) shows small voices that other people put on the website
[Hugging Face](https://huggingface.co). It looks there only when you press **Show voices**. Write a language into the
search field, press **Download**, and then **Use this voice**.

- The list has only voices that work in this program, and it shows the licence and the size before the download. Most of them
  (today all of them) are for **non-commercial use only**: do not use them when you earn money, for example with a stream.
- These voices are not part of Voice Captions. We did not make them and did not check them.
- They cannot read numbers, and very short words are often not clear. Then another voice speaks, if you have one.

1. **A virtual microphone.** VRChat needs one to hear the voice. Get [VB-CABLE](https://vb-audio.com/Cable/) from VB-Audio.
   It is free donationware from another maker and not part of Voice Captions. Unzip it, run the setup as administrator, and
   restart your PC. Then look at the Windows sound settings: your headset or speaker must still be the output.
   If Steam put its **Steam Streaming Microphone** on your PC, you can try the voice without VB-CABLE. It can sound worse.
2. Turn on **Settings > Computer voice > Say my words with a computer voice**. It shows the name of the microphone.
3. In VRChat, open **Settings > Audio & Voice** and choose this microphone. For the start, turn noise suppression off and
   set the activation threshold very low. Do not forget to unmute.
4. Press **Say a test**. The voice says "1, 2, 3, 4, 5". Ask a friend if they hear it.

- **More Windows voices:** press **Windows voices**, then **Add voices** in Windows. A new voice can take 5 minutes.
  With **Translate my replies**, the voice says the words in the first language that you chose.
- When there is no voice for a language, only your text is sent, and the program says so. Tell the program
  which language you type, or it reads your words with an English voice. If you speak instead of typing, choose
  **The language that I speak** too.
- Under each reply you see what happened: **Spoken by Hazel, 3 s. VRChat heard it.** The program asks VRChat on
  your PC for this, and it also tells you when you are muted. Turn on OSC in VRChat for it. The program cannot see if
  another player heard you: they can be too far away, or have your voice turned down.
- Your own voice does not come back to you in VRChat, so there is no caption for it.
- VRChat then uses the virtual microphone and not your real one. To speak yourself, choose your real microphone again.
- An AI voice can say wrong words. So the speech AI listens first, before anything is played. When the words are wrong, the
  voice tries again, and after that a Windows voice speaks. This check does not work while the speech AI is off.
- The first words after a start take some seconds. After 15 minutes without words, the AI voice gives its memory back.
- When a game needs the graphics memory, the fast AI voice moves to the processor. Then a sentence takes about 3 seconds.
- The languages of the AI voices were checked by the speech AI. Few people have listened to them yet. Milo and Mia are not
  real people: an AI made them from a description. Please do not say that an AI voice is a real person.

## Graphics engine: Vulkan, ROCm or CUDA

The graphics engine is the part that lets the AI use your graphics card. **Vulkan** is the normal one and works with every
card. You do not have to change anything. In **Settings > Graphics engine** you can download another one for the translator and the
AI voices, and choose it by hand:

| Engine | For | Download | On the disk |
|---|---|---|---|
| **Vulkan** | every graphics card | nothing more | |
| **ROCm 10** | AMD Radeon RX 5000 or newer | 446 MB | 2.1 GB |
| **CUDA 13.5** | NVIDIA GeForce GTX 16, RTX 20 or newer | 656 MB | 0.8 GB |

What we measured on one PC with an AMD RX 7900 XT (smaller is better):

| Work | Vulkan | ROCm |
|---|---|---|
| Fast AI voice, one sentence | 0.60 s | **0.37 s** |
| Big AI voice, one sentence | 0.99 s | **0.46 s** |
| Translator, one sentence | 0.08 s | 0.07 s |
| Captions (Best AI), one sentence | **0.40 s** | 0.48 s |

- **AMD:** ROCm is worth it when you use an AI voice. For captions and translation, Vulkan is just as good.
- **NVIDIA:** we have no NVIDIA card here, so **CUDA is not tested**. Please tell us if it works and if it is faster.
- **Captions always use Vulkan.** It was faster for them on our card.
- You need only the normal driver of your graphics card. ROCm or the CUDA Toolkit on your PC is not needed and is not used.
- ROCm needs about 0.5 GB more graphics memory for the fast AI voice, and about 1 GB less for the big one.
- If the engine does not start, or fails two times, the program goes back to Vulkan by itself, and says so in Settings.
  At the next start it tries your choice again. To end that, choose Vulkan.
- Without the translator and the AI voices there are 31 MB more to download: the common part of all three engines.
- **Delete these files** gives the space on the disk back.

## Captions in VR

Voice Captions has its own caption panel for SteamVR. You do not need XSOverlay for it.

1. Turn on **Settings > Captions in VR > Show the caption panel in VR**, and start SteamVR.
2. Choose a place: **In front of me**, **In the room**, **On my left hand** or **On my right hand**.
3. Press **Show test text** and look at it in your headset. Change the size, distance, height and transparency until it is good.

- **Pin it where I look:** you have 5 seconds to look at the right place. The panel then stays there, also when you walk around.
  A new distance or height works at the next pin. When you open Voice Captions again, the panel is in front of you
  until you pin it again.
- **On a hand:** the panel is above the controller. When that controller is off, the panel is in front of you.
- Dim words can still change. Sounds such as a laugh show up too. After 15 quiet seconds the panel hides.
- It says when captions stopped, and when they work again.
- While the panel is in VR, the pop-ups in XSOverlay are not shown, so nothing comes twice.
- When SteamVR closes, the captions in the window go on.
- It needs SteamVR on your PC. It does not work in VRChat that runs on a headset alone.

## Use it in VR with XSOverlay

1. Start SteamVR and XSOverlay.
2. In XSOverlay, add a new window and choose **Voice Captions**.
3. Pin it where you like, for example on your wrist or in front of you.

Do not minimise the window, or XSOverlay may not be able to show it.
Sounds also show as a small pop-up in VR. You can turn that off in Settings.
Pop-ups for captions have the second language only when it is ready in half a second.

**Pop up when captions stop** tells you in VR when captions do not work for more than 5 seconds, and when they work again.

**If VR gets slow:** Settings > AI size > **Fast**. It uses about 1 GB of graphics memory, not 2 GB.

## Updates

Shortly after the start, Voice Captions asks GitHub if there is a new version. A bar in the window tells you.
It asks once a day, and at each start while a new version waits for you.
**Nothing is downloaded or changed until you press Update.**

- **Update** downloads the new version (about 90 MB) and checks it. **Restart now** closes the program and opens the new version
  after a few seconds. Your settings and the big AI files stay.
- **Later** hides the bar until the next start.
- **Ignore** hides this version for good. To get it later, press **Settings > Updates > Check now**.
- **If the new version does not start, your old version comes back by itself**, and the program tells you.
- **To turn it off:** **Settings > Updates > Look for updates**. **Check now** still works then.

GitHub sees the internet address of your PC, as every website does. Nothing else about you or your PC is sent.

An update replaces the files of the program, also those that you changed yourself. If you choose **Later**, or if an update does not work,
the download can stay in the folder `update`. The next good update deletes it.

**Versions before 1.3.0-dev cannot do this.** Update them by hand once: close Voice Captions, download the new **VoiceCaptions.zip**,
extract it, and copy everything from the new folder **VoiceCaptions** into your old one. Choose **Replace the files in the destination**.
Your settings and the big AI files stay.

## What the captions mean

| You see | It means |
|---|---|
| Dim words | The person is still talking. The words can change. |
| White words | The sentence is finished. |
| Smaller words under them | The same sentence in your second language. A dim **…** means that it still comes. |
| **Korean: not translated** | The second language did not work for this sentence. |
| **(?)** | The AI is not sure. This may be wrong. |
| **★** | The line includes a name from [My words](#my-words). |
| **(speech not clear)** | The app detected speech but could not get reliable words. [Check the listening settings](#when-speech-is-unclear). |
| **(some words were missed)** | Some speech could not be translated. |

Swear words are not hidden.

## Good to know

- Voice Captions does not save sound, caption history or replies. It saves your ready sentences and the entries
  you choose in **My words** on your PC.
- It uses the internet only for downloads and for the voice search that you start, to look for a new version, and for the
  [problem logs](#problem-logs) if you turn them on. VRChat sends your chatbox to the people near you.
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
| "Experimental mode could not start" | Extract the full VoiceCaptions.zip into a short folder where you can save files. Check that there is free disk space. |
| "The speech AI cannot run on this processor" | The engine stopped on an unsupported instruction. Typed replies still work. Please tell us your processor model and app version. |
| "The speech AI cannot start", or "The graphics card is too slow, or its driver hangs" | 1. Choose **Settings > AI size > Fast**. 2. Turn on **Safe graphics mode**. 3. Install the newest driver for your graphics card. 4. If nothing helps, please send a [test report](#help-to-test). |
| "The Fast AI is used until you open the program again" | The graphics card was too full or too slow for the **Best** AI. Close games, then open the program again. |
| Captions stop, repeat the same words, or make no sense | Turn on **Settings > AI size > Safe graphics mode**. |
| "The graphics card had a problem", or SteamVR or the game stops while Voice Captions runs | Windows had to restart the graphics card. The program now uses the safe graphics mode until you close it. 1. Turn on **Settings > AI size > Safe graphics mode**, so that it is always on. 2. If it comes again, choose **AI size > Fast**. 3. Please send a [test report](https://github.com/DannyDISC/VoiceCaptions/issues/new?template=test-report.yml). Did you choose ROCm or CUDA? Then first choose **Settings > Graphics engine > Vulkan**. |
| "There is not enough graphics memory" | Close other games and programs, or choose **Settings > AI size > Fast**. |
| A laptop uses the slow graphics chip | **Windows Settings > System > Display > Graphics**: add `whisper-server.exe` (in the folder `engine\bin\Release`) and choose **High performance**. Then close Voice Captions and open it again. |
| VRChat does not show my text | Turn on OSC in VRChat (see above). |
| "The path of this folder is too long" | Move the whole folder to a place with a shorter path, for example your Desktop. |
| "The update did not work. Your old version is back." | Restart your PC, then choose **Settings > Updates > Check now**. Or [update by hand](#updates). |
| Something else | `log.txt` in this folder has the errors. If the program did not open, look for `crash.txt`. They never have words that people said or typed. But they can have a name, for example the name of your headset. Delete names before you send them. |

## Problem logs

You can help without writing a report: **Settings > Problem logs > Send problem logs**. **It is off until you turn it on.**

| Question | Answer |
|---|---|
| What is sent? | Problems since the program was opened, the date, times in seconds, the version of this program, Windows, your processor, your graphics card and its driver, and which parts of this program are on and ready. **Show what is sent** shows you the text. |
| What is never sent? | Captions, your typed words, your phrases, sound, your name, folders, languages, and the names of your headset and microphone. `log.txt` is not sent. |
| Who reads it? | The developer (DannyDISC), and Claude, an AI of Anthropic that helps to repair the program. |
| Where is it? | At Cloudflare, under app.dannydeaf.com. Your PC locks the text before it leaves. Only the developer has the key, so Cloudflare cannot read it. |
| Your internet address? | Cloudflare sees it, as every website does. We do not save it, only a scrambled number of it, so that nobody can send too much. It is deleted after about one day. Only if somebody sends far too much, or attacks the server, Cloudflare blocks them and notes their address for some time. |
| How long? | Each log is deleted after 30 days. Cloudflare can keep a backup for up to 30 more days: of the locked logs, and of the scrambled numbers. |
| Can I stop it? | Yes, at any time. What is not sent yet is then deleted from your PC. **Delete my logs** also deletes the ones that you sent. |

Each start of the program has a new random number, and no name. But two logs with the same processor, graphics card and driver are
probably from the same PC. We cannot find your logs for you: only your PC knows their numbers. What waits to be sent is in the folder
`problem-logs`, as normal text that you can read.

The code of the server is in [log-server](log-server/worker.js).

## Help to test

Do you want to build something? See [the plan](https://github.com/DannyDISC/VoiceCaptions/blob/main/PLAN.md) and [how to help](https://github.com/DannyDISC/VoiceCaptions/blob/main/CONTRIBUTING.md).

Every report helps, also "it works". We most need **NVIDIA RTX 30 and 50**, **Intel Arc**, other **AMD** cards, and **laptops**.
Do you speak another language? Then please tell us which translations are wrong.

1. In the program, open **Settings**, go to **About** at the end, and press **Copy PC info**.
   It has your Windows, processor, graphics card, driver and AI size, and the usual times of speech and translation (only numbers).
   It has no names and no captions. Use the program for some minutes first, so that it knows the times.
   If the program does not open, write down your processor and graphics card.
2. On GitHub, open **Issues > New issue > Test report**, paste it, and say what was good and what was wrong.
   Everyone on the internet can read your report.

## Licence

The code of Voice Captions is free for everyone: use it, change it and share it, also in your own programs ([MIT licence](LICENSE)).
The other parts have their own licences. All of them, with their sources, are in [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md).

This is an independent project. It is not made by, connected to or approved by VRChat, XSOverlay, Valve, Discord, OpenAI,
Google, Microsoft, Tencent, Zyphra, OpenBMB, NVIDIA, AMD or Intel. The code was written with the help of AI (Claude and ChatGPT).

## What it is made of

| Part | Made by | Licence |
|---|---|---|
| Whisper large-v3 (q5_0) and medium (speech AI) | OpenAI, files from the whisper.cpp project | MIT |
| whisper.cpp, between 1.8.3 and 1.8.4 (runs the AI on the graphics card) | ggml-org, built by the Lemonade project | MIT |
| Optional Hy-MT3-1.8B Q4_K_M (translation) | Tencent | Apache 2.0 |
| Optional ZONOS3-Mini Q8_0 (fast AI voice) | Zyphra, converted by ggml-org | Apache 2.0 |
| Optional VoxCPM2 Q8_0 (big AI voice, and it made our voice samples) | OpenBMB, converted by ggml-org | Apache 2.0 |
| Optional llama.cpp b13368 (runs the translator and the AI voices) | ggml-org | MIT and third-party notices |
| Optional AMD ROCm 10 files (come with llama.cpp for ROCm) | AMD | MIT and NCSA |
| Optional NVIDIA CUDA 13.5 files (come with llama.cpp for CUDA) | NVIDIA | Licence of the NVIDIA CUDA Toolkit |
| ONNX Runtime (runs the two small AIs; its usage reports to Microsoft are turned off) | Microsoft | MIT |
| YAMNet (sound labels) | Google, converted by audiomagic | Apache 2.0 |
| Silero VAD (hears when someone talks) | Silero | MIT |
| Qt® for Python (the window) | The Qt Company | LGPL 3 |
| Python 3.14 (runs the program, in the folder `python`) | Python Software Foundation | PSF |

You do not need to install Python.

## Get it from GitHub

1. Open **Releases** and download **VoiceCaptions.zip**. You do not need a GitHub account.
   Do not use "Source code": that is only the code.
2. Right click the zip, choose **Extract All**, and open the folder **VoiceCaptions**.
3. Open **Voice Captions.exe** and choose **Download and repair** to get the two speech models (about 1.6 GB).
   Wait for the app to finish. If the download stops, try again to continue it.

Later, the app can [update itself](#updates).

In step 3, Windows may show a warning, because these files have no paid signature.
Choose **More info > Run anyway**, or **Run**. If Windows says **Smart App Control** blocked it,
there is no such button. The program cannot run on that PC while Smart App Control is on.

## Build it from the code

You need Python 3.14 (64-bit) from python.org.

1. Double click **Download Files.bat**. It gets all parts (about 1.8 GB).
2. Put `python-3.14.11-embed-amd64.zip` into the folder `tools`. It is on
   [python.org](https://www.python.org/downloads/release/python-31411/), with the name "Windows embeddable package (64-bit)".
3. Run `py -3.14 tools/make_exe.py`. It makes **Voice Captions.exe** and the folder `python`.
   With a file name behind it, such as `VoiceCaptions.zip`, it also makes the zip for a release.

A folder with `.git` in it does not update itself. Use git there.

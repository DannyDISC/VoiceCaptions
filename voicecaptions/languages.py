"""Caption destinations supported by Hy-MT3. These codes are never passed to Whisper."""

from __future__ import annotations

from collections.abc import Collection, Sequence
from typing import NamedTuple, TYPE_CHECKING

if TYPE_CHECKING:
    from .events import Voice

CAPTION_LANGUAGES = {
    "en": "English", "zh": "Chinese", "it": "Italian", "km": "Khmer", "de": "German",
    "my": "Burmese", "fr": "French", "vi": "Vietnamese", "fa": "Persian", "pt": "Portuguese",
    "ms": "Malay", "gu": "Gujarati", "es": "Spanish", "id": "Indonesian", "ur": "Urdu",
    "ja": "Japanese", "tl": "Filipino", "te": "Telugu", "tr": "Turkish", "hi": "Hindi",
    "mr": "Marathi", "ru": "Russian", "zh-TR": "Traditional Chinese", "he": "Hebrew",
    "ar": "Arabic", "pl": "Polish", "bn": "Bengali", "ko": "Korean", "cs": "Czech",
    "ta": "Tamil", "th": "Thai", "nl": "Dutch", "uk": "Ukrainian", "bo": "Tibetan",
    "mn": "Traditional Mongolian", "yue": "Cantonese", "kk": "Arabic Kazakh", "ug": "Uyghur",
    "el": "Greek", "cy": "Welsh", "si": "Sinhala", "ro": "Romanian", "ca": "Catalan",
    "pa": "Punjabi", "hu": "Hungarian", "gl": "Galician", "sd": "Sindhi", "bg": "Bulgarian",
    "eu": "Basque", "as": "Assamese", "sr": "Serbian", "af": "Afrikaans", "or": "Odia",
    "hr": "Croatian", "lb": "Luxembourgish", "kn": "Kannada", "sk": "Slovak", "mt": "Maltese",
    "ml": "Malayalam", "sl": "Slovenian", "eo": "Esperanto", "sa": "Sanskrit", "sq": "Albanian",
    "yi": "Yiddish", "lo": "Lao", "mk": "Macedonian", "hy": "Armenian", "jv": "Javanese",
    "be": "Belarusian", "ka": "Georgian", "su": "Sundanese", "lt": "Lithuanian",
    "az": "Azerbaijani", "ceb": "Cebuano", "lv": "Latvian", "uz": "Uzbek", "war": "Waray",
    "et": "Estonian", "ky": "Kyrgyz", "sw": "Swahili", "fi": "Finnish", "tk": "Turkmen",
    "am": "Amharic", "sv": "Swedish", "tg": "Tajik", "so": "Somali", "da": "Danish",
    "tt": "Tatar", "mg": "Malagasy", "nb": "Norwegian", "ba": "Bashkir", "ht": "Haitian Creole",
    "nn": "Norwegian Nynorsk", "ku": "Kurdish", "kk-Cyrl": "Cyrillic Kazakh", "is": "Icelandic",
    "ckb": "Central Kurdish", "mn-Cyrl": "Cyrillic Mongolian", "ga": "Irish", "ps": "Pashto",
    "gd": "Scottish Gaelic", "ne": "Nepali",
}

# Languages that have another name in the speech AI. People mostly write the last two in Cyrillic letters.
_HEARD = {"Tagalog": "tl", "Nynorsk": "nn", "Kazakh": "kk-Cyrl", "Mongolian": "mn-Cyrl"}
_CODES = {name: code for code, name in CAPTION_LANGUAGES.items()} | _HEARD


def code_of(name: str) -> str:
    """The code of a language that the speech AI heard, "German". "" when the translator does not know it."""
    return _CODES.get(name, "")


# The ready sentences at the first start, and their translations. The translator made some of them rude or wrong. These
# fit a man and a woman, and are polite. They were not checked by people who speak the languages.
PHRASES = ("I am deaf. I read captions.", "Please say it again, slowly.", "One person at a time, please.",
           "Wait, I am typing.", "Thank you!", "I will be right back.")
_PHRASES_IN = {
    "de": ("Ich bin gehörlos. Ich lese Untertitel.", "Bitte sag es noch einmal, langsam.",
           "Bitte einer nach dem anderen.", "Warte, ich tippe gerade.", "Danke!", "Ich bin gleich wieder da."),
    "es": ("Soy una persona sorda. Leo los subtítulos.", "Repítelo despacio, por favor.", "De uno en uno, por favor.",
           "Espera, estoy escribiendo.", "¡Gracias!", "Vuelvo enseguida."),
    "fr": ("Je suis une personne sourde. Je lis les sous-titres.", "Répétez lentement, s'il vous plaît.",
           "Une personne à la fois, s'il vous plaît.", "Attendez, j'écris.", "Merci !", "Je reviens tout de suite."),
    "it": ("Sono una persona sorda. Leggo i sottotitoli.", "Ripeti lentamente, per favore.",
           "Uno alla volta, per favore.", "Aspetta, sto scrivendo.", "Grazie!", "Torno subito."),
    "ja": ("私は耳が聞こえません。字幕を読んでいます。", "もう一度ゆっくり話してください。", "一人ずつ話してください。",
           "ちょっと待ってください、入力中です。", "ありがとうございます！", "すぐ戻ります。"),
    "ko": ("저는 청각장애인이에요. 자막을 읽고 있어요.", "다시 한번 천천히 말씀해 주세요.", "한 분씩 말씀해 주세요.",
           "잠시만요, 입력하고 있어요.", "감사합니다!", "금방 돌아올게요."),
    "nl": ("Ik ben doof. Ik lees ondertitels.", "Zeg het nog eens, langzaam alsjeblieft.",
           "Eén persoon tegelijk, alsjeblieft.", "Wacht even, ik ben aan het typen.", "Dank je wel!", "Ik ben zo terug."),
    "pl": ("Jestem osobą głuchą. Czytam napisy.", "Proszę powtórzyć powoli.", "Proszę mówić po kolei.",
           "Chwileczkę, piszę.", "Dziękuję!", "Zaraz wracam."),
    "pt": ("Sou uma pessoa surda. Leio as legendas.", "Por favor, repita devagar.", "Uma pessoa de cada vez, por favor.",
           "Só um momento, estou escrevendo.", "Agradeço muito!", "Já volto."),
    "ru": ("Я не слышу. Я читаю субтитры.", "Повторите, пожалуйста, медленнее.", "Пожалуйста, говорите по одному.",
           "Подождите, я печатаю.", "Спасибо!", "Я скоро вернусь."),
    "tr": ("İşitme engelliyim. Altyazıları okuyorum.", "Lütfen yavaşça tekrar söyleyin.",
           "Lütfen teker teker konuşun.", "Bekleyin, yazıyorum.", "Teşekkürler!", "Hemen döneceğim."),
    "uk": ("Я не чую. Я читаю субтитри.", "Повторіть, будь ласка, повільніше.", "Будь ласка, говоріть по одному.",
           "Зачекайте, я друкую.", "Дякую!", "Я скоро повернуся."),
    "zh": ("我是聋人，我在看字幕。", "请再慢慢说一遍。", "请一个一个说。", "请等一下，我在打字。", "谢谢！", "我马上回来。"),
    "zh-TR": ("我是聾人，我在看字幕。", "請再慢慢說一次。", "請一個一個說。", "請等一下，我在打字。", "謝謝！", "我馬上回來。"),
}


def has_ready_phrases(codes: Collection[str]) -> bool:
    return all(code in _PHRASES_IN for code in codes)


def ready_phrase(text: str, code: str) -> str:
    """The translation of a ready sentence that the person did not change, or ""."""
    return _PHRASES_IN[code][PHRASES.index(text)] if text in PHRASES and code in _PHRASES_IN else ""


# The translator writes these in Arabic letters. VRChat shows such letters broken.
ARABIC_LETTERS = frozenset(("ar", "fa", "ur", "ug", "sd", "ps", "ckb", "kk"))

# No live translation: these need about two word parts for each English letter, and "mn" does not work well.
FINISHED_ONLY = frozenset("mn lo km or my".split())

# A sentence in these languages mostly grows at its end, so its first words are good for the VRChat chatbox while
# someone still talks. In the others (Korean, Japanese, German ...) the end can turn the whole sentence around.
LIVE_CHAT = frozenset("en fr es it pt ca gl ro ru uk be bg mk pl cs sk sl hr sr sv da no nn id ms vi el".split())

# The languages of the normal Windows voices (Microsoft, "Appendix A: Supported languages and voices").
WINDOWS_LANGUAGES = frozenset(
    "ar bg ca zh zh-TR yue hr cs da nl en fi fr de el he hi hu id it ja ko ms nb pl pt ro ru sk sl es sv ta th tr vi"
    .split())

class AiVoiceInfo(NamedTuple):
    name: str               # in the list of voices
    about: str
    download: str           # shown before the button is pressed
    languages: tuple[str, ...]


# Our tests with the speech AI heard the right words in these languages. The AIs know a few more.
AI_VOICES = {
    "zonos": AiVoiceInfo(
        "fast AI voice", "Natural and fast, 41 languages. Uses 3.6 GB of graphics memory, or only the processor when "
        "there is not enough. Then it needs a few seconds.",
        "2.0 GB · ZONOS3-Mini by Zyphra, from Hugging Face · Apache 2.0",
        tuple("""en fr es de it pt nl el sv da nb fi pl cs sk hu ro bg ru uk tr ar he ka zh ja ko vi id ms th tl hi
        bn ta te mr gu kn pa ur""".split())),
    "vox": AiVoiceInfo(
        "big AI voice", "For graphics cards with 24 GB or more. Natural, 27 languages. Uses 7.8 GB of graphics memory.",
        "3.6 GB · VoxCPM2 by OpenBMB, from Hugging Face · Apache 2.0",
        tuple("""en ar zh da nl fi fr de el he hi id it ja ko ms nb pl pt ru es sw sv tl th tr vi""".split())),
}


class EngineInfo(NamedTuple):
    name: str
    maker: str
    about: str
    download: str           # shown before the button is pressed


# For the translator and the AI voices, see engines.py. Without a choice, "vulkan" does the work.
GRAPHICS_ENGINES = {
    "rocm": EngineInfo(
        "ROCm", "AMD", "For AMD Radeon RX 5000 or newer. On our RX 7900 XT, the AI voices needed about half the time. "
        "The translator was as fast as with Vulkan.",
        "446 MB to download, 2.1 GB on the disk · llama.cpp with AMD ROCm 10, from GitHub · MIT and NCSA"),
    "cuda": EngineInfo(
        "CUDA", "NVIDIA", "For NVIDIA GeForce GTX 16, RTX 20 or newer, with a new driver. We could not test it yet. "
        "Please tell us how it works.",
        "656 MB to download, 0.8 GB on the disk · llama.cpp with NVIDIA CUDA 13.5, from GitHub · MIT, and the "
        "licence of NVIDIA CUDA"),
}

_TAGS = {"zh": ("zh-CN", "zh-SG"), "zh-TR": ("zh-TW", "zh-CN"), "yue": ("zh-HK",)}   # the others are the same


def voices_for(code: str, voices: Sequence[Voice]) -> list[Voice]:
    """The voices that speak this language of CAPTION_LANGUAGES. A wrong voice says nonsense, so there is no other."""
    return [voice for tag in _TAGS.get(code, (code,)) for voice in voices
            if f"{voice.language}-".lower().startswith(f"{tag}-".lower())]


def choose(code: str, voices: Sequence[Voice], chosen: Sequence[str]) -> Voice | None:
    """The voice that was chosen last, else the first one."""
    fitting = voices_for(code, voices)
    mine = [voice for voice in fitting if voice.id in chosen]
    return max(mine, key=lambda voice: chosen.index(voice.id)) if mine else fitting[0] if fitting else None

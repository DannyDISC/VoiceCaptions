"""Downloads everything Voice Captions needs, and checks every file.

Run it with Python 3.12:   python setup.py
It is safe to run again: files that are already correct are skipped, and a
download that stopped half way continues where it stopped.

Everything goes inside this folder (libs, models, engine). Nothing is installed
into Windows or into your normal Python.
"""

from __future__ import annotations

import hashlib
import importlib.util
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
LIBS = ROOT / "libs"
MODELS = ROOT / "models"
ENGINE = ROOT / "engine"

HF_WHISPER = (
    "https://huggingface.co/ggerganov/whisper.cpp/resolve/"
    "5359861c739e955e79d9a303bcbc70fb988958b1/"
)
HF_YAMNET = (
    "https://huggingface.co/audiomagic/yamnet-onnx/resolve/"
    "f25b741c2f0bdc6d7e6db24b5fddda23347dbafd/"
)

# (target, url, size in bytes, sha256 or "git:<blob sha1>" or None)
FILES = [
    (
        ENGINE / "whisper-bin-x64-vulkan.zip",
        "https://github.com/lemonade-sdk/whisper.cpp-builds/releases/download/"
        "v1.8.4/whisper-bin-x64-vulkan.zip",
        None,
        "e31ca33a055162f49f1460edfb0c2134025816b6fb44a3a77854242df28e55f9",
    ),
    (
        MODELS / "silero_vad.onnx",
        "https://raw.githubusercontent.com/snakers4/silero-vad/v6.3/"
        "src/silero_vad/data/silero_vad.onnx",
        2204103,
        "git:f3aa68d990e039c19832edc9c04f79e473bf71b3",
    ),
    (
        MODELS / "yamnet.onnx",
        HF_YAMNET + "yamnet.onnx",
        16093355,
        "d3835ffbbd4a1bb3e777f0ca217b5007907f5171dd5d17c4236b95b2af8f908e",
    ),
    (MODELS / "yamnet_class_map.csv", HF_YAMNET + "yamnet_class_map.csv", 14096, None),
    (
        MODELS / "ggml-medium-q5_0.bin",
        HF_WHISPER + "ggml-medium-q5_0.bin",
        539212467,
        "19fea4b380c3a618ec4723c3eef2eb785ffba0d0538cf43f8f235e7b3b34220f",
    ),
    (
        MODELS / "ggml-large-v3.bin",
        HF_WHISPER + "ggml-large-v3.bin",
        3095033483,
        "64d182b440b98d5203c4f9bd541544d84c605196c4f7b845dfa11fb23594d1e2",
    ),
]

# The only parts of the engine zip that the program uses. The release has them already.
ENGINE_FILES = {
    "whisper-server.exe":
        "c4d7dfac0168a069f51fcb93fe6ee41fa879099f6f30b14a8e722e272e9edc77",
    "whisper.dll":
        "d341d545d8e140fcda58484775744fdf6e8dc99df67d21916cb22cbe68ca18f3",
    "ggml.dll":
        "1bcc7b1450523ce72d96d7d6a96539ce56ef540fc13da5bc7ea8ab62a00ffce1",
    "ggml-base.dll":
        "757d455fc605ce711b9868756ecfa6b2bfd52ec8093f543a29cbdda1295d88a7",
    "ggml-cpu.dll":
        "7e4507ed8d3d49d66caab5875dc0e6eeeab7eea497bcb85109e0cfed966e73a7",
    "ggml-vulkan.dll":
        "61fd9203a5d48064f0b735768946e7c093f6387852fca6ee34a12b29d4f4522d",
}

# The engine crashes with an old Visual C++ runtime, and some PCs have none. PySide6 brings a new one.
RUNTIME_FILES = ("msvcp140.dll", "vcruntime140.dll", "vcruntime140_1.dll", "vcomp140.dll")

PACKAGES = [
    "PySide6-Essentials==6.12.1",
    "numpy==2.5.5",
    "onnxruntime==1.32.0",
    "PyAudioWPatch==0.2.12.9",
    "websocket-client==1.9.2",
    "shiboken6==6.12.1",
]


def digest_matches(path: Path, expected: str | None) -> bool:
    if expected is None:
        return True
    if expected.startswith("git:"):
        h = hashlib.sha1(f"blob {path.stat().st_size}\0".encode())
        wanted = expected[4:]
    else:
        h = hashlib.sha256()
        wanted = expected
    with path.open("rb") as f:
        while chunk := f.read(4 * 1024 * 1024):
            h.update(chunk)
    return h.hexdigest() == wanted


def is_good(path: Path, size: int | None, expected: str | None) -> bool:
    if not path.is_file():
        return False
    if size is not None and path.stat().st_size != size:
        return False
    return digest_matches(path, expected)


def download(url: str, target: Path, size: int | None, expected: str | None) -> None:
    if is_good(target, size, expected):
        print(f"  OK, already here: {target.name}", flush=True)
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_name(target.name + ".part")
    for attempt in range(1, 7):
        have = part.stat().st_size if part.exists() else 0
        if size is not None and have > size:
            part.unlink()
            have = 0
        try:
            if size is None or have < size:
                headers = {"User-Agent": "VoiceCaptions-setup/1.0"}
                if have:
                    headers["Range"] = f"bytes={have}-"
                request = urllib.request.Request(url, headers=headers)
                with urllib.request.urlopen(request, timeout=60) as reply:
                    resumed = have > 0 and reply.status == 206
                    done = have if resumed else 0
                    last = time.monotonic()
                    with part.open("ab" if resumed else "wb") as out:
                        while chunk := reply.read(1024 * 1024):
                            out.write(chunk)
                            done += len(chunk)
                            if time.monotonic() - last > 5:
                                last = time.monotonic()
                                total = f" of {size / 1e6:.0f}" if size else ""
                                print(
                                    f"  {target.name}: {done / 1e6:.0f}{total} MB",
                                    flush=True,
                                )
            if is_good(part, size, expected):
                os.replace(part, target)
                print(f"  Downloaded and checked: {target.name}", flush=True)
                return
            if size is None or part.stat().st_size >= size:
                print(f"  {target.name} did not match its fingerprint.", flush=True)
                part.unlink(missing_ok=True)
        except (urllib.error.URLError, OSError) as error:
            print(f"  {target.name}: {error} (try {attempt} of 6)", flush=True)
            if isinstance(error, urllib.error.HTTPError) and error.code == 416:
                part.unlink(missing_ok=True)
        time.sleep(min(2**attempt, 30))
    raise SystemExit(f"Could not download {target.name}. Check the internet and run again.")


def packages_work() -> bool:
    """Whether the Python parts are complete, not only partly copied.

    PySide6 comes before onnxruntime: it brings msvcp140.dll, which not every PC has.
    """
    test = (
        "import sys; sys.path.insert(0, sys.argv[1]); "
        "import PySide6.QtWidgets, numpy, onnxruntime, pyaudiowpatch, websocket"
    )
    return subprocess.run([sys.executable, "-I", "-c", test, str(LIBS)], capture_output=True).returncode == 0


def install_packages() -> None:
    marker = LIBS / "installed.txt"
    wanted = "\n".join(PACKAGES)
    if marker.is_file() and marker.read_text(encoding="utf-8") == wanted and packages_work():
        print("  OK, already here: Python parts", flush=True)
        return
    if importlib.util.find_spec("pip") is None:  # the Python that comes with the exe
        raise SystemExit('The folder "libs" is damaged. Unzip VoiceCaptions.zip again, over this folder.')
    LIBS.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            sys.executable, "-m", "pip", "install", "--disable-pip-version-check",
            "--no-deps", "--only-binary", ":all:", "--upgrade",
            "--target", str(LIBS), *PACKAGES,
        ],
        check=True,
    )
    marker.write_text(wanted, encoding="utf-8")


def bad_engine_files() -> list[str]:
    folder = ENGINE / "bin" / "Release"
    return ([name for name, digest in ENGINE_FILES.items() if not is_good(folder / name, None, digest)]
            + [name for name in RUNTIME_FILES if not (folder / name).is_file()])


def prepare_engine() -> None:
    folder = ENGINE / "bin" / "Release"
    folder.mkdir(parents=True, exist_ok=True)
    try:
        bad = ENGINE_FILES.keys() & set(bad_engine_files())
        if bad:
            with zipfile.ZipFile(ENGINE / "whisper-bin-x64-vulkan.zip") as archive:
                for name in bad:
                    (folder / name).write_bytes(archive.read(f"Release/{name}"))
        for name in RUNTIME_FILES:
            new = (LIBS / "PySide6" / name).read_bytes()
            if not (folder / name).is_file() or (folder / name).read_bytes() != new:
                (folder / name).write_bytes(new)
    except PermissionError:   # Windows locks the files of a program that runs
        raise SystemExit('Close Voice Captions first. Then open "Download Files.bat" again.')
    print("  The speech engine is ready", flush=True)


def fetch_certificate() -> None:
    """Let one of Windows' own programs visit the site first.

    On a new Windows the certificate of the site can still be missing. Windows then gets it by itself,
    but only for its own programs, not for Python.
    """
    curl = Path(os.environ["SystemRoot"], "System32", "curl.exe")
    try:
        subprocess.run([str(curl), "-sLI", "-m", "20", "-o", "NUL", HF_YAMNET + "yamnet_class_map.csv"],
                       stdin=subprocess.DEVNULL, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        pass


def main() -> None:
    if sys.version_info[:2] != (3, 12):
        raise SystemExit("Voice Captions needs Python 3.12 (you are on %d.%d)." % sys.version_info[:2])
    print("1/3 Python parts", flush=True)
    install_packages()
    print("2/3 Speech engine and AI files (about 3.7 GB)", flush=True)
    files = [file for file in FILES if file[0].suffix != ".zip" or ENGINE_FILES.keys() & set(bad_engine_files())]
    if not all(target.is_file() for target, *_ in files):
        fetch_certificate()
    for target, url, size, expected in files:
        download(url, target, size, expected)
    print("3/3 Speech engine", flush=True)
    prepare_engine()
    print("Finished. Everything is ready.", flush=True)


if __name__ == "__main__":
    main()

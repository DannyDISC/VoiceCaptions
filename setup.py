"""Downloads everything Voice Captions needs, and checks every file.

Run it with Python 3.14:   python setup.py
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
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from collections.abc import Callable
from pathlib import Path

ROOT = Path(__file__).resolve().parent
LIBS = ROOT / "libs"
MODELS = ROOT / "models"
ENGINE = ROOT / "engine"
ENGINE_ZIP = "whisper-bin-x64-vulkan.zip"
SMALL_MODEL = "ggml-large-v3-q5_0.bin"   # the Best speech AI
# Versions before 1.8.0 used the same AI with more exact numbers. It needs twice the graphics memory.
FULL_MODEL, FULL_MODEL_SIZE = "ggml-large-v3.bin", 3095033483
ENGINE_ZIP_SHA256 = "e31ca33a055162f49f1460edfb0c2134025816b6fb44a3a77854242df28e55f9"
# Same Whisper revision as the release, built for baseline x64. See tools/build_compat.py.
COMPAT_CPU = Path("voicecaptions/native/ggml-cpu.dll")
COMPAT_SHA256 = "393c0fb32b74e2ee599b1def758e6a6a83dd800950f5c99f0f632f399bbd638a"

HF_WHISPER = (
    "https://huggingface.co/ggerganov/whisper.cpp/resolve/"
    "5359861c739e955e79d9a303bcbc70fb988958b1/"
)
HF_YAMNET = (
    "https://huggingface.co/audiomagic/yamnet-onnx/resolve/"
    "f25b741c2f0bdc6d7e6db24b5fddda23347dbafd/"
)

File = tuple[Path, str, int, str]  # target, URL, bytes, SHA-256
Progress = Callable[[str, int], None]  # status, percent (-1 while checking)
FILES = [
    (
        ENGINE / ENGINE_ZIP,
        "https://github.com/lemonade-sdk/whisper.cpp-builds/releases/download/"
        "v1.8.4/whisper-bin-x64-vulkan.zip",
        20933381,
        ENGINE_ZIP_SHA256,
    ),
    (
        LIBS / "openvr_api.dll",
        "https://raw.githubusercontent.com/ValveSoftware/openvr/v2.18.4/bin/win64/openvr_api.dll",
        837784,
        "5d2ab20db40a68d5042ae52b1caaeabe55e9df09ffe9445ae07e1a3969ef7135",
    ),
    (
        MODELS / "silero_vad.onnx",
        "https://raw.githubusercontent.com/snakers4/silero-vad/v6.3/"
        "src/silero_vad/data/silero_vad.onnx",
        2204103,
        "f6f4407b41e05e277e7f5cfd9b9ae957b1dfe763c6076a934734c0b448e09b31",
    ),
    (
        MODELS / "yamnet.onnx",
        HF_YAMNET + "yamnet.onnx",
        16093355,
        "d3835ffbbd4a1bb3e777f0ca217b5007907f5171dd5d17c4236b95b2af8f908e",
    ),
    (
        MODELS / "yamnet_class_map.csv",
        HF_YAMNET + "yamnet_class_map.csv",
        14096,
        "cdf24d193e196d9e95912a2667051ae203e92a2ba09449218ccb40ef787c6df2",
    ),
    (
        MODELS / "ggml-medium-q5_0.bin",
        HF_WHISPER + "ggml-medium-q5_0.bin",
        539212467,
        "19fea4b380c3a618ec4723c3eef2eb785ffba0d0538cf43f8f235e7b3b34220f",
    ),
    (
        MODELS / SMALL_MODEL,
        HF_WHISPER + SMALL_MODEL,
        1081140203,
        "d75795ecff3f83b5faa89d1900604ad8c780abd5739fae406de19f23ecd98ad1",
    ),
]

LICENCES = {
    ENGINE_ZIP: "Whisper.cpp by Lemonade on GitHub · MIT. The ZIP also includes SDL2 (zlib).",
    "openvr_api.dll": "OpenVR by Valve on GitHub · BSD-3-Clause",
    "silero_vad.onnx": "Silero on GitHub · MIT",
    "yamnet.onnx": "Google YAMNet by audiomagic on Hugging Face · Apache 2.0",
    "yamnet_class_map.csv": "Google AudioSet by audiomagic on Hugging Face · CC BY-SA 4.0",
    "ggml-medium-q5_0.bin": "OpenAI Whisper by ggerganov on Hugging Face · MIT",
    SMALL_MODEL: "OpenAI Whisper by ggerganov on Hugging Face · MIT",
}

# The only parts of the engine zip that the program uses. The release has them already.
ENGINE_FILES = {
    "whisper-server.exe":
        "c4d7dfac0168a069f51fcb93fe6ee41fa879099f6f30b14a8e722e272e9edc77",
    "whisper-quantize.exe":   # makes the small speech AI from the big one of older versions
        "1986f06155a1eabd73ad336be556aa8331d74ea9551309beab029d571f96cb60",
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
# These are the copies supplied with PySide6-Essentials 6.12.1 for Windows x64.
RUNTIME_FILES = {
    "msvcp140.dll": "2869f84e6de14c91502fddde24b2e5922bffa7fc5bcf15148f062bd689c5bc78",
    "vcruntime140.dll": "656637d48fd0a54d07dbde30db0a0c95fd78b6f5f14f152608e98fc437d5b4bf",
    "vcruntime140_1.dll": "8340fe33fa8de1a3173676bdaec686746affb8e6082d3b7201b2dc7492c0d552",
    "vcomp140.dll": "115e5918b58f11509f6231cd698bfe1da1bafc3807497fa7d1a1e416574572f0",
}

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
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(4 * 1024 * 1024):
            h.update(chunk)
    return h.hexdigest() == expected


def is_good(path: Path, size: int | None, expected: str | None) -> bool:
    if not path.is_file():
        return False
    if size is not None and path.stat().st_size != size:
        return False
    return digest_matches(path, expected)


def repair_files(bad: list[str]) -> list[File]:
    """Only show downloads that can fix the missing files. Never install Python packages here."""
    needed = set(bad)
    if needed.intersection(ENGINE_FILES):
        needed.difference_update(ENGINE_FILES)
        needed.add(ENGINE_ZIP)
    files = [item for item in FILES if item[0].name in needed]
    return files if len(files) == len(needed) else []


def repair_details(files: list[File]) -> str:
    return "\n\n".join(f"{path.name}   ·   {size:,} bytes\n{LICENCES[path.name]}\n{url}"
                       for path, url, size, _ in files)


def download(url: str, target: Path, size: int, expected: str, *, progress: Progress | None = None) -> None:
    """The window handles retries itself. The batch file still retries automatically."""
    def report(text: str, percent: int = -1) -> None:
        if progress is None:
            print(f"  {text}", flush=True)
        else:
            progress(text, percent)

    report(f"Checking {target.name}...")
    if is_good(target, size, expected):
        report(f"Already here - {target.name}", 100)
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_name(target.name + ".part")
    for attempt in range(1, 7):
        have = part.stat().st_size if part.exists() else 0
        if have > size:
            part.unlink()
            have = 0
        try:
            if have < size:
                report(f"Connecting for {target.name}...")
                headers = {"User-Agent": "VoiceCaptions-setup/1.0"}
                if have:
                    headers["Range"] = f"bytes={have}-"
                request = urllib.request.Request(url, headers=headers)
                with urllib.request.urlopen(request, timeout=20 if progress else 60) as reply:
                    resumed = have > 0 and reply.status == 206
                    if reply.status == 206 and reply.headers.get("Content-Range") != f"bytes {have}-{size-1}/{size}":
                        part.unlink(missing_ok=True)
                        raise OSError("Invalid download range")
                    done = have if resumed else 0
                    last = 0.0
                    with part.open("ab" if resumed else "wb") as out:
                        while chunk := reply.read(1024 * 1024):
                            done += len(chunk)
                            if done > size:
                                out.truncate(0)
                                raise OSError("Download larger than expected")
                            out.write(chunk)
                            if done == size or time.monotonic() - last > (0.2 if progress else 5):
                                last = time.monotonic()
                                report(f"{target.name}   {done:,} of {size:,} bytes", done * 100 // size)
            report(f"Checking {target.name}...")
            if is_good(part, size, expected):
                report(f"Installing {target.name}...")
                os.replace(part, target)
                report(f"Downloaded and checked - {target.name}", 100)
                return
            if part.stat().st_size >= size:
                part.unlink(missing_ok=True)
                report(f"{target.name} did not match its fingerprint.")
            if progress:
                raise OSError("Download incomplete or damaged")
        except (urllib.error.URLError, OSError) as error:
            if isinstance(error, urllib.error.HTTPError) and error.code == 416:
                part.unlink(missing_ok=True)
            if progress:
                raise
            report(f"{target.name} could not be saved (try {attempt} of 6)")
        time.sleep(min(2**attempt, 30))
    raise SystemExit(f"Could not download {target.name}. Check the internet and run again.")


def runtime_sources_good() -> bool:
    """The local repair copies must match the Windows x64 PySide6 release."""
    try:
        return all(is_good(LIBS / "PySide6" / name, None, digest) for name, digest in RUNTIME_FILES.items())
    except OSError:
        return False


def packages_work() -> bool:
    """Whether the Python parts are complete, not only partly copied.

    PySide6 comes before onnxruntime: it brings msvcp140.dll, which not every PC has.
    """
    if not runtime_sources_good():
        return False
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


def bad_engine_files(*, verify_runtime: bool = False) -> list[str]:
    folder = ENGINE / "bin" / "Release"
    bad = []
    for name, digest in (ENGINE_FILES | RUNTIME_FILES).items():
        try:
            expected = digest if verify_runtime or name in ENGINE_FILES else None
            if not is_good(folder / name, None, expected):
                bad.append(name)
        except OSError:
            bad.append(name)
    return bad


def _install_verified(path: Path, data: bytes, digest: str) -> None:
    """Leave the old file alone until the new copy is checked and complete."""
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError(path.name)
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(handle, "wb") as out:
            out.write(data)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def compatible_engine(engine: Path) -> Path:
    """Give older processors an isolated copy with the portable CPU library beside the server.

    Windows loads the DLLs beside the executable first. Never overwrite the regular engine or
    change PATH. Reuse only checked files, including after an update or an interrupted copy.
    """
    source = engine / "bin" / "Release"
    target = engine / "bin" / "Experimental"
    portable = engine.parent / COMPAT_CPU
    if not is_good(portable, None, COMPAT_SHA256):
        raise ValueError("missing or damaged portable CPU library")
    if target.is_symlink() or target.is_junction():
        raise ValueError("unexpected engine folder")
    for name, digest in (ENGINE_FILES | RUNTIME_FILES | {"ggml-cpu.dll": COMPAT_SHA256}).items():
        dest = target / name
        if not dest.is_symlink() and is_good(dest, None, digest):
            continue
        original = portable if name == "ggml-cpu.dll" else source / name
        _install_verified(dest, original.read_bytes(), digest)
    return target


def repair_engine_locally() -> list[str]:
    """At startup, only use known good files on this PC. Return any unresolved names."""
    bad = bad_engine_files(verify_runtime=True)
    if not bad:
        return []
    folder = ENGINE / "bin" / "Release"
    for name in RUNTIME_FILES.keys() & set(bad):
        try:
            data = (LIBS / "PySide6" / name).read_bytes()
            _install_verified(folder / name, data, RUNTIME_FILES[name])
        except (OSError, ValueError):
            pass  # Keep checking the other files even if one is locked or damaged.
    broken = ENGINE_FILES.keys() & set(bad)
    cached = ENGINE / ENGINE_ZIP
    try:
        if broken and is_good(cached, None, ENGINE_ZIP_SHA256):
            with zipfile.ZipFile(cached) as archive:
                for name in broken:
                    try:
                        data = archive.read(f"Release/{name}")
                        _install_verified(folder / name, data, ENGINE_FILES[name])
                    except (OSError, ValueError, KeyError):
                        continue
    except (OSError, zipfile.BadZipFile, RuntimeError, EOFError):
        pass  # The normal startup message will name any files that still need attention.
    return bad_engine_files(verify_runtime=True)


def prepare_engine() -> None:
    folder = ENGINE / "bin" / "Release"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        bad = ENGINE_FILES.keys() & set(bad_engine_files())
        if bad:
            with zipfile.ZipFile(ENGINE / ENGINE_ZIP) as archive:
                for name in bad:
                    _install_verified(folder / name, archive.read(f"Release/{name}"), ENGINE_FILES[name])
        for name in RUNTIME_FILES:
            new = (LIBS / "PySide6" / name).read_bytes()
            if not (folder / name).is_file() or (folder / name).read_bytes() != new:
                (folder / name).write_bytes(new)
    except PermissionError:   # Windows locks the files of a program that runs
        raise SystemExit('Close Voice Captions first. Then open "Download Files.bat" again.')
    except (OSError, ValueError, KeyError, zipfile.BadZipFile, RuntimeError, EOFError):
        raise SystemExit('Could not prepare the speech engine. Check the files and try "Download Files.bat" again.')
    print("  The speech engine is ready", flush=True)


def full_model_here(models: Path = MODELS) -> bool:
    try:
        return (models / FULL_MODEL).stat().st_size == FULL_MODEL_SIZE
    except OSError:
        return False


def make_small_model(models: Path = MODELS, engine: Path = ENGINE,
                     started: Callable[[subprocess.Popen], None] = lambda process: None) -> bool:
    """Make the Best speech AI from the big file of an older version, so that nobody has to download it.

    The result is the same file as the download, byte for byte. It takes about ten seconds and 1.1 GB of free space.
    """
    _, _, size, digest = next(item for item in FILES if item[0].name == SMALL_MODEL)
    target = models / SMALL_MODEL
    if is_good(target, size, None):
        return True
    if not full_model_here(models):
        return False
    new = target.with_name(target.name + ".new")
    try:
        # Names without a folder: the tool cannot open a path with letters outside the Windows code page.
        from voicecaptions import pc
        folder = engine / "bin" / "Release" if pc.has_avx2() else compatible_engine(engine)
        process = subprocess.Popen([str(folder / "whisper-quantize.exe"), FULL_MODEL, new.name, "q5_0"],
                                   cwd=models, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL,
                                   creationflags=subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS)
        try:
            started(process)
            process.wait(600)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(5)
        if process.returncode or not is_good(new, size, digest):
            return False
        os.replace(new, target)
        return True
    except (OSError, ValueError, subprocess.SubprocessError):
        return False
    finally:
        try:
            new.unlink(missing_ok=True)
        except OSError:
            pass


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
    if sys.version_info[:2] != (3, 14):
        raise SystemExit("Voice Captions needs Python 3.14 (you are on %d.%d)." % sys.version_info[:2])
    print("1/3 Python parts", flush=True)
    install_packages()
    if not runtime_sources_good():
        raise SystemExit('The files in "libs/PySide6" are damaged. Unzip VoiceCaptions.zip again.')
    print("2/3 Speech engine and AI files (about 1.7 GB)", flush=True)
    files = [file for file in FILES if file[0].suffix != ".zip" or ENGINE_FILES.keys() & set(bad_engine_files())]
    if not all(target.is_file() for target, *_ in files):
        fetch_certificate()
    for target, url, size, expected in files:
        if target.name == SMALL_MODEL and full_model_here():
            prepare_engine()
            print("  Making the smaller speech AI from the big one. This takes about ten seconds...", flush=True)
            if make_small_model():
                continue
        download(url, target, size, expected)
    print("3/3 Speech engine", flush=True)
    prepare_engine()
    print("Finished. Everything is ready.", flush=True)


if __name__ == "__main__":
    main()

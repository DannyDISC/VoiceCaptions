"""What does the work on the graphics card for the translator and the AI voices: Vulkan, ROCm or CUDA.

Vulkan is a part of every installation and works with every card. ROCm (AMD) and CUDA (NVIDIA) are optional downloads
of the same llama.cpp version. When one of them does not work, the program goes back to Vulkan by itself.
"""

from __future__ import annotations

import os
import shutil
import threading
import time
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from . import pc
from . import translation_files as files
from .languages import GRAPHICS_ENGINES

VULKAN = "vulkan"
_LLAMA = "https://github.com/ggml-org/llama.cpp/releases/download/b13368/"
_VULKAN_ONLY = "ggml-vulkan.dll"
_PROGRAM = "llama-server.exe"


@dataclass(frozen=True)
class _Zip:
    file: files._File
    take: dict[str, int]    # the files that the Vulkan version does not have, and their sizes


@dataclass(frozen=True)
class Engine:
    cards: tuple[str, ...]  # one of these words is in the name of a card that can use it
    zips: tuple[_Zip, ...]


def _zip(name: str, size: int, digest: str, take: dict[str, int]) -> _Zip:
    return _Zip(files._File(_LLAMA + name, size, digest, "llama.cpp on GitHub"), take)


ENGINES = {
    "rocm": Engine(
        ("AMD", "RADEON"),
        (_zip("llama-b13368-bin-win-rocm-10.0-x64.zip", 445525120,
              "9c3ccbb938e3bb9eee8028ca7f5ab635448741ba2a3c0d230cf59dce91a65dcc",
              {"ggml-hip.dll": 1905567232, "amdhip64_7.dll": 16555520, "amd_comgr.dll": 121750016,
               "rocm_kpack.dll": 181248}),)),
    "cuda": Engine(
        ("NVIDIA", "GEFORCE"),
        (_zip("llama-b13368-bin-win-cuda-13.5-x64.zip", 229711961,
              "587ec596e095bfdfa796197e47a8cd7116e580bf654d853f46fa5dd6e4efe70e", {"ggml-cuda.dll": 218375168}),
         _zip("cudart-llama-bin-win-cuda-13.5-x64.zip", 426314199,
              "c2bf4cc202bfbaaa7a0b75f5082457c3811326947bb216059b72839d844e9cba",
              {"cublas64_13.dll": 55212656, "cublasLt64_13.dll": 499102832, "cudart64_13.dll": 551024}))),
}


def name(key: str) -> str:
    return GRAPHICS_ENGINES[key].name if key in ENGINES else "Vulkan"


def folder(root: Path, key: str) -> Path:
    """Beside the Vulkan version. An update of the program does not touch this place."""
    return files.runtime_dir(root).with_name(key) if key in ENGINES else files.runtime_dir(root)


def _same() -> list[str]:
    """What all versions have in common, the program itself last: with it, the engine is complete."""
    names = [name for name in (*files._VC, *files._SERVER) if name not in (_VULKAN_ONLY, _PROGRAM)]
    return [*names, _PROGRAM]


def installed(root: Path, key: str) -> bool:
    """Only the sizes: the content was checked when it was unpacked."""
    place = folder(root, key)
    try:
        return (all((place / name).is_file() for name in _same())
                and all((place / name).stat().st_size == size for part in ENGINES[key].zips for name, size in part.take.items()))
    except OSError:
        return False


def usable(root: Path, key: str) -> str:
    """This engine when its files are there, else Vulkan."""
    return key if key in ENGINES and installed(root, key) else VULKAN


def cards(key: str) -> list[pc.Card]:
    """The graphics cards that this engine can use. Not a chip inside the processor, which has no own memory."""
    return [card for card in pc.cards() if key not in ENGINES or card.memory >= 3 * pc.GB
            and any(word in card.name.upper() for word in ENGINES[key].cards)]


def fits(key: str) -> bool:
    return key not in ENGINES or bool(cards(key))


def _unpack(archive: Path, take: dict[str, int], place: Path, stop: threading.Event) -> None:
    with zipfile.ZipFile(archive) as z:
        for name, size in take.items():
            part = files._part(place / name)
            have = 0
            try:
                with z.open(name) as source, part.open("wb") as out:    # zipfile checks the CRC at the end
                    while data := source.read(4 * files._CHUNK):
                        files._check(stop)
                        have += len(data)
                        if have > size:
                            break
                        out.write(data)
                if have != size:
                    raise files._Problem("The download failed its safety check.")
                os.replace(part, place / name)
            finally:
                part.unlink(missing_ok=True)    # up to 2 GB


def download(root: Path, key: str, status: Callable[[str, str], None], stop: threading.Event) -> bool:
    """Get one engine. The window named the size and the source before the click."""
    from .ai_voice import guarded   # it imports this module

    def work() -> None:
        status("downloading", "Checking the files.")
        engine, place = ENGINES[key], folder(root, key)
        archives = {place.parent / part.file.url.rpartition("/")[2]: part for part in engine.zips}
        for old in place.glob("*.part"):        # the program was closed while it unpacked
            old.unlink()
        need = sum(sum(part.take.values()) for part in engine.zips) + 250_000_000   # with the Vulkan version
        for archive, part in archives.items():
            if not archive.is_file():
                half = files._part(archive)
                need += part.file.size - (half.stat().st_size if half.is_file() else 0)
        root.mkdir(parents=True, exist_ok=True)
        if shutil.disk_usage(root).free < need:
            raise files._Problem(f"This needs {need / 1e9:.1f} GB of free space on the disk.")
        files.get_runtime(root, status, stop)
        for archive, part in archives.items():
            if not files._available(archive, part.file, stop):
                files._download(archive, part.file, status, stop)
        status("downloading", "Unpacking the files.")
        place.mkdir(parents=True, exist_ok=True)
        for archive, part in archives.items():
            _unpack(archive, part.take, place, stop)
        for name in _same():
            files._check(stop)
            half = files._part(place / name)
            shutil.copyfile(files.runtime_dir(root) / name, half)
            os.replace(half, place / name)
        for archive in archives:
            archive.unlink(missing_ok=True)     # hundreds of MB that nobody needs again
    return guarded(work, status, stop)


def remove(root: Path, key: str) -> None:
    place, end = folder(root, key), time.monotonic() + 8
    while place.is_dir():
        try:
            (place / _PROGRAM).unlink(missing_ok=True)      # first, so that half an engine never counts as a whole one
            shutil.rmtree(place)
        except PermissionError:     # it still ends, or an antivirus program looks at it
            if time.monotonic() > end:
                raise
            time.sleep(0.3)
    for part in ENGINES[key].zips:
        archive = place.parent / part.file.url.rpartition("/")[2]
        for file in (archive, files._part(archive)):
            file.unlink(missing_ok=True)

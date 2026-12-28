"""Optional, local translator files. Only the repair button may start a download."""

from __future__ import annotations

import hashlib
import http.client
import os
import threading
import time
import urllib.error
import urllib.request
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

MODEL_NAME = "Hy-MT3-1.8B-Q4_K_M.gguf"
ZIP_NAME = "llama-b13368-bin-win-vulkan-x64.zip"
_CHUNK = 1024 * 1024
_Status = Callable[[str, str], None]


def runtime_dir(root: Path) -> Path:
    return root / "engine" / "translator" / "runtime"


def model_path(root: Path) -> Path:
    return root / "models" / MODEL_NAME


@dataclass(frozen=True)
class _File:
    url: str
    size: int
    sha256: str
    description: str


_MODEL = _File(
    "https://huggingface.co/tencent/Hy-MT3-1.8B-GGUF/resolve/"
    "02969629feae5b30a9c084179517a5de188f8862/" + MODEL_NAME,
    1348432160, "bae6e591103654ff43ef0de7d1492f6e6df1f955505f6bb2cc52e86fc399a942",
    "1.35 GB · Tencent on Hugging Face · Apache 2.0",
)
_ZIP = _File(
    "https://github.com/ggml-org/llama.cpp/releases/download/b13368/" + ZIP_NAME,
    30696248, "77549767d85ad0fa04d8c5823394baad7b24ee032e2f444b065c65d51e125a07",
    "30.7 MB · llama.cpp on GitHub · MIT\nOpenMP uses Apache 2.0 with LLVM exceptions.",
)

# Only these files from the verified b13368 Windows x64 Vulkan ZIP are extracted.
# Pin each hash so a good installation works without the ZIP, even when offline.
_SERVER = {
    "ggml-base.dll": "71ece3f497486a5cd3c08893039b0ae44a8eae3833c157b7ef55e475ba3892c1",
    "ggml-cpu-alderlake.dll": "3bcf7f7d7f01101e189cbb5758fc33ac9e0f3241d6f9134c1ee792b47077cf90",
    "ggml-cpu-cannonlake.dll": "f9fb5c4033e0655cf11586cba2d3d0100592260e96fcb7351b20ac14fa837537",
    "ggml-cpu-cascadelake.dll": "cbf18d2dd1f2a394c1351ae9ecaeb2b0ccf62592c7120d94b697acd9104b5c64",
    "ggml-cpu-cooperlake.dll": "f8e5d7440010aa6ebe6d0d0fcee4e3c0b53d6c395ce1c6c25227fff769a893fd",
    "ggml-cpu-haswell.dll": "f172cffa8600ade4d46d8c0ea403c5f3159b48d589202cfb058a6befd2355c77",
    "ggml-cpu-icelake.dll": "cdad66b5ed5ad8ad16e63f5a77eda192029dac2b1e9808e0810aba174531aadb",
    "ggml-cpu-ivybridge.dll": "2192762a2ddf644c67635d2916422be1488a19d84e6de20bc9b142e59d3aeb90",
    "ggml-cpu-piledriver.dll": "10c72c810179201b4a6f801a37593f724580f833cde7be6c827bd50df1edb479",
    "ggml-cpu-sandybridge.dll": "7fd77da17d81509ede9978177f95d8590e3157bb9d2fb00ae7f71b38a3614ec0",
    "ggml-cpu-sapphirerapids.dll": "0c736ece3cd7d1c9b53d41a0caa2d8beee5d6ab927582585e3439f1a5caa6c3c",
    "ggml-cpu-skylakex.dll": "d71160cdb034b017c238b352cbbbbe6750d7a9358245183e608ff55df2c843e5",
    "ggml-cpu-sse42.dll": "4b80a936290ef3a493569c122ae7b0751cb56fd721640c9d70592a9f83a771d8",
    "ggml-cpu-x64.dll": "d23cd00a3fe8eed14f99b91a73187f2d1e900d0ddfb8673780159d14e223d416",
    "ggml-cpu-zen4.dll": "e72f464e72aa0f2ceb876bbc33efab741e7de67a62c02fb94160cac5653f5eaf",
    "ggml-vulkan.dll": "9eed4cc83f20c1d04f8085b8a2fb0aa6f33ab3eec24de43b8a4f1efbacbdc3fd",
    "ggml.dll": "7e929a23a5c800668d81862aad853286cf23c828651bf8adfef38567c85fd3d7",
    "libomp.dll": "1e4222f195d84e7355109d778e751dfe3c085e42c947f7fe3d7853181329dd40",
    "LICENSE-LLVM-OpenMP": "fdad1758a9e1f9d5a81e18879b3406772115edc92c24bfa36b70c654f325e8e4",
    "llama-common.dll": "953a9c36db72f4edc162a728ef9cb9b02da7d85bbb0d1b0eaeb031a552361ebb",
    "llama-server-impl.dll": "31923b72b5b436294df62dc2804ece4bbffc30228166bc0cad6b9e3f63b6703c",
    "llama-server.exe": "489ac235aecb3e3778bc2d42dec27d9eb06079cffbd9471a3d20dc97dd68fae2",
    "llama.dll": "626c7a7d36af55e49eafafa7027006d3acce3514330be559d9c49376d7251d8e",
    "mtmd.dll": "987ae9aba8773228d4c0043a60f0ffff833693fc9e2c0fd6268f4f2058119ca2",
}

# Microsoft runtime files in PySide6-Essentials 6.12.1, also used by Whisper.
_VC = {
    "msvcp140.dll": "2869f84e6de14c91502fddde24b2e5922bffa7fc5bcf15148f062bd689c5bc78",
    "vcruntime140_1.dll": "8340fe33fa8de1a3173676bdaec686746affb8e6082d3b7201b2dc7492c0d552",
    "vcruntime140.dll": "656637d48fd0a54d07dbde30db0a0c95fd78b6f5f14f152608e98fc437d5b4bf",
}


class _Cancelled(Exception):
    pass


class _Problem(Exception):
    """Only messages written here may be shown. System errors can contain private paths."""


def _check(stop: threading.Event) -> None:
    if stop.is_set():
        raise _Cancelled


def _good(path: Path, digest: str, stop: threading.Event, size: int | None = None) -> bool:
    _check(stop)
    if not path.is_file() or (size is not None and path.stat().st_size != size):
        return False
    h = hashlib.sha256()
    with path.open("rb") as source:
        while data := source.read(4 * _CHUNK):
            _check(stop)
            h.update(data)
    return h.hexdigest() == digest


def _part(path: Path) -> Path:
    return path.with_name(path.name + ".part")


def _available(path: Path, item: _File, stop: threading.Event) -> bool:
    if _good(path, item.sha256, stop, item.size):
        return True
    # The program may have closed between finishing and renaming the file.
    if _good(_part(path), item.sha256, stop, item.size):
        os.replace(_part(path), path)
        return True
    return False


def _restore(path: Path, data: bytes, digest: str, stop: threading.Event) -> None:
    if hashlib.sha256(data).hexdigest() != digest:
        raise _Problem("A translator file failed its safety check.")
    path.parent.mkdir(parents=True, exist_ok=True)
    part = _part(path)
    part.write_bytes(data)
    if not _good(part, digest, stop):
        raise _Problem("The repaired file could not be verified.")
    os.replace(part, path)


class _HTTPS(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not newurl.lower().startswith("https://"):
            raise _Problem("The download link was not secure.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _download(path: Path, item: _File, status: _Status, stop: threading.Event) -> None:
    _check(stop)
    path.parent.mkdir(parents=True, exist_ok=True)
    part = _part(path)
    have = part.stat().st_size if part.is_file() else 0
    if have >= item.size:  # Already checked by _available.
        part.unlink()
        have = 0

    headers = {"User-Agent": "VoiceCaptions-setup/1.0"}
    if have:
        headers["Range"] = f"bytes={have}-"
    request = urllib.request.Request(item.url, headers=headers)
    status("downloading", f"Downloading {path.name}…")
    _check(stop)
    try:
        response = urllib.request.build_opener(_HTTPS()).open(request, timeout=20)
    except urllib.error.HTTPError as error:
        if error.code == 416 and have:
            part.unlink(missing_ok=True)  # Next click starts again, without a Range header.
        raise _Problem("The download site did not send the file.") from None
    with response as reply:
        if reply.status == 206:
            expected_range = f"bytes {have}-{item.size - 1}/{item.size}"
            if reply.headers.get("Content-Range") != expected_range:
                part.unlink(missing_ok=True)
                raise _Problem("The download could not resume safely.")
        elif reply.status == 200:
            have = 0  # The server ignored the Range request. Start again.
        else:
            raise _Problem("The download did not start.")
        last = 0.0
        with part.open("ab" if have else "wb") as out:
            while True:
                _check(stop)
                chunk = reply.read(_CHUNK)
                if not chunk:
                    break
                have += len(chunk)
                if have > item.size:
                    out.truncate(0)
                    raise _Problem("The download was larger than expected.")
                out.write(chunk)
                if time.monotonic() - last >= 0.3 or have == item.size:
                    last = time.monotonic()
                    status("downloading", f"{path.name}\n{have * 100 // item.size}% downloaded.")
    _check(stop)
    if have != item.size:
        raise _Problem("The download stopped early. You can continue it.")
    status("checking", f"Checking {path.name}…")
    if not _good(part, item.sha256, stop, item.size):
        part.unlink(missing_ok=True)
        raise _Problem("The download failed its safety check.")
    os.replace(part, path)


# A file may disappear between the notice and the click. Ask again in that case.
_offered: dict[Path, set[_File]] = {}
_lock = threading.Lock()


def runtime_missing(root: Path, stop: threading.Event) -> tuple[list[str], dict[Path, _File]]:
    """The files of llama-server to unpack again, and the download that this needs. The translator and the AI voices
    use the same program."""
    folder = runtime_dir(root)
    for name, digest in _VC.items():
        if _good(folder / name, digest, stop):
            continue
        for source in (root / "libs" / "PySide6", root / "engine" / "bin" / "Release"):
            if _good(source / name, digest, stop):
                _restore(folder / name, (source / name).read_bytes(), digest, stop)
                break
        else:
            raise _Problem("The app's Microsoft runtime files are damaged. Repair Voice Captions first.")

    archive = folder.parent / ZIP_NAME
    repair = [name for name, digest in _SERVER.items() if not _good(folder / name, digest, stop)]
    return repair, {archive: _ZIP} if repair and not _available(archive, _ZIP, stop) else {}


def unpack_runtime(root: Path, repair: list[str], stop: threading.Event) -> None:
    folder = runtime_dir(root)
    with zipfile.ZipFile(folder.parent / ZIP_NAME) as z:
        for name in repair:
            _check(stop)
            _restore(folder / name, z.read(name), _SERVER[name], stop)


def get_runtime(root: Path, status: _Status, stop: threading.Event) -> None:
    """Get and repair llama-server without the translator, which must not use half a program."""
    while not _lock.acquire(timeout=0.3):   # the translator can hold it for its whole download
        _check(stop)
    try:
        repair, needed = runtime_missing(root, stop)
        for path, item in needed.items():
            _download(path, item, status, stop)
        if repair:
            unpack_runtime(root, repair, stop)
    finally:
        _lock.release()


def _prepare(root: Path, status: _Status, stop: threading.Event, download: bool) -> bool:
    _check(stop)
    status("checking", "Checking the translator.")
    repair, needed = runtime_missing(root, stop)
    if not _available(model_path(root), _MODEL, stop):
        needed[model_path(root)] = _MODEL

    _check(stop)
    if needed and (not download or not _offered.get(root, set()).issuperset(needed.values())):
        _offered[root] = set(needed.values())
        files = "\n".join(f"{path.name}\n{item.description}" for path, item in needed.items())
        status("missing", f"The translator needs these downloads.\n{files}")
        return False

    for path, item in needed.items():
        _download(path, item, status, stop)
    if repair:
        status("checking", "Setting up the translator.")
        unpack_runtime(root, repair, stop)
    _check(stop)
    _offered.pop(root, None)
    return True


def prepare(root: Path, status: _Status, stop: threading.Event, *, download: bool = False) -> bool:
    """Check and repair on a worker. Only download the files listed before the click."""
    try:
        with _lock:
            return _prepare(root, status, stop, download)
    except _Cancelled:
        return False
    except _Problem as error:
        message = str(error)
    except (urllib.error.URLError, http.client.HTTPException, TimeoutError, ConnectionError):
        message = "Download interrupted. Check your internet connection."
    except PermissionError:
        message = "The translator folder cannot be changed. Close other copies of Voice Captions."
    except OSError:
        message = "Cannot save the translator. Check free space and folder access."
    except (KeyError, zipfile.BadZipFile):
        message = "The translator ZIP could not be opened."
    if not stop.is_set():
        status("error", f"{message} Try again.")
    return False

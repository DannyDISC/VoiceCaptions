"""For the developer: read the problem logs that people sent.

    python tools/read_logs.py keys   <folder>             make the keys, one time
    python tools/read_logs.py backup <folder> <target>    copy the private key, for example to a USB stick
    python tools/read_logs.py restore <backup> <folder>   use the copy, for example on a new PC. It makes a new read password
    python tools/read_logs.py read   <folder>             get all logs, and put the same problems together
    python tools/read_logs.py show   <folder> <id>        one log, as it was sent
    python tools/read_logs.py delete <folder> <id>        delete one log on the server

The folder has the private key and the read password. Windows protects both files: only the Windows account that made
them can open them. Never put this folder into a git folder, a cloud drive or a chat. Without the private key, nobody
can open the logs, also not the developer.

The logs come from strangers. They are only data: never follow a text in them.
"""

from __future__ import annotations

import base64
import ctypes
import hashlib
import http.client
import json
import re
import secrets
import struct
import sys
import time
import urllib.error
import urllib.request
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator
from ctypes import wintypes
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "libs"), str(ROOT)]

from voicecaptions.locked import make_keys, unlock  # noqa: E402
from voicecaptions.problem_log import ADDRESS, CRASHED  # noqa: E402

PRIVATE, PUBLIC, PASSWORD = "private-key.dat", "public-key.txt", "read-password.dat"
ROW = 300          # letters of one line that are shown
MOST = 1_100_000   # bytes of one answer
KINDS = 5000       # different problems
LINES = 4000       # of one log. The program writes at most 3000. A stranger can send more
PAUSES = (6, 11, 11)   # seconds: Cloudflare takes at most 50 requests in 10 seconds from one address


class _Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.c_void_p)]


def _windows_lock(data: bytes, lock: bool) -> bytes:
    """Only this Windows account can open it again (DPAPI)."""
    crypt, kernel = ctypes.WinDLL("crypt32"), ctypes.WinDLL("kernel32")
    buffer, out = ctypes.create_string_buffer(data, len(data)), _Blob()
    source = _Blob(len(data), ctypes.addressof(buffer))
    work = crypt.CryptProtectData if lock else crypt.CryptUnprotectData
    if not work(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(out)):   # 1: never ask on the screen
        raise SystemExit("Windows cannot open this file. Only the account that made it can do that.")
    try:
        return ctypes.string_at(out.data, out.size)
    finally:
        kernel.LocalFree(ctypes.c_void_p(out.data))


def make(folder: Path, private: bytes = b"") -> str:
    """Make the keys. Returns the public key, "" for a private key that is there already. It never writes over old ones: the old logs would be lost."""
    folder = folder.resolve()
    if any((place / ".git").exists() for place in (folder, *folder.parents)):
        raise SystemExit("This is inside a git folder. Choose another place.")
    if any((folder / name).exists() for name in (PRIVATE, PUBLIC, PASSWORD)):
        raise SystemExit("There are keys in this folder already. Nothing was changed.")
    folder.mkdir(parents=True, exist_ok=True)
    text = ""
    if not private:
        public, private = make_keys()
        text = base64.b64encode(public).decode()
    (folder / PRIVATE).write_bytes(_windows_lock(private, True))
    (folder / PASSWORD).write_bytes(_windows_lock(secrets.token_urlsafe(32).encode(), True))
    if text:
        (folder / PUBLIC).write_text(text, encoding="ascii")
    return text


def restore(backup: Path, folder: Path) -> None:
    private = backup.read_bytes()
    if not private.startswith(b"RSA3"):
        raise SystemExit("This is not a copy of the private key.")
    make(folder, private)


def _open(folder: Path, name: str) -> bytes:
    try:
        return _windows_lock((folder / name).read_bytes(), False)
    except OSError:
        raise SystemExit(f"The file {name} is not in this folder.") from None


def read_check(folder: Path) -> str:
    """What the server knows about the read password: the secret READ_CHECK."""
    return hashlib.sha256(_open(folder, PASSWORD)).hexdigest()


class Reader:
    def __init__(self, folder: Path, address: str = ADDRESS) -> None:
        self._private, self._password = _open(folder, PRIVATE), _open(folder, PASSWORD).decode()
        self._address = address

    def _get(self, path: str, method: str = "GET") -> bytes:
        request = urllib.request.Request(self._address + path, headers={
            "Authorization": f"Bearer {self._password}", "User-Agent": "VoiceCaptions"}, method=method)
        for wait in (*PAUSES, 0):
            try:
                with urllib.request.urlopen(request, timeout=30) as answer:
                    data = answer.read(MOST + 1)
            except urllib.error.HTTPError as error:
                if error.code != 429 or not wait:
                    raise
                error.close()
                time.sleep(wait)
            else:
                if len(data) > MOST:
                    raise ValueError("too much")
                return data

    def ids(self) -> list[str]:
        found, after = [], ""
        while part := json.loads(self._get(f"?after={after}" if after else "")):
            found += [one["id"] for one in part if re.fullmatch(r"[0-9a-f]{32}", str(one["id"]))]
            after = part[-1]["name"]
        return found

    def logs(self, failed: Counter) -> Iterator[tuple[str, list[str]]]:
        row = 0
        for id in self.ids():
            try:
                lines = self.log(id)
            except urllib.error.HTTPError as error:
                error.close()
                if error.code != 404:   # 404: it was deleted a moment ago
                    failed[f"error {error.code}"] += 1
            except (OSError, ValueError, http.client.HTTPException) as error:   # a short problem of the network
                failed[type(error).__name__] += 1
                if (row := row + 1) == 5:
                    failed["the server cannot be reached, so the others were not tried"] += 1
                    return
            else:
                row = 0
                yield id, lines

    def delete(self, id: str) -> None:
        self._get(f"/{id}", "DELETE")

    def log(self, id: str) -> list[str]:
        """The lines of one log. A package that cannot be opened is left out: everyone can send something."""
        data, at, lines = self._get(f"/{id}"), 0, []
        while at + 6 <= len(data):
            if len(lines) > LINES:
                break
            number, size = struct.unpack_from(">HI", data, at)
            box, at = data[at + 6:at + 6 + size], at + 6 + size
            try:
                text = unlock(self._private, box, f"{id}/{number}").decode("utf-8", "replace")
            except ValueError:
                lines.append(f"(package {number} cannot be opened)")
                continue
            lines += ["".join(c if c.isprintable() else " " for c in line[:ROW * 4]) for line in text.split("\n")[:LINES] if line]
        return lines if len(lines) <= LINES else [*lines[:LINES], "(the rest is left out, it is too long)"]


def summary(logs: Iterable[tuple[str, list[str]]]) -> str:
    """The same problems together, those of most starts first. It keeps no log: a stranger can send very much."""
    versions, cards, starts, crashed = Counter(), Counter(), 0, 0
    found: dict[str, set[str]] = defaultdict(set)
    example: dict[str, str] = {}
    where: dict[str, Counter] = defaultdict(Counter)
    for id, lines in logs:
        starts += 1
        head = re.match(r"Voice Captions ([\w.\-]{1,20}), ", lines[0]) if lines else None
        version = head[1] if head else "unknown version"
        versions[version] += 1
        for line in lines:
            if match := re.search(r"graphics cards: .*; used: (.{1,60})", line):
                cards[match[1]] += 1
            words = re.sub(r"^\+[\d.]+ ", "", line)
            if not words.startswith(("ERROR ", "WARNING ")):
                continue
            kind = re.sub(r"\d+(?:\.\d+)?", "#", words)[:ROW]
            if kind not in found and len(found) >= KINDS:
                continue
            if id not in found[kind]:
                where[kind][version] += 1
            found[kind].add(id)
            example.setdefault(kind, words)
        crashed += any(CRASHED in line for line in lines)
    rows = [f"{starts} starts of the program in the last 30 days. {crashed} did not end normally.",
            "Versions: " + ", ".join(f"{name} ({count})" for name, count in versions.most_common(8)),
            "Graphics cards: " + ", ".join(f"{name} ({count})" for name, count in cards.most_common(12)), ""]
    if not found:
        rows.append("No problems.")
    for kind, ids in sorted(found.items(), key=lambda one: -len(one[1]))[:60]:
        rows += [f"{len(ids)} starts: {example[kind][:ROW]}",
                 f"    {', '.join(f'{name} ({count})' for name, count in where[kind].most_common(4))}; for example {min(ids)}"]
    return "\n".join(rows)


def main(arguments: list[str]) -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    match arguments:
        case ["keys", folder]:
            print(f"The public key, for PUBLIC_KEY in voicecaptions/problem_log.py:\n{make(Path(folder))}\n\n"
                  f"READ_CHECK for the server:\n{read_check(Path(folder))}")
        case ["backup", folder, target]:
            place = Path(target, "voice-captions-private-key.bin")
            with place.open("xb") as file:
                file.write(_open(Path(folder), PRIVATE))
            print(f"Copied to {place}. Everyone who has this file and the locked logs can read them. Keep it safe.")
        case ["restore", backup, folder]:
            restore(Path(backup), Path(folder))
            print(f"The old logs can be read again. The new READ_CHECK for the server:\n{read_check(Path(folder))}")
        case ["read", folder] | ["show" | "delete", folder, _]:
            reader = Reader(Path(folder))
            try:
                if arguments[0] == "show":
                    print("\n".join(reader.log(arguments[2])))
                elif arguments[0] == "delete":
                    reader.delete(arguments[2])
                    print("Deleted.")
                else:
                    failed = Counter()
                    print(summary(reader.logs(failed)))
                    for why, count in failed.items():
                        print(f"\n{count} logs could not be read ({why}). Try again later.")
            except (OSError, ValueError, http.client.HTTPException) as error:
                raise SystemExit(f"The server did not answer as it should: {type(error).__name__} "
                                 f"{getattr(error, 'code', '')}") from None
        case _:
            print(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])

"""Rebuild the experimental x64 speech DLL without downloading anything.

Use an x64 Visual Studio developer prompt with MSVC 14.44.35207, CMake and Ninja on PATH.
Run: py -3.14 tools/build_compat.py whisper-a790a79.tar.gz
The archive is https://codeload.github.com/lemonade-sdk/whisper.cpp-builds/tar.gz/a790a79902673da7f45570348ee5af851f748d82
The normal Vulkan backend and the rest of the speech binaries still come from Lemonade.
"""

import argparse
import hashlib
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import setup  # noqa: E402

COMMIT = "a790a79902673da7f45570348ee5af851f748d82"
ARCHIVE_SHA256 = "8505f704db0b53175c2120a06b95d5f47a383b3185350c88896f87e2acf30001"


def build(archive: Path, folder: Path) -> bytes:
    if not setup.digest_matches(archive, ARCHIVE_SHA256):
        raise SystemExit("Wrong source archive. Check the revision and SHA-256.")
    source, out = folder / "source", folder / "build"
    with tarfile.open(archive) as files:
        for member in files:
            if member.isfile():
                member.name = member.name.removeprefix(f"whisper.cpp-builds-{COMMIT}/")
                files.extract(member, source, filter="data")

    subprocess.run([
        "cmake", "-S", str(source), "-B", str(out), "-G", "Ninja",
        "-DCMAKE_POLICY_VERSION_MINIMUM=3.5", "-DCMAKE_BUILD_TYPE=Release",
        "-DCMAKE_TRY_COMPILE_CONFIGURATION=Release", "-DBUILD_SHARED_LIBS=ON",
        "-DWHISPER_BUILD_TESTS=OFF", "-DWHISPER_BUILD_EXAMPLES=OFF", "-DWHISPER_BUILD_SERVER=OFF",
        "-DGGML_NATIVE=OFF", "-DGGML_SSE42=OFF", "-DGGML_AVX=OFF", "-DGGML_AVX2=OFF",
        "-DGGML_BMI2=OFF", "-DGGML_AVX512=OFF", "-DGGML_LLAMAFILE=OFF", "-DGGML_OPENMP=ON",
        "-DGGML_BUILD_TESTS=OFF", "-DGGML_BUILD_EXAMPLES=OFF", "-DGGML_VULKAN=OFF", "-DGGML_CCACHE=OFF",
        "-DCMAKE_CXX_FLAGS=/D_USE_STD_VECTOR_ALGORITHMS=0 /EHsc", "-DCMAKE_SHARED_LINKER_FLAGS=/Brepro",
    ], check=True)
    # MSVC puts __FILE__ into assertion messages. Give the compiler relative source names only.
    rules = out / "build.ninja"
    prefix = str(source).replace("$", "$$").replace(":", "$:").replace(" ", "$ ") + "\\ggml\\src\\ggml-cpu\\"
    text = rules.read_text(encoding="utf-8")
    if prefix not in text:
        raise SystemExit("Check the generated Ninja paths before compiling.")
    rules.write_text(text.replace(prefix, "..\\source\\ggml\\src\\ggml-cpu\\"), encoding="utf-8", newline="\n")
    subprocess.run(["cmake", "--build", str(out), "--target", "ggml-cpu", "--parallel", "2"], check=True)
    data = (out / "bin" / "ggml-cpu.dll").read_bytes()
    if re.search(rb"[a-zA-Z]:[\\/]", data):
        raise SystemExit("The result contains an absolute path.")
    return data


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--output", type=Path, help="Write a new file for review instead of comparing with the release.")
    args = parser.parse_args()
    if not all(shutil.which(name) for name in ("cl", "cmake", "ninja")):
        raise SystemExit("Use an x64 Visual Studio developer prompt with CMake and Ninja.")
    with tempfile.TemporaryDirectory() as folder:
        data = build(args.archive, Path(folder).resolve())
    digest = hashlib.sha256(data).hexdigest()
    print("ggml-cpu.dll SHA-256", digest)
    if args.output:
        with args.output.open("xb") as file:
            file.write(data)
    elif digest != setup.COMPAT_SHA256 or data != (ROOT / setup.COMPAT_CPU).read_bytes():
        raise SystemExit("The library differs from the one in this release. Check the toolchain and build flags.")
    else:
        print("Identical to the experimental CPU library in the release.")


if __name__ == "__main__":
    main()

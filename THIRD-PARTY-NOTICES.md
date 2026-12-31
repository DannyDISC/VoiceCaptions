# Parts made by others

The code of Voice Captions itself is under the MIT License: see `LICENSE`.
That licence is only for the code of this project. The parts in this list were made by others, and each one keeps its own licence.

These parts are in the release zip, not in the code on GitHub. The licence texts are in the folder `licenses`, or next to the part. All paths start in the folder `VoiceCaptions` of the zip.
"Changed?" says whether Voice Captions changed the part.

| Part | Version | Made by | Licence (SPDX) | Where in the zip | Licence text | Source | Changed? |
|---|---|---|---|---|---|---|---|
| Qt: Core, GUI, Widgets and two plugins | 6.12.1 | The Qt Company and others | LGPL-3.0-only | `libs/PySide6` | `licenses/LGPL-3.0.txt`, `licenses/GPL-3.0.txt` | See [Qt](#qt) | No |
| Qt for Python: PySide6, shiboken6 | 6.12.1 | The Qt Company and others | LGPL-3.0-only | `libs/PySide6`, `libs/shiboken6` | `licenses/LGPL-3.0.txt`, `licenses/GPL-3.0.txt` | See [Qt](#qt) | No |
| Code from others inside Qt, such as FreeType, HarfBuzz, libpng, PCRE2 and zlib | See the text file | See the text file | MIT, BSD, Zlib, FTL and others: see the text file | Inside the Qt files | `licenses/Qt-6.12.1-inner-parts.txt` | https://github.com/qt/qtbase/tree/v6.12.1 | No |
| Python | 3.14.11 | Python Software Foundation | PSF-2.0 | `python` | `python/LICENSE.txt` | https://github.com/python/cpython/tree/v3.14.11 | No. Parts that are not needed are left out |
| Code from others inside Python: OpenSSL 3.5.10, SQLite 3.50.4, expat 2.11.0, zlib-ng 2.2.5, libffi 3.4.4, bzip2 1.0.8, xz 5.2.5, Zstandard 1.6.0, libmpdec 4.0.0, mimalloc and more | See left | See the text file | Apache-2.0, MIT, BSD, Zlib, public domain and others: see the text file | `python` | `licenses/Python-3.14.11-inner-parts.txt`, `python/LICENSE.txt` | https://github.com/python/cpython/tree/v3.14.11 | No |
| NumPy | 2.5.5 | NumPy Developers | BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0 | `libs/numpy` | `libs/numpy-2.5.5.dist-info/licenses` | https://github.com/numpy/numpy/tree/v2.5.5 | No |
| OpenBLAS, LAPACK and the GCC runtime, inside NumPy | See the text file | See the text file | BSD-3-Clause, BSD-3-Clause-Open-MPI, GPL-3.0-or-later WITH GCC-exception-3.1 | `libs/numpy.libs` | `libs/numpy-2.5.5.dist-info/licenses/LICENSE.txt` | https://github.com/numpy/numpy/tree/v2.5.5 | No |
| ONNX Runtime | 1.32.0 | Microsoft | MIT. Parts inside it have other licences, such as [Eigen](#eigen-inside-onnx-runtime) (MPL-2.0) | `libs/onnxruntime` | `libs/onnxruntime/LICENSE`, `libs/onnxruntime/ThirdPartyNotices.txt` | https://github.com/microsoft/onnxruntime/tree/v1.32.0 | No |
| PyAudioWPatch, made from PyAudio | 0.2.12.9 | S0D3S; PyAudio: Hubert Pham | Apache-2.0 AND MIT | `libs/pyaudiowpatch`, `libs/_portaudiowpatch.cp314-win_amd64.pyd` | `licenses/PyAudioWPatch.txt`, `licenses/Apache-2.0.txt` | https://github.com/s0d3s/PyAudioWPatch/tree/v0.2.12.9 | No |
| PortAudio, changed by S0D3S | 19.7.0-devel | Ross Bencina, Phil Burk and others | MIT | Inside `libs/_portaudiowpatch.cp314-win_amd64.pyd` | `licenses/PortAudio.txt` | https://github.com/s0d3s/PyAudioWPatch/tree/v0.2.12.9/portaudio_v19 | No |
| MinGW-w64 runtime, with winpthreads | Not named in the files | The mingw-w64 project; winpthreads also by Lockless Inc. | Several free licences, like BSD and MIT: see the text file | Inside `libs/_portaudiowpatch.cp314-win_amd64.pyd`, and inside the file in `libs/numpy.libs` whose name starts with `libscipy_openblas64_` (winpthreads is only in that one) | `licenses/MinGW-w64-runtime.txt` | https://github.com/mingw-w64/mingw-w64 | No |
| GCC runtime | 13.4 and 14.4 | Free Software Foundation | GPL-3.0-or-later WITH GCC-exception-3.1 | Inside `libs/_portaudiowpatch.cp314-win_amd64.pyd` | `licenses/GCC-runtime-exception.txt`, `licenses/GPL-3.0.txt` | https://gcc.gnu.org/ | No |
| OpenVR: `openvr_api.dll` | SDK 2.18.4 | Valve Corporation | BSD-3-Clause | `libs/openvr_api.dll` | `licenses/OpenVR.txt` | https://github.com/ValveSoftware/openvr/tree/v2.18.4 | No |
| websocket-client | 1.9.2 | engn33r, liris and others | Apache-2.0 | `libs/websocket` | `libs/websocket_client-1.9.2.dist-info/licenses/LICENSE` | https://github.com/websocket-client/websocket-client/tree/v1.9.2 | No |
| whisper.cpp and ggml (the speech engine) | Development version between 1.8.3 and 1.8.4, with ggml 0.9.7, commit a790a79 | The ggml authors; built by the Lemonade project | MIT | `engine/bin/Release` | `licenses/whisper.cpp.txt` | https://github.com/lemonade-sdk/whisper.cpp-builds/tree/a790a79902673da7f45570348ee5af851f748d82 | No |
| ggml CPU backend for experimental older-processor support | 0.9.7, same revision, built for baseline Windows x64 without AVX2 | The ggml authors, built by Voice Captions | MIT | `voicecaptions/native/ggml-cpu.dll`, also used in `engine/bin/Experimental` | `licenses/whisper.cpp.txt` | https://github.com/lemonade-sdk/whisper.cpp-builds/tree/a790a79902673da7f45570348ee5af851f748d82/ggml | Build flags only |
| cpp-httplib | 0.20.0 | Yuji Hirose | MIT | Inside `whisper-server.exe` | `licenses/cpp-httplib.txt` | https://github.com/yhirose/cpp-httplib/tree/v0.20.0 | No |
| JSON for Modern C++ | 3.11.2 | Niels Lohmann and others | MIT | Inside `whisper-server.exe` | `licenses/nlohmann-json.txt` | https://github.com/nlohmann/json/tree/v3.11.2 | No |
| stb_vorbis | 1.22 | Sean Barrett | MIT OR Unlicense | Inside `whisper-server.exe` | `licenses/stb_vorbis.txt` | https://github.com/nothings/stb | No |
| miniaudio | 0.11.24 | David Reid | Unlicense OR MIT-0 | Inside `whisper-server.exe` | `licenses/miniaudio.txt` | https://github.com/mackron/miniaudio/tree/0.11.24 | No |
| llamafile sgemm | Copy inside whisper.cpp | Mozilla Foundation | MIT | Inside `ggml-cpu.dll` | `licenses/llamafile-sgemm.txt` | https://github.com/mozilla-ai/llamafile | No |
| YaRN, a short piece of code | Copy inside whisper.cpp | Jeffrey Quesnelle and Bowen Peng | MIT | Inside `ggml-cpu.dll` | `licenses/YaRN.txt` | https://github.com/jquesnelle/yarn | No |
| Arm Optimized Routines, short pieces of code | Copy inside whisper.cpp | Arm Limited | MIT OR Apache-2.0 WITH LLVM-exception | Inside `ggml-cpu.dll` | `licenses/Arm-optimized-routines.txt` | https://github.com/ARM-software/optimized-routines | No |
| FP16, short pieces of code | Copy inside whisper.cpp | Facebook, Georgia Institute of Technology, Google | MIT | Inside the `ggml` DLLs | `licenses/FP16.txt` | https://github.com/Maratyszcza/FP16 | No |
| Vulkan-Hpp and Vulkan-Headers | Not named by the builder | The Khronos Group | Apache-2.0 OR MIT | Inside `ggml-vulkan.dll` | `licenses/Vulkan-headers.txt` | https://github.com/KhronosGroup/Vulkan-Hpp, https://github.com/KhronosGroup/Vulkan-Headers | No |
| Silero VAD (hears when someone talks) | 6.3 | Silero Team | MIT | `models/silero_vad.onnx` | `licenses/Silero-VAD.txt` | https://github.com/snakers4/silero-vad/tree/v6.3 | No |
| YAMNet (sound labels) | 1 | Google; ONNX file by audiomagic | Apache-2.0 | `models/yamnet.onnx`, `models/yamnet_class_map.csv` | `licenses/YAMNet.txt`, `licenses/Apache-2.0.txt` | https://huggingface.co/audiomagic/yamnet-onnx/tree/f25b741c2f0bdc6d7e6db24b5fddda23347dbafd | Not by us: see [YAMNet](#yamnet-and-the-names-of-the-sounds) |
| AudioSet ontology (the names of the sounds) | Not named | Google | CC-BY-SA-4.0 | `models/yamnet_class_map.csv` | `licenses/CC-BY-SA-4.0.txt` | https://github.com/audioset/ontology | Not by us: Google took 521 names from it |
| Microsoft Visual C++ runtime | See the files | Microsoft | Microsoft's own terms, not open source | See [below](#microsoft-visual-c-runtime) | `python/LICENSE.txt` | https://learn.microsoft.com/en-us/visualstudio/releases/2022/redistribution | No |

## Qt

This program uses Qt® 6.12.1 and Qt for Python 6.12.1. Copyright (C) The Qt Company Ltd. and other contributors.
They are used under the GNU Lesser General Public License, version 3 (LGPL-3.0). They were not changed.
The texts are in `licenses/LGPL-3.0.txt` and `licenses/GPL-3.0.txt`.

**You may use your own version of Qt.** Replace the files in `libs/PySide6` and `libs/shiboken6` with a version that fits.
You may also change Qt, and use reverse engineering to find faults in such changes. Nothing in the licence of Voice Captions forbids this.

**The source code**, free to download, for exactly these versions:

- Qt 6.12.1, only the part that is used here (qtbase): https://download.qt.io/archive/qt/6.12/6.12.1/submodules/qtbase-everywhere-src-6.12.1.tar.xz
- Qt 6.12.1, everything: https://download.qt.io/archive/qt/6.12/6.12.1/single/
- Qt for Python 6.12.1: https://download.qt.io/official_releases/QtForPython/pyside6/PySide6-6.12.1-src/
- The same code on GitHub: https://github.com/qt/qtbase/tree/v6.12.1 and https://github.com/pyside/pyside-setup/tree/v6.12.1

The files `qtbase-everywhere-src-6.12.1.tar.xz` and `pyside-setup-everywhere-src-6.12.1.tar.xz` are also next to the zip, on the release page of Voice Captions.

The folders `libs/pyside6_essentials-6.12.1.dist-info` and `libs/shiboken6-6.12.1.dist-info` also have the licence for paying customers of Qt. This program does not use that one.

Portions of this software are copyright (C) 2026 The FreeType Project (www.freetype.org). All rights reserved.

## Eigen, inside ONNX Runtime

ONNX Runtime contains Eigen 5.0.1 under the Mozilla Public License 2.0. The licence text is in `libs/onnxruntime/ThirdPartyNotices.txt`.
The source code is free to download: https://github.com/eigen-mirror/eigen/tree/bc3b39870ecb690a623a3f49149a358b95c5781d
The small changes that ONNX Runtime made are here: https://github.com/microsoft/onnxruntime/tree/v1.32.0/cmake/patches/eigen
Voice Captions did not change it.

## YAMNet and the names of the sounds

YAMNet is made by Google and is under the Apache License 2.0. audiomagic converted it from TensorFlow to ONNX with the tool tf2onnx. The weights (the numbers inside the model) were not changed. Voice Captions uses the files of audiomagic without changes.

The names of the sounds in `models/yamnet_class_map.csv` come from the AudioSet ontology by Google, under [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/). Google made this list of 521 names from the ontology. Voice Captions and audiomagic did not change the file. This licence is only for the list of names, not for the program.

## Microsoft Visual C++ runtime

These files belong to Microsoft and are not open source:

- `msvcp140*.dll`, `vcruntime140*.dll` and `vcomp140.dll` in `libs/PySide6`
- the same files in `libs/shiboken6`
- `msvcp140.dll`, `vcruntime140.dll`, `vcruntime140_1.dll` and `vcomp140.dll` copied from Qt for Python to `engine/bin/Release`
- the first three of those files copied to `engine/translator/runtime` when using translation
- `vcruntime140.dll` and `vcruntime140_1.dll` in `python`, also copied to `update/helper` while the program updates itself
- the file whose name starts with `msvcp140` in `libs/numpy.libs`

They came inside the packages of Qt for Python, Python and NumPy, and were not changed.
You may use them only on Windows, together with this program. Do not change them, and do not remove Microsoft's copyright notices.
Microsoft's conditions are in `python/LICENSE.txt`, under "Additional Conditions for this Windows binary build", and at the address in the table.

## Whisper models

The two big speech files, `ggml-large-v3-q5_0.bin` and `ggml-medium-q5_0.bin`, are **not** in the zip. "Download Files.bat" gets them from Hugging Face:
https://huggingface.co/ggerganov/whisper.cpp/tree/5359861c739e955e79d9a303bcbc70fb988958b1

The models are made by OpenAI (Copyright (c) 2022 OpenAI) and converted by the whisper.cpp project. The licence there is MIT. OpenAI's own pages say MIT (https://github.com/openai/whisper) and Apache-2.0 (Hugging Face). Both allow free use.

## Optional translation of captions and replies

These parts are downloaded from their original publishers only after the user chooses to download them.
The app ZIP does not contain the optional translation engine or model.

| Part | Version and source | Licence | Licence text |
|---|---|---|---|
| Tencent Hy-MT3 translation weights | [1.8B Q4_K_M](https://huggingface.co/tencent/Hy-MT3-1.8B-GGUF/tree/02969629feae5b30a9c084179517a5de188f8862), unchanged | Apache-2.0 | `licenses/Hy-MT3.txt` |
| llama.cpp and ggml | [b13368 Windows x64 Vulkan](https://github.com/ggml-org/llama.cpp/releases/tag/b13368), selected files unchanged | MIT for the project | `licenses/llama.cpp.txt` |
| LLVM OpenMP (`libomp.dll`) | Included with that build, unchanged | Apache-2.0 WITH LLVM-exception and included notices | `licenses/LLVM-OpenMP.txt` |

## Optional graphics engines

These files are downloaded from the llama.cpp releases on GitHub only after the user presses **Download** for this engine in
**Settings > Graphics engine**. The app ZIP does not contain them, and this project does not pass them on.

| Part | Version and source | Licence |
|---|---|---|
| llama.cpp and ggml for ROCm (`ggml-hip.dll`) | [b13368 Windows x64 ROCm 10.0](https://github.com/ggml-org/llama.cpp/releases/tag/b13368), unchanged | MIT |
| AMD HIP runtime (`amdhip64_7.dll`), AMD code object manager (`amd_comgr.dll`), `rocm_kpack.dll` | Included with that build, unchanged | HIP: MIT. Code object manager: University of Illinois/NCSA. AMD's [licence page](https://rocm.docs.amd.com/en/docs-10.0.0/about/license.html) does not name `rocm_kpack.dll` |
| llama.cpp and ggml for CUDA (`ggml-cuda.dll`) | [b13368 Windows x64 CUDA 13.5](https://github.com/ggml-org/llama.cpp/releases/tag/b13368), unchanged | MIT |
| NVIDIA CUDA runtime and cuBLAS (`cudart64_13.dll`, `cublas64_13.dll`, `cublasLt64_13.dll`) | Second file of the same release, unchanged | [NVIDIA CUDA Toolkit licence](https://docs.nvidia.com/cuda/eula/index.html). Only for PCs with an NVIDIA graphics card |

## Optional AI voices

These files are downloaded from Hugging Face only after the user presses **Download** for this voice. The app ZIP does not
contain them. They run in the same llama.cpp program as the translator.

| Part | Version and source | Licence | Licence text |
|---|---|---|---|
| ZONOS3-Mini by Zyphra, two GGUF files | [ggml-org/ZONOS3-Mini-GGUF](https://huggingface.co/ggml-org/ZONOS3-Mini-GGUF/tree/932e429e3c75b5eda8325bf9c21f6c3d2b3059e2), unchanged | Apache-2.0 (model card) | `licenses/Apache-2.0.txt` |
| VoxCPM2 by OpenBMB, two GGUF files | [ggml-org/VoxCPM2-GGUF](https://huggingface.co/ggml-org/VoxCPM2-GGUF/tree/7ea3060b0878d56dc14325b24daadd18de7a943c), unchanged | Apache-2.0 (model card) | `licenses/Apache-2.0.txt` |

The voice samples in `voicecaptions/voices` are part of this project (MIT). VoxCPM2 made both voices from a description in
words, and VoxCPM2 and ZONOS3-Mini then said a sentence in each language. No recording of a person was used.
The ready-made voices inside the ZONOS3-Mini files are never used.

## Voices that a person finds with "Find more voices"

The program can show a list of voices from Hugging Face, and download the one that the person chooses. They are not part of
this project, and no release contains or names one of them. Each has its own licence, which the program shows before the
download. Many of them allow only non-commercial use (CC BY-NC 4.0). The person who downloads a voice must follow its licence.

## The program that runs the translator and the AI voices

The translator runs without its web interface. The upstream DLL still contains embedded web assets
and third-party code with their own terms. Review those notices before redistributing any upstream
binaries. The build excludes the translator ZIP and its extracted files.

## Names of other companies

Voice Captions is an independent project. It is not made by, connected to or approved by VRChat, XSOverlay, Valve (Steam, SteamVR), Discord, OpenAI, Google, Microsoft, Tencent, NVIDIA, AMD or Intel. Their names are only used to say what the program works with.
Qt is a registered trademark of The Qt Company Ltd. and its subsidiaries. All other trademarks belong to their owners.

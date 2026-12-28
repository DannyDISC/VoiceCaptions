"""A process of its own for a voice that other people made (found_voice.py). It cannot take the program down with it.

It gets one line with numbers, the letters, and answers with the sound: its size in bytes and 16 bit samples. The size
is -1 when the voice did not work.
"""

from __future__ import annotations

import ctypes
import json
import struct
import sys
from pathlib import Path

import numpy as np

# onnxruntime needs these two, and not every PC has them. In the program itself, PySide6 brings them.
for _name in ("msvcp140.dll", "msvcp140_1.dll"):
    ctypes.WinDLL(str(Path(np.__file__).parents[1] / "PySide6" / _name))

import onnxruntime  # noqa: E402

LONGEST = 60 * 48000 * 2    # bytes


def speak(session: onnxruntime.InferenceSession, letters: list[int]) -> bytes:
    ids = np.array([letters], np.int64)
    sound = session.run(["waveform"], {"input_ids": ids, "attention_mask": np.ones_like(ids)})[0].reshape(-1)
    return (np.clip(np.nan_to_num(sound), -1, 1) * 32767).astype("<i2").tobytes()[:LONGEST]


def main(model: str) -> None:
    options = onnxruntime.SessionOptions()
    options.intra_op_num_threads = 4
    options.log_severity_level = 4
    session = onnxruntime.InferenceSession(model, options, providers=["CPUExecutionProvider"])
    answers = sys.stdout.buffer
    answers.write(struct.pack("<i", 0))     # ready
    answers.flush()
    for line in sys.stdin.buffer:
        try:
            sound = speak(session, json.loads(line))
        except Exception:       # onnxruntime has errors of its own, and the voice can be of any quality
            answers.write(struct.pack("<i", -1))
        else:
            answers.write(struct.pack("<i", len(sound)) + sound)
        answers.flush()

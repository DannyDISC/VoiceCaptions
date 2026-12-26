"""Voice Captions: live English captions for any voice, plus sound labels."""

import os

# The sound AI library (ONNX Runtime) could tell Microsoft that it is used. It must know this before it is loaded.
os.environ["ORT_DISABLE_TELEMETRY"] = "1"

__version__ = "1.1.0-dev"

"""Locks a text with a public key, so that only the owner of the private key can open it.

It uses only the encryption of Windows (bcrypt.dll): a new AES-256-GCM key for each text, locked with RSA-OAEP
(3072 bits, SHA-256). The program has only the public key. It can lock, but not open.
"""

from __future__ import annotations

import ctypes
import functools
import os
import zlib
from ctypes import wintypes

MARK = b"VCL1"
BITS = 3072
_KEY = BITS // 8                # the locked AES key
_HEAD = len(MARK) + _KEY + 12 + 16
LIMIT = 40_000                  # bytes of a text. A stranger can lock a text that grows without end
_OAEP = 4                       # BCRYPT_PAD_OAEP
_PUBLIC, _PRIVATE = "RSAPUBLICBLOB", "RSAFULLPRIVATEBLOB"


class _Padding(ctypes.Structure):
    _fields_ = [("hash", ctypes.c_wchar_p), ("label", ctypes.c_void_p), ("size", wintypes.ULONG)]


class _Sealed(ctypes.Structure):  # BCRYPT_AUTHENTICATED_CIPHER_MODE_INFO
    _fields_ = [("size", wintypes.ULONG), ("version", wintypes.ULONG), ("nonce", ctypes.c_void_p),
                ("nonce_size", wintypes.ULONG), ("about", ctypes.c_void_p), ("about_size", wintypes.ULONG),
                ("tag", ctypes.c_void_p), ("tag_size", wintypes.ULONG), ("mac", ctypes.c_void_p),
                ("mac_size", wintypes.ULONG), ("about_all", wintypes.ULONG), ("data_all", ctypes.c_ulonglong),
                ("flags", wintypes.ULONG)]


@functools.cache
def _windows() -> ctypes.WinDLL:
    library, handle, number = ctypes.WinDLL("bcrypt"), ctypes.c_void_p, wintypes.ULONG
    many = ctypes.POINTER(number)
    for name, kinds in {
        "BCryptOpenAlgorithmProvider": (ctypes.POINTER(handle), ctypes.c_wchar_p, ctypes.c_wchar_p, number),
        "BCryptSetProperty": (handle, ctypes.c_wchar_p, handle, number, number),
        "BCryptGenerateKeyPair": (handle, ctypes.POINTER(handle), number, number),
        "BCryptFinalizeKeyPair": (handle, number),
        "BCryptExportKey": (handle, handle, ctypes.c_wchar_p, handle, number, many, number),
        "BCryptImportKeyPair": (handle, handle, ctypes.c_wchar_p, ctypes.POINTER(handle), ctypes.c_char_p, number, number),
        "BCryptGenerateSymmetricKey": (handle, ctypes.POINTER(handle), handle, number, ctypes.c_char_p, number, number),
        "BCryptEncrypt": (handle, ctypes.c_char_p, number, handle, handle, number, handle, number, many, number),
        "BCryptDecrypt": (handle, ctypes.c_char_p, number, handle, handle, number, handle, number, many, number),
        "BCryptDestroyKey": (handle,),
    }.items():
        function = getattr(library, name)
        function.argtypes, function.restype = kinds, number
    return library


def _do(name: str, *arguments) -> None:
    if code := getattr(_windows(), name)(*arguments):
        raise ValueError(f"{name}: {code:#010x}")


@functools.cache
def _provider(name: str) -> ctypes.c_void_p:
    provider = ctypes.c_void_p()
    _do("BCryptOpenAlgorithmProvider", ctypes.byref(provider), name, None, 0)
    if name == "AES":
        mode = ctypes.create_unicode_buffer("ChainingModeGCM")
        _do("BCryptSetProperty", provider, "ChainingMode", mode, ctypes.sizeof(mode), 0)
    return provider


def make_keys() -> tuple[bytes, bytes]:
    """A new public key and its private key."""
    key, blobs = ctypes.c_void_p(), []
    _do("BCryptGenerateKeyPair", _provider("RSA"), ctypes.byref(key), BITS, 0)
    try:
        _do("BCryptFinalizeKeyPair", key, 0)
        for kind in (_PUBLIC, _PRIVATE):
            size = wintypes.ULONG()
            _do("BCryptExportKey", key, None, kind, None, 0, ctypes.byref(size), 0)
            blob = ctypes.create_string_buffer(size.value)
            _do("BCryptExportKey", key, None, kind, blob, size, ctypes.byref(size), 0)
            blobs.append(blob.raw)
    finally:
        _windows().BCryptDestroyKey(key)
    return blobs[0], blobs[1]


def _rsa(work: str, kind: str, blob: bytes, data: bytes) -> bytes:
    key, size, out = ctypes.c_void_p(), wintypes.ULONG(), ctypes.create_string_buffer(_KEY)
    _do("BCryptImportKeyPair", _provider("RSA"), None, kind, ctypes.byref(key), blob, len(blob), 0)
    try:
        padding = _Padding("SHA256", None, 0)
        _do(work, key, data, len(data), ctypes.byref(padding), None, 0, out, _KEY, ctypes.byref(size), _OAEP)
    finally:
        _windows().BCryptDestroyKey(key)
    return out.raw[:size.value]


def _aes(work: str, secret: bytes, nonce: bytes, data: bytes, about: bytes, tag: bytes = bytes(16)) -> tuple[bytes, bytes]:
    key, size, out = ctypes.c_void_p(), wintypes.ULONG(), ctypes.create_string_buffer(max(1, len(data)))
    nonce_, about_, tag_ = (ctypes.create_string_buffer(part, max(1, len(part))) for part in (nonce, about, tag))
    sealed = _Sealed(ctypes.sizeof(_Sealed), 1, ctypes.addressof(nonce_), len(nonce), ctypes.addressof(about_),
                     len(about), ctypes.addressof(tag_), len(tag))
    _do("BCryptGenerateSymmetricKey", _provider("AES"), ctypes.byref(key), None, 0, secret, len(secret), 0)
    try:
        _do(work, key, data, len(data), ctypes.byref(sealed), None, 0, out, len(data), ctypes.byref(size), 0)
    finally:
        _windows().BCryptDestroyKey(key)
    return out.raw[:size.value], tag_.raw


def lock(public: bytes, text: bytes, name: str) -> bytes:
    """`name` is not secret, but it is checked: a locked text cannot take the place of another one."""
    secret, nonce = os.urandom(32), os.urandom(12)
    body, tag = _aes("BCryptEncrypt", secret, nonce, zlib.compress(text, 9), name.encode())
    return MARK + _rsa("BCryptEncrypt", _PUBLIC, public, secret) + nonce + tag + body


def unlock(private: bytes, box: bytes, name: str) -> bytes:
    """ValueError for everything that was not locked with the right key under this name."""
    if not box.startswith(MARK) or len(box) <= _HEAD:
        raise ValueError("not a locked text")
    key, nonce, tag, body = (box[4:4 + _KEY], box[4 + _KEY:16 + _KEY], box[16 + _KEY:_HEAD], box[_HEAD:])
    packed, _ = _aes("BCryptDecrypt", _rsa("BCryptDecrypt", _PRIVATE, private, key), nonce, body, name.encode(), tag)
    try:
        opener = zlib.decompressobj()
        text = opener.decompress(packed, LIMIT)
    except zlib.error as error:
        raise ValueError("not a packed text") from error
    if opener.unconsumed_tail or not opener.eof:
        raise ValueError("too much text")
    return text

"""The part of cryptography's cipher interface that pdfminer calls."""

from __future__ import annotations

import ctypes


class algorithms:
    class AES:
        def __init__(self, key: bytes) -> None:
            if len(key) not in (16, 24, 32):
                raise ValueError("an AES key has 16, 24 or 32 bytes")
            self.key = key


class modes:
    class CBC:
        def __init__(self, initialization_vector: bytes) -> None:
            if len(initialization_vector) != 16:
                raise ValueError("AES needs 16 bytes to start from")
            self.vector = initialization_vector


class _Run:
    def __init__(self, operation: int, key: bytes, vector: bytes) -> None:
        self._setup = (operation, key, vector)

    def update(self, data: bytes) -> bytes:
        """All of the data at once; no caller sends it in pieces."""
        operation, key, vector = self._setup
        data = data[: len(data) // 16 * 16]
        crypt = ctypes.CDLL("/usr/lib/libSystem.B.dylib").CCCrypt
        size = ctypes.c_size_t
        crypt.argtypes = [
            *(ctypes.c_uint32,) * 3, ctypes.c_char_p, size, ctypes.c_char_p,
            ctypes.c_char_p, size, ctypes.c_void_p, size, ctypes.POINTER(size),
        ]  # fmt: skip
        out, moved = ctypes.create_string_buffer(len(data) + 16), size()
        # 0: AES; 0: CBC without padding
        status = crypt(
            operation, 0, 0, key, len(key), vector, data, len(data),
            out, len(out), ctypes.byref(moved),
        )  # fmt: skip
        if status != 0:
            raise ValueError(f"the decryption failed ({status})")
        return out.raw[: moved.value]

    def finalize(self) -> bytes:
        return b""


class Cipher:
    def __init__(self, algorithm: algorithms.AES, mode: modes.CBC, backend: object = None) -> None:
        self._parts = (algorithm.key, mode.vector)

    def encryptor(self) -> _Run:
        return _Run(0, *self._parts)

    def decryptor(self) -> _Run:
        return _Run(1, *self._parts)

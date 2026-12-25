from __future__ import annotations


class Image:
    pass


def open(*_: object, **__: object) -> Image:
    raise OSError("pictures are not read")

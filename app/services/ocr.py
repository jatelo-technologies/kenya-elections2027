"""OCR behind an interface (section 5.3). OCR only pre-fills and prioritises review.
It is never the authority: the verified value always comes from human entries.
"""
from __future__ import annotations

from typing import Protocol


class OCREngine(Protocol):
    def read(self, image_bytes: bytes) -> tuple[dict | None, float]:
        """Return (values, confidence 0..1). values uses the entry schema, or None."""


class NullOCR:
    """Default engine: no pre-fill. Swap for a Tesseract/PaddleOCR adapter in production."""

    def read(self, image_bytes: bytes) -> tuple[dict | None, float]:
        return None, 0.0


_engine: OCREngine = NullOCR()


def set_engine(engine: OCREngine) -> None:
    global _engine
    _engine = engine


def get_engine() -> OCREngine:
    return _engine

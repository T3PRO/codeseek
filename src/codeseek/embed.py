"""Turns text into vectors, on this machine."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from typing import Protocol

import numpy as np
from numpy.typing import NDArray

Vectors = NDArray[np.float32]


class Embedder(Protocol):
    name: str

    def documents(self, texts: Sequence[str]) -> Vectors: ...

    def query(self, text: str) -> Vectors: ...


class Bge:
    """BGE-small with ONNX Runtime: about 70 MB, no GPU needed."""

    def __init__(self, model: str = "BAAI/bge-small-en-v1.5") -> None:
        from fastembed import TextEmbedding

        self.name = model
        self._model = TextEmbedding(model)

    def documents(self, texts: Sequence[str]) -> Vectors:
        # Texts of the same length together: short ones do not wait for long ones.
        order = sorted(range(len(texts)), key=lambda n: len(texts[n]))
        made = list(self._model.embed([texts[n] for n in order], batch_size=32))
        found = np.zeros((len(texts), len(made[0]) if made else 0), dtype=np.float32)
        for n, vector in zip(order, made, strict=True):
            found[n] = vector
        return found

    def query(self, text: str) -> Vectors:
        return np.asarray(next(iter(self._model.query_embed(text))), dtype=np.float32)


class WordHash:
    """For tests: texts with the same words are near each other. It knows no meaning."""

    name = "word-hash"

    def _one(self, text: str) -> Vectors:
        vector = np.zeros(256, dtype=np.float32)
        for word in re.findall(r"[a-z]+", text.lower()):
            vector[int(hashlib.md5(word.encode()).hexdigest(), 16) % 256] += 1
        length = float(np.linalg.norm(vector))
        return vector / length if length else vector

    def documents(self, texts: Sequence[str]) -> Vectors:
        return np.array([self._one(text) for text in texts], dtype=np.float32).reshape(-1, 256)

    def query(self, text: str) -> Vectors:
        return self._one(text)

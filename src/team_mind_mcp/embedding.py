"""Turns texts into vectors, so that texts with a like meaning are close together.

Whatever is stored and whatever is searched for goes through :func:`embed_texts`,
since only vectors of one model can be compared. The model runs on this computer:
no text leaves it.
"""

import asyncio
import hashlib
import os
import sys
import threading
import time
from collections.abc import Sequence
from pathlib import Path

import numpy as np
from huggingface_hub import hf_hub_download, try_to_load_from_cache
from numpy.typing import NDArray
from onnxruntime import InferenceSession
from tokenizers import Padding, Tokenizer, Truncation

MODEL = "sentence-transformers/all-mpnet-base-v2"

# Names the kind of vectors in a database. Raise it whenever the vectors change, so
# that a database with older ones asks to be rebuilt. 0 was a placeholder.
VECTORS_VERSION = 1

# A folder with a copy of the model, for a computer that can't download it.
MODEL_FOLDER_VARIABLE = "TEAM_MIND_MODEL_DIR"

# The exact files, because a change to them would change the vectors.
_REVISION = "e8c3b32edf5434bc2275fc9bab85f82640a19130"
_NETWORK_FILE = "onnx/model.onnx"
_TOKENIZER_FILE = "tokenizer.json"

# The model was trained on texts up to this length, and the rest is not read.
_MAX_TOKENS = 384
_BATCH_SIZE = 16

# Work in the background can only be cancelled between two shares of this size.
_TEXTS_IN_A_SHARE = 4 * _BATCH_SIZE

# How long a failed download counts, so that not every file tries it again.
_SECONDS_UNTIL_NEXT_DOWNLOAD = 60


class ModelNotAvailableError(RuntimeError):
    """The model couldn't be loaded. The message says what to do about it."""


def embed_texts(texts: Sequence[str]) -> list[list[float]]:
    """Return a vector for each text, in order.

    The first call loads the model, and downloads it if it isn't here yet. The work
    keeps its thread busy, so async code calls :func:`embed_in_background` instead.

    Raises:
        ModelNotAvailableError: The model couldn't be loaded.
    """
    if not texts:
        return []
    model = model_loader.get()
    # Texts of about the same length share a batch, so that few are padded much.
    order = sorted(range(len(texts)), key=lambda index: len(texts[index]))
    vectors: dict[int, list[float]] = {}
    for start in range(0, len(order), _BATCH_SIZE):
        batch = order[start : start + _BATCH_SIZE]
        found = model.embed([texts[index] for index in batch])
        vectors.update(zip(batch, found.tolist(), strict=True))
    return [vectors[index] for index in range(len(texts))]


async def embed_in_background(texts: Sequence[str]) -> list[list[float]]:
    """Do what :func:`embed_texts` does, and let other work go on meanwhile."""
    vectors: list[list[float]] = []
    for start in range(0, len(texts), _TEXTS_IN_A_SHARE):
        share = texts[start : start + _TEXTS_IN_A_SHARE]
        vectors += await asyncio.to_thread(embed_texts, share)
    return vectors


def embed_text(text: str) -> list[float]:
    """Return the vector for one text; see :func:`embed_texts`."""
    return embed_texts([text])[0]


def content_hash(text: str) -> str:
    """SHA-256 hash of content for idempotent ingestion."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class _Model:
    """The network, and the tokenizer that prepares texts for it."""

    def __init__(self, network: Path, tokenizer: Path) -> None:
        settings = Tokenizer.from_file(tokenizer)
        settings.truncation = Truncation(_MAX_TOKENS)
        pad_id = settings.compile().token_to_id("<pad>")
        if pad_id is None:
            raise ValueError("The tokenizer has no token to fill short texts up with")
        settings.padding = Padding(pad_id=pad_id, pad_token="<pad>")
        self._tokenizer = settings.compile()
        self._network = InferenceSession(
            str(network), providers=["CPUExecutionProvider"]
        )

    def embed(self, texts: list[str]) -> NDArray[np.float64]:
        """Return one row for each text: the mean of its tokens, at length 1."""
        encodings = self._tokenizer.encode_batch(texts)
        ids = np.array([encoding.ids for encoding in encodings], np.int64)
        mask = np.array([encoding.attention_mask for encoding in encodings], np.int64)
        tokens = self._network.run(None, {"input_ids": ids, "attention_mask": mask})[0]
        sums = (tokens * mask[:, :, np.newaxis]).sum(axis=1)
        lengths = np.sqrt(np.square(sums).sum(axis=1, keepdims=True))
        return sums / np.maximum(lengths, 1e-9)


class ModelLoader:
    """Loads the model when it is first needed, and keeps it.

    However many threads ask for it at the same time, it is loaded once. After a
    failed download, everyone gets the same error for a while, and only then is the
    next one tried.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._model: _Model | None = None
        # The folder that the model came from, or None for a download.
        self._folder: str | None = None
        # When the last download failed, and the message about it.
        self._failed_download: tuple[float, str] | None = None

    def get(self) -> _Model:
        """Return the model.

        Raises:
            ModelNotAvailableError: The model couldn't be loaded.
        """
        folder = os.environ.get(MODEL_FOLDER_VARIABLE) or None
        with self._lock:
            if self._model is None or folder != self._folder:
                self._model = _load_from(folder) if folder else self._download()
                self._folder = folder
            return self._model

    def _download(self) -> _Model:
        if self._failed_download is not None:
            failed_at, message = self._failed_download
            if time.monotonic() - failed_at < _SECONDS_UNTIL_NEXT_DOWNLOAD:
                raise ModelNotAvailableError(message)
        try:
            return _load_from(None)
        except ModelNotAvailableError as error:
            self._failed_download = time.monotonic(), str(error)
            raise


def _load_from(folder: str | None) -> _Model:
    try:
        return _Model(_find(_NETWORK_FILE, folder), _find(_TOKENIZER_FILE, folder))
    except Exception as error:
        raise ModelNotAvailableError(
            f"The search model {MODEL} could not be loaded: {error}. It is downloaded "
            f"from huggingface.co once. After a failed download, the next one is tried "
            f"after a minute at the earliest. Where that isn't possible, copy the "
            f"model to a folder and name the folder in {MODEL_FOLDER_VARIABLE}."
        ) from error


def _find(file: str, folder: str | None) -> Path:
    """Return where a file of the model is, after downloading it if need be."""
    if folder:
        return Path(folder).expanduser() / file
    if not isinstance(try_to_load_from_cache(MODEL, file, revision=_REVISION), str):
        print(f"Downloading {file} of {MODEL} (once)...", file=sys.stderr)
    return Path(hf_hub_download(MODEL, file, revision=_REVISION))


model_loader = ModelLoader()

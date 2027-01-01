"""The model that turns texts into vectors, tried with a small stand-in."""

import asyncio
import math
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from team_mind_mcp import embedding
from team_mind_mcp.embedding import (
    ModelNotAvailableError,
    embed_in_background,
    embed_text,
    embed_texts,
)


def test_vectors_come_back_in_the_order_of_the_texts() -> None:
    # Given more texts than fit in one batch, of different lengths
    texts = [f"{number} " * (1 + number * 7 % 40) for number in range(40)]

    # When they are embedded together
    vectors = embed_texts(texts)

    # Then each vector is the one that its text gets alone
    alone = [embed_text(text) for text in texts]
    for vector, expected in zip(vectors, alone, strict=True):
        assert vector == pytest.approx(expected, abs=1e-5)


def test_a_vector_has_length_one() -> None:
    # When a text is embedded
    vector = embed_text("Rotate the signing keys.")

    # Then distances only depend on the direction
    assert len(vector) == 768
    assert math.hypot(*vector) == pytest.approx(1)


def test_no_texts_need_no_model(monkeypatch: pytest.MonkeyPatch) -> None:
    # Given a computer without the model
    monkeypatch.setenv(embedding.MODEL_FOLDER_VARIABLE, "/nowhere")

    # When nothing has to be embedded, then nothing is loaded
    assert embed_texts([]) == []


def test_a_missing_model_says_how_to_get_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Given a folder that should hold the model, and doesn't
    monkeypatch.setenv(embedding.MODEL_FOLDER_VARIABLE, str(tmp_path))

    # When a text is embedded, then the error names the model, and the setting for a
    # copy of it
    with pytest.raises(ModelNotAvailableError) as failed:
        embed_text("anything")
    assert embedding.MODEL in str(failed.value)
    assert embedding.MODEL_FOLDER_VARIABLE in str(failed.value)


def test_a_failed_download_is_not_tried_again_at_once(
    monkeypatch: pytest.MonkeyPatch, small_model: Path
) -> None:
    # Given a computer without the model, and without a connection
    downloads: list[str] = []
    connected = False

    def download(_repository: str, file: str, **_options: object) -> str:
        downloads.append(file)
        if not connected:
            raise ConnectionError("no network")
        return str(small_model / file)

    now = 1000.0
    monkeypatch.setattr(embedding, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(embedding, "hf_hub_download", download)
    monkeypatch.setattr(embedding, "model_loader", embedding.ModelLoader())
    monkeypatch.delenv(embedding.MODEL_FOLDER_VARIABLE)

    # When several texts are embedded one after the other
    for text in ["one", "two", "three"]:
        with pytest.raises(ModelNotAvailableError, match="no network"):
            embed_text(text)

    # Then one download was tried for all of them
    assert len(downloads) == 1

    # And that still counts just before a minute has passed
    connected = True
    now += 59
    with pytest.raises(ModelNotAvailableError, match="no network"):
        embed_text("four")

    # And after the minute, the next download is tried, and works
    now += 1
    assert len(embed_text("four")) == 768


def test_only_the_start_of_a_long_text_counts() -> None:
    # Given texts that are longer than the model reads, and differ at the end only
    start = "a" * 400

    # When they are embedded
    first, second, other = embed_texts([start + "b", start + "c", "b" + start])

    # Then they get the same vector, and one that differs at the start doesn't
    assert first == pytest.approx(second, abs=1e-6)
    assert first != pytest.approx(other, abs=1e-2)


def test_the_model_is_loaded_once_for_all_threads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given a model that takes a while to load
    loaded: list[str] = []
    load = embedding.InferenceSession

    def load_slowly(network: str, **options: Any) -> object:
        loaded.append(network)
        time.sleep(0.1)
        return load(network, **options)

    monkeypatch.setattr(embedding, "InferenceSession", load_slowly)
    monkeypatch.setattr(embedding, "model_loader", embedding.ModelLoader())

    # When several threads need it at the same time
    with ThreadPoolExecutor() as threads:
        list(threads.map(embed_text, ["one", "two", "three"]))

    # Then it is loaded once
    assert len(loaded) == 1


@pytest.mark.asyncio
async def test_work_in_the_background_gives_the_same_vectors() -> None:
    # Given more texts than one share of the work holds
    texts = [f"Text {number}." for number in range(150)]

    # When they are embedded in the background
    vectors = await embed_in_background(texts)

    # Then each text has the vector that it gets directly
    for vector, expected in zip(vectors, embed_texts(texts), strict=True):
        assert vector == pytest.approx(expected, abs=1e-5)


@pytest.mark.asyncio
async def test_work_in_the_background_can_be_cancelled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given a long text that is being embedded
    shares: list[list[str]] = []
    loop, is_embedding = asyncio.get_running_loop(), asyncio.Event()

    def embed_slowly(texts: list[str]) -> list[list[float]]:
        shares.append(texts)
        loop.call_soon_threadsafe(is_embedding.set)
        time.sleep(0.05)
        return [[0.0] for _ in texts]

    monkeypatch.setattr(embedding, "embed_texts", embed_slowly)
    work = asyncio.create_task(embed_in_background(["text"] * 1000))
    await is_embedding.wait()

    # When it is cancelled
    started = len(shares)
    work.cancel()
    with pytest.raises(asyncio.CancelledError):
        await work

    # Then the rest is not embedded any more
    await asyncio.sleep(0.2)
    assert len(shares) == started
    assert sum(len(share) for share in shares) < 1000

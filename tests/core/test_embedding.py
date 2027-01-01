"""The model that turns texts into vectors, tried with a small stand-in."""

import asyncio
import math
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from team_mind_mcp import embedding
from team_mind_mcp.embedding import (
    ModelNotAvailableError,
    embed_in_background,
    embed_text,
    embed_texts,
)


def test_vectors_come_back_in_the_order_of_the_texts():
    # Given more texts than fit in one batch, of different lengths
    texts = [f"{number} " * (1 + number * 7 % 40) for number in range(40)]

    # When they are embedded together
    vectors = embed_texts(texts)

    # Then each vector is the one that its text gets alone
    alone = [embed_text(text) for text in texts]
    for vector, expected in zip(vectors, alone, strict=True):
        assert vector == pytest.approx(expected, abs=1e-5)


def test_a_vector_has_length_one():
    # Given / When a text is embedded
    vector = embed_text("Rotate the signing keys.")

    # Then distances only depend on the direction
    assert len(vector) == 768
    assert math.hypot(*vector) == pytest.approx(1)


def test_no_texts_need_no_model(monkeypatch):
    # Given a computer without the model
    monkeypatch.setenv(embedding.MODEL_FOLDER_VARIABLE, "/nowhere")

    # When nothing has to be embedded
    # Then nothing is loaded
    assert embed_texts([]) == []


def test_a_missing_model_says_how_to_get_it(monkeypatch, tmp_path):
    # Given a folder that should hold the model, and doesn't
    monkeypatch.setenv(embedding.MODEL_FOLDER_VARIABLE, str(tmp_path))

    # When a text is embedded
    # Then the error names the model, and the setting for a copy of it
    with pytest.raises(ModelNotAvailableError) as failed:
        embed_text("anything")
    assert embedding.MODEL in str(failed.value)
    assert embedding.MODEL_FOLDER_VARIABLE in str(failed.value)


def test_a_failed_download_is_not_tried_again_at_once(monkeypatch, small_model):
    # Given a computer without the model, and without a connection
    downloads = []
    connected = False

    def download(repository, file, **options):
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


def test_only_the_start_of_a_long_text_counts():
    # Given texts that are longer than the model reads, and differ at the end only
    start = "a" * 400

    # When they are embedded
    first, second, other = embed_texts([start + "b", start + "c", "b" + start])

    # Then they get the same vector, and one that differs at the start doesn't
    assert first == pytest.approx(second, abs=1e-6)
    assert first != pytest.approx(other, abs=1e-2)


def test_the_model_is_loaded_once_for_all_threads(monkeypatch):
    # Given a model that takes a while to load
    loaded = []
    load = embedding._Model

    def load_slowly(*files):
        loaded.append(files)
        time.sleep(0.1)
        return load(*files)

    monkeypatch.setattr(embedding, "_Model", load_slowly)
    monkeypatch.setattr(embedding, "model_loader", embedding.ModelLoader())

    # When several threads need it at the same time
    with ThreadPoolExecutor() as threads:
        list(threads.map(embed_text, ["one", "two", "three"]))

    # Then it is loaded once
    assert len(loaded) == 1


@pytest.mark.asyncio
async def test_work_in_the_background_gives_the_same_vectors():
    # Given more texts than one share of the work holds
    texts = [f"Text {number}." for number in range(150)]

    # When they are embedded in the background
    vectors = await embed_in_background(texts)

    # Then each text has the vector that it gets directly
    for vector, expected in zip(vectors, embed_texts(texts), strict=True):
        assert vector == pytest.approx(expected, abs=1e-5)


@pytest.mark.asyncio
async def test_work_in_the_background_can_be_cancelled(monkeypatch):
    # Given a long text that is being embedded
    shares = []

    def embed_slowly(texts):
        shares.append(texts)
        time.sleep(0.05)
        return [[0.0] for _ in texts]

    monkeypatch.setattr(embedding, "embed_texts", embed_slowly)
    work = asyncio.create_task(embed_in_background(["text"] * 1000))
    while not shares:
        await asyncio.sleep(0.01)

    # When it is cancelled
    started = len(shares)
    work.cancel()
    with pytest.raises(asyncio.CancelledError):
        await work

    # Then the rest is not embedded any more
    await asyncio.sleep(0.2)
    assert len(shares) == started
    assert sum(len(share) for share in shares) < 1000

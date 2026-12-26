"""The model that turns texts into vectors, tried with a small stand-in."""

import math

import pytest

from team_mind_mcp import embedding
from team_mind_mcp.embedding import ModelNotAvailableError, embed_text, embed_texts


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

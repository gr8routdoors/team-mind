"""Makes a tiny stand-in for the search model, with the same files and inputs.

It gives equal texts equal vectors and different texts different ones, and knows
nothing about meaning. So most tests need no download and run fast, and still use
the real code around the model.
"""

from pathlib import Path

import numpy as np
from onnx import TensorProto, helper, numpy_helper
from tokenizers import Tokenizer, models

LONGEST_TEXT = 384


def make_small_model(folder: Path) -> None:
    """Write the model's files into a folder."""
    # Every text is read byte by byte, so the bytes are all the letters there are.
    letters = ["<pad>", *(f"<0x{byte:02X}>" for byte in range(256))]
    vocabulary = {letter: number for number, letter in enumerate(letters)}
    tokenizer = Tokenizer(models.BPE(vocabulary, merges=[], byte_fallback=True))
    tokenizer.save(folder / "tokenizer.json")

    # Each letter has a vector and so has each place in a text. Their product keeps
    # texts apart that hold the same letters in another order.
    random = np.random.default_rng(seed=1)
    tables = {
        "letters": random.normal(size=(len(letters), 768)),
        "places": random.normal(size=(1, LONGEST_TEXT, 768)),
    }
    shape = ["texts", "tokens"]
    graph = helper.make_graph(
        [
            helper.make_node("Gather", ["letters", "input_ids"], ["by_letter"]),
            helper.make_node("Shape", ["input_ids"], ["length"], start=1),
            helper.make_node(
                "Slice", ["places", "zero", "length", "one"], ["by_place"]
            ),
            helper.make_node("Mul", ["by_letter", "by_place"], ["last_hidden_state"]),
        ],
        "small_model",
        inputs=[
            helper.make_tensor_value_info(name, TensorProto.INT64, shape)
            for name in ("input_ids", "attention_mask")
        ],
        outputs=[
            helper.make_tensor_value_info(
                "last_hidden_state", TensorProto.FLOAT, [*shape, 768]
            )
        ],
        initializer=[
            *(numpy_helper.from_array(t.astype("f4"), n) for n, t in tables.items()),
            numpy_helper.from_array(np.array([0]), "zero"),
            numpy_helper.from_array(np.array([1]), "one"),
        ],
    )
    (folder / "onnx").mkdir()
    model = helper.make_model(graph, opset_imports=[helper.make_opsetid("", 17)])
    model.ir_version = 8  # What that version of the operators belongs to.
    (folder / "onnx" / "model.onnx").write_bytes(model.SerializeToString())

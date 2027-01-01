"""The part of ONNX Runtime that Team Mind uses. The package has no type information."""

from collections.abc import Mapping, Sequence

import numpy as np
from numpy.typing import NDArray

class InferenceSession:
    def __init__(self, path_or_bytes: str, *, providers: Sequence[str]) -> None: ...
    def run(
        self, output_names: None, input_feed: Mapping[str, NDArray[np.int64]]
    ) -> Sequence[NDArray[np.float32]]: ...

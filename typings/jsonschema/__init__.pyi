"""The part of jsonschema that Team Mind uses.

It takes the place of the types that come with Pyright, which don't say what
``best_match`` and ``iter_errors`` return.
"""

from jsonschema.validators import Draft202012Validator as Draft202012Validator

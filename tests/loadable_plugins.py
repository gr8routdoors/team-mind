"""Plugins that tests load by their module path, as a user's own would be."""

from stand_ins import StandInObserver, StandInProcessor, StandInToolProvider

TOOL_PLUGIN = f"{__name__}.SampleToolPlugin"
OBSERVER = f"{__name__}.SampleObserverPlugin"
PROCESSOR = f"{__name__}.SampleIngestProcessor"


class SampleToolPlugin(StandInToolProvider):
    def __init__(self) -> None:
        super().__init__("sample_tool", tools=["sample_action"])


class SampleObserverPlugin(StandInObserver):
    def __init__(self) -> None:
        super().__init__("sample_observer")


class SampleIngestProcessor(StandInProcessor):
    def __init__(self) -> None:
        super().__init__("sample_ingest_processor")

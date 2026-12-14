from dataclasses import dataclass
from typing import List, Literal, Optional

from audiobook_generator.config.general_config import GeneralConfig

TTS_AZURE = "azure"
TTS_OPENAI = "openai"
TTS_EDGE = "edge"
TTS_PIPER = "piper"
TTS_GEMINI = "gemini"


@dataclass(frozen=True)
class CostEstimate:
    kind: Literal["free", "estimated", "unknown"]
    amount: Optional[float] = None
    note: str = ""

    def __post_init__(self):
        if self.kind == "free" and self.amount is None:
            object.__setattr__(self, "amount", 0.0)
        if not (
            (self.kind == "free" and self.amount == 0)
            or (self.kind == "estimated" and self.amount is not None)
            or (self.kind == "unknown" and self.amount is None)
        ):
            raise ValueError("Invalid cost kind or amount")


class BaseTTSProvider:  # Base interface for TTS providers
    # Base provider interface
    def __init__(self, config: GeneralConfig):
        self.config = config
        self.validate_config()

    def __str__(self) -> str:
        return f"{self.config}"

    def validate_config(self):
        raise NotImplementedError

    def text_to_speech(self, *args, **kwargs):
        raise NotImplementedError

    def estimate_cost(self, total_chars):
        raise NotImplementedError

    def is_free(self) -> bool:
        return False

    def get_cost_estimate(self, total_chars: int) -> CostEstimate:
        if self.is_free():
            return CostEstimate("free")
        return CostEstimate("estimated", self.estimate_cost(total_chars))

    def prepare_worker_config(self, config: GeneralConfig) -> None:
        """Copy resolved settings into the run's private worker configuration."""

    def close(self) -> None:
        """Release any resources owned by this instance."""

    def get_break_string(self):
        raise NotImplementedError

    def get_output_file_extension(self):
        raise NotImplementedError


# Common support methods for all TTS providers
def get_supported_tts_providers() -> List[str]:
    from .registry import get_supported_tts_providers as supported
    return supported()


def get_tts_provider(config) -> BaseTTSProvider:
    from .registry import get_provider_spec
    return get_provider_spec(config.tts).factory(config)

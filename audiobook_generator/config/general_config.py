import re
from dataclasses import InitVar, dataclass, field, fields
from pathlib import Path


def normalize_m4b_bitrate(value: str) -> str:
    match = re.fullmatch(r"([0-9]{2,3})[kK]?", str(value))
    if not match or not 32 <= int(match[1]) <= 320:
        raise ValueError("M4B bitrate must be between 32k and 320k")
    return f"{int(match[1])}k"


@dataclass
class GeneralConfig:
    args: InitVar[object | None] = None

    # General arguments
    input_file: str | None = None
    output_folder: str | None = None
    preview: bool | None = None
    json: bool = False
    output_text: bool | None = None
    output_m4b: bool = False
    m4b_bitrate: str = "64k"
    log: str | None = None
    log_file: str | Path | None = None
    no_prompt: bool | None = None
    skip_existing: bool | None = None
    worker_count: int | None = None
    use_pydub_merge: bool | None = None

    # Book parser specific arguments
    filename_template: str | None = None
    title_mode: str | None = None
    newline_mode: str | None = None
    chapter_start: int | None = None
    chapter_end: int | None = None
    remove_endnotes: bool | None = None
    remove_reference_numbers: bool | None = None
    remove_urls: bool = False
    footnote_mode: str = "keep"
    max_chapter_chars: int | None = None
    caption_mode: str = "keep"
    zh_convert: str = "none"
    search_and_replace_file: str | None = None

    # TTS provider: common arguments
    tts: str | None = None
    language: str | None = None
    voice_name: str | None = None
    output_format: str | None = None
    model_name: str | None = None

    # OpenAI specific arguments
    list_voices: bool = False
    openai_base_url: str | None = field(default=None, repr=False)
    openai_preset: str | None = None
    instructions: str | None = field(default=None, repr=False)
    speed: float | None = None

    # TTS provider: Azure & Edge TTS specific arguments
    break_duration: int | None = None
    voice_rate: str | None = None
    voice_volume: str | None = None
    voice_pitch: str | None = None

    # TTS provider: Edge specific arguments
    proxy: str | None = field(default=None, repr=False)

    # TTS provider: Piper specific arguments
    piper_path: str | None = None
    piper_docker_image: str | None = None
    piper_speaker: int | None = None
    piper_noise_scale: float | None = None
    piper_noise_w_scale: float | None = None
    piper_length_scale: float | None = None
    piper_sentence_silence: float | None = None
    auto_language: bool = False
    implicit_output: bool = False

    def __post_init__(self, args: object | None) -> None:
        for option in fields(self):
            value = getattr(args, option.name, getattr(self, option.name))
            if isinstance(value, str) and value:
                if option.type == int | None:
                    value = int(value)
                elif option.type == float | None:
                    value = float(value)
            setattr(self, option.name, value)
        if self.caption_mode not in ("keep", "remove"):
            raise ValueError(f"Invalid caption mode: {self.caption_mode}")

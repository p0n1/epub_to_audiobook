import re


def normalize_m4b_bitrate(value: str) -> str:
    match = re.fullmatch(r"([0-9]{2,3})[kK]?", str(value))
    if not match or not 32 <= int(match[1]) <= 320:
        raise ValueError("M4B bitrate must be between 32k and 320k")
    return f"{int(match[1])}k"


class GeneralConfig:
    def __init__(self, args):
        # General arguments
        self.input_file = getattr(args, 'input_file', None)
        self.output_folder = getattr(args, 'output_folder', None)
        self.preview = getattr(args, 'preview', None)
        self.output_text = getattr(args, 'output_text', None)
        self.output_m4b = getattr(args, 'output_m4b', False)
        self.m4b_bitrate = getattr(args, 'm4b_bitrate', '64k')
        self.log = getattr(args, 'log', None)
        self.log_file = None
        self.no_prompt = getattr(args, 'no_prompt', None)
        self.skip_existing = getattr(args, 'skip_existing', None)
        self.worker_count = getattr(args, 'worker_count', None)
        self.use_pydub_merge = getattr(args, 'use_pydub_merge', None)

        # Book parser specific arguments
        self.filename_template = getattr(args, "filename_template", None)
        self.title_mode = getattr(args, 'title_mode', None)
        self.newline_mode = getattr(args, 'newline_mode', None)
        self.chapter_start = getattr(args, 'chapter_start', None)
        self.chapter_end = getattr(args, 'chapter_end', None)
        self.remove_endnotes = getattr(args, 'remove_endnotes', None)
        self.remove_reference_numbers = getattr(args, 'remove_reference_numbers', None)
        self.remove_urls = getattr(args, 'remove_urls', False)
        self.footnote_mode = getattr(args, 'footnote_mode', 'keep') or 'keep'
        self.zh_convert = getattr(args, 'zh_convert', 'none') or 'none'
        self.search_and_replace_file = getattr(args, 'search_and_replace_file', None)

        # TTS provider: common arguments
        self.tts = getattr(args, 'tts', None)
        self.language = getattr(args, 'language', None)
        self.voice_name = getattr(args, 'voice_name', None)
        self.output_format = getattr(args, 'output_format', None)
        self.model_name = getattr(args, 'model_name', None)

        # OpenAI specific arguments
        self.list_voices = getattr(args, "list_voices", False)
        self.openai_base_url = getattr(args, "openai_base_url", None)
        self.openai_preset = getattr(args, "openai_preset", None)
        self.instructions = getattr(args, 'instructions', None)
        self.speed = getattr(args, 'speed', None)

        # TTS provider: Azure & Edge TTS specific arguments
        self.break_duration = getattr(args, 'break_duration', None)
        self.voice_rate = getattr(args, 'voice_rate', None)
        self.voice_volume = getattr(args, 'voice_volume', None)
        self.voice_pitch = getattr(args, 'voice_pitch', None)

        # TTS provider: Edge specific arguments
        self.proxy = getattr(args, 'proxy', None)

        # TTS provider: Piper specific arguments
        self.piper_path = getattr(args, 'piper_path', None)
        self.piper_docker_image = getattr(args, 'piper_docker_image', None)
        self.piper_speaker = getattr(args, 'piper_speaker', None)
        self.piper_noise_scale = getattr(args, 'piper_noise_scale', None)
        self.piper_noise_w_scale = getattr(args, 'piper_noise_w_scale', None)
        self.piper_length_scale = getattr(args, 'piper_length_scale', None)
        self.piper_sentence_silence = getattr(args, 'piper_sentence_silence', None)

    def __str__(self):
        return ",\n".join(f"{key}={value}" for key, value in self.__dict__.items())

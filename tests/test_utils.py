import io
import math
import struct
import wave
from types import SimpleNamespace

from audiobook_generator.config.general_config import GeneralConfig


def wav_tone(frames, frequency, rate=8000):
    segment = io.BytesIO()
    with wave.open(segment, "wb") as audio:
        audio.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        audio.writeframes(b"".join(
            struct.pack("<h", int(8000 * math.sin(2 * math.pi * frequency * frame / rate)))
            for frame in range(frames)
        ))
    return segment


def get_azure_config():
    args = SimpleNamespace(
        input_file='examples/The_Life_and_Adventures_of_Robinson_Crusoe.epub',
        output_folder='output',
        preview=False,
        output_text=False,
        output_m4b=False,
        title_mode='auto',
        log='INFO',
        newline_mode='double',
        chapter_start=1,
        chapter_end=-1,
        remove_endnotes=False,
        remove_reference_numbers=False,
        remove_urls=False,
        footnote_mode='keep',
        zh_convert='none',
        search_and_replace_file="",
        tts='azure',
        language='en-US',
        voice_name='en-US-GuyNeural',
        output_format='audio-24khz-48kbitrate-mono-mp3',
        model_name='',
        break_duration='1250'
    )
    return GeneralConfig(args)


def get_openai_config():
    args = SimpleNamespace(
        input_file='examples/The_Life_and_Adventures_of_Robinson_Crusoe.epub',
        output_folder='output',
        preview=False,
        output_text=False,
        output_m4b=False,
        log='INFO',
        newline_mode='double',
        chapter_start=1,
        chapter_end=-1,
        remove_endnotes=False,
        remove_reference_numbers=False,
        remove_urls=False,
        footnote_mode='keep',
        zh_convert='none',
        search_and_replace_file="",
        tts='openai',
        language='en-US',
        voice_name='echo',
        output_format='mp3',
        model_name='tts-1',
        speed=1.0
    )
    return GeneralConfig(args)

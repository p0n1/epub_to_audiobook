import io
import logging
import os
import re
import shutil
import tempfile
from bisect import bisect_right
from pathlib import Path
from typing import List

import mutagen
from mutagen.id3 import APIC, ID3, ID3NoHeaderError, TALB, TIT2, TPE1, TRCK
from mutagen.wave import WAVE
from sentencex import segment

from audiobook_generator.core import audio_io
from audiobook_generator.core.audio_tags import AudioTags
from audiobook_generator.utils.pauses import BREAK_MARKER

logger = logging.getLogger(__name__)


def split_text(text: str, max_chars: int, language: str | None) -> List[str]:
    """Slice the original text so sentence segmentation cannot alter prose."""
    if max_chars <= 0:
        raise ValueError("max_chars must be positive")
    if len(text) <= max_chars:
        return [text] if text.strip() else []
    if max_chars < len(BREAK_MARKER) and BREAK_MARKER in text:
        raise ValueError("max_chars is too small for a complete break marker")

    # Use sentencex only for preferred offsets. Some languages normalize spaces.
    ends = []
    offset = 0
    for sentence in segment(language or "en-US", text):
        sentence = sentence.strip()
        if not sentence:
            continue
        pos = text.find(sentence, offset)
        if pos < 0:
            break
        offset = pos + len(sentence)
        ends.append(offset)

    chunks = []
    start = 0
    while start < len(text):
        end = min(start + max_chars, len(text))
        if end < len(text):
            paragraph = text.rfind("\n\n", start, end)
            index = bisect_right(ends, end)
            if paragraph > start:
                end = paragraph + 2
            elif index and ends[index - 1] > start:
                end = ends[index - 1]
            else:
                for punctuation in ("。！？.!?", "；;，,：:、—–-", " \t\n"):
                    pos = max(text.rfind(ch, start, end) for ch in punctuation)
                    if pos >= start:
                        end = pos + 1
                        break
            marker = text.find(BREAK_MARKER, max(start, end - len(BREAK_MARKER) + 1),
                               end + len(BREAK_MARKER) - 1)
            if start <= marker < end:
                end = marker if marker > start else start + len(BREAK_MARKER)
        chunk = text[start:end].strip()
        if chunk:
            chunks.append(chunk)
        start = end
    return chunks


def split_long_sentence(sentence: str, max_chars: int) -> List[str]:
    """Compatibility wrapper for callers splitting a single long sentence."""
    return split_text(sentence, max_chars, None)


def _add_id3_text_tags(tags: ID3, audio_tags: AudioTags) -> None:
    tags.add(TIT2(encoding=3, text=audio_tags.title))
    tags.add(TPE1(encoding=3, text=audio_tags.author))
    tags.add(TALB(encoding=3, text=audio_tags.book_title))
    tags.add(TRCK(encoding=3, text=str(audio_tags.idx)))


def set_audio_tags(output_file, audio_tags: AudioTags) -> None:
    # Raw ADTS AAC accepts leading ID3 tags but has no Mutagen easy-tag writer.
    if os.path.splitext(output_file)[1].lower() not in (".mp3", ".aac"):
        _set_non_mp3_tags(output_file, audio_tags)
        return

    try:
        try:
            tags = ID3(output_file)
            logger.debug(f"tags: {tags}")
        except ID3NoHeaderError:
            logger.debug(f"handling ID3NoHeaderError: {output_file}")
            tags = ID3()
        _add_id3_text_tags(tags, audio_tags)
        if audio_tags.cover:
            tags.add(APIC(
                encoding=3,
                mime=audio_tags.cover.mime,
                type=3,  # front cover
                desc='Cover',
                data=audio_tags.cover.data,
            ))
        tags.save(output_file)
    except Exception as e:
        logger.error(f"Error while setting audio tags: {e}, {output_file}")
        raise


def _set_non_mp3_tags(output_file, audio_tags: AudioTags) -> None:
    try:
        audio = mutagen.File(output_file, easy=True)
        if audio is None:
            logger.warning("Audio tagging is unsupported for %s", output_file)
            return
        if isinstance(audio, WAVE):
            if audio.tags is None:
                audio.add_tags()
            _add_id3_text_tags(audio.tags, audio_tags)
        else:
            audio["title"] = [audio_tags.title]
            audio["artist"] = [audio_tags.author]
            audio["album"] = [audio_tags.book_title]
            audio["tracknumber"] = [str(audio_tags.idx)]
        audio.save()
    except (mutagen.MutagenError, OSError, ValueError, KeyError) as error:
        logger.warning("Could not set audio tags for %s: %s", output_file, error)


def is_special_char(char: str) -> bool:
    # Check if the character is a English letter, number or punctuation or a punctuation in Chinese, never split these characters.
    ord_char = ord(char)
    result = (
        (ord_char >= 33 and ord_char <= 126)
        or (char in "。，、？！：；“”‘’（）《》【】…—～·「」『』〈〉〖〗〔〕")
        or (char in "∶")
    )  # special unicode punctuation
    logger.debug(f"is_special_char> char={char}, ord={ord_char}, result={result}")
    return result


def save_segment_tmp(segment: io.BytesIO, output_format: str, prefix: str = None) -> str:
    """
    Save audio segment to a temporary file
    
    Args:
        segment: Audio segment (io.BytesIO)
        output_format: Audio file format
        prefix: Optional prefix for the temporary filename
        
    Returns:
        Path to the temporary file
    """
    if output_format not in audio_io.FORMATS and output_format not in audio_io.RAW_FORMATS:
        raise ValueError(f"Unsupported audio format: {output_format}")
    kwargs = {"delete": False, "suffix": f".{output_format}"}
    if prefix:
        safe_prefix = re.sub(r"[^a-zA-Z0-9_-]", "_", prefix[:40])
        kwargs["prefix"] = f"{safe_prefix}_"

    tmp_file = tempfile.NamedTemporaryFile(**kwargs)
    try:
        with tmp_file:
            segment.seek(0)
            shutil.copyfileobj(segment, tmp_file)
    except BaseException:
        Path(tmp_file.name).unlink(missing_ok=True)
        raise
    logger.debug("Audio segment written to temporary file: %s", tmp_file.name)
    return tmp_file.name


def merge_audio_segments(audio_segments: List[io.BytesIO], output_file: str, output_format: str,
                         chunk_ids: List[str], use_pydub_merge: bool) -> None:
    """Keep the legacy merge flag as an alias for forced FFmpeg decoding."""
    audio_io.merge_audio_segments(audio_segments, output_file, output_format, chunk_ids,
                                  force_decode_merge=use_pydub_merge)

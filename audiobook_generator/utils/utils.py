import io
import logging
import os
import re
import shutil
import tempfile
from pathlib import Path
from typing import List

import mutagen
from mutagen.id3 import APIC, ID3, ID3NoHeaderError, TALB, TIT2, TPE1, TRCK
from mutagen.wave import WAVE
from sentencex import segment

from audiobook_generator.core import audio_io
from audiobook_generator.core.audio_tags import AudioTags

logger = logging.getLogger(__name__)


def split_text(text: str, max_chars: int, language: str | None) -> List[str]:
    """
    Split text into chunks, where each chunk is as close to max_chars as possible.
    
    Args:
        text: The text to split
        max_chars: The maximum number of characters per chunk
        language: The language of the text
    
    Returns:
        A list of text chunks
    """
    # Edge cases
    if not text:
        return []
    if max_chars <= 0:
        raise ValueError("max_chars must be positive")
    
    # Use sentencex to get all sentences
    effective_language = language or "en-US"
    sentences = list(segment(effective_language, text))
    
    chunks = []
    current_chunk = ""
    
    for sentence in sentences:
        # Add a space between sentences if current_chunk is not empty and neither side has whitespace
        space = (
            " "
            if current_chunk
            and not current_chunk[-1].isspace()
            and not (sentence and sentence[0].isspace())
            else ""
        )
        # Check if adding the sentence would exceed max_chars
        if len(current_chunk) + len(space) + len(sentence) <= max_chars:
            current_chunk += space + sentence
        # If the sentence itself is longer than max_chars, split it
        elif len(sentence) > max_chars:
            # Add the current chunk if it's not empty
            if current_chunk:
                chunks.append(current_chunk)
                current_chunk = ""
            
            # Split the long sentence
            sentence_chunks = split_long_sentence(sentence, max_chars)
            
            # Add all chunks except the last one
            chunks.extend(sentence_chunks[:-1])
            
            # Start a new chunk with the last sentence chunk
            current_chunk = sentence_chunks[-1]
        # Otherwise, start a new chunk with this sentence
        else:
            if current_chunk:
                chunks.append(current_chunk)
            current_chunk = sentence
    
    # Add the last chunk if it's not empty
    if current_chunk:
        chunks.append(current_chunk)
    
    # For DEBUG only
    # # Assert that no chunk exceeds max_chars
    # for i, chunk in enumerate(chunks):
    #     assert len(chunk) <= max_chars, f"Chunk {i} length {len(chunk)} exceeds max_chars {max_chars}"
    
    # # Assert that no content is lost (loose check)
    # original_sans_whitespace = ''.join(c for c in text if not c.isspace())
    # chunks_sans_whitespace = ''.join(c for c in ''.join(chunks) if not c.isspace())
    
    # # The lengths should be the same
    # assert len(chunks_sans_whitespace) == len(original_sans_whitespace), "Content might be lost during splitting"
    
    return chunks

def split_long_sentence(sentence: str, max_chars: int) -> List[str]:
    """
    Split a long sentence into smaller parts based on punctuation and spaces.
    
    Args:
        sentence: The sentence to split
        max_chars: The maximum number of characters per part
    
    Returns:
        A list of sentence parts
    """
    # If max_chars is extremely small, split by character
    if max_chars < 5:
        return [sentence[i:i+max_chars] for i in range(0, len(sentence), max_chars)]
    
    # Define punctuation marks in order of priority
    punctuations = [
        '。', '！', '？',  # Chinese end-of-sentence
        '. ', '! ', '? ',  # English end-of-sentence with space
        '；', ';',  # Semicolons
        '，', ',',  # Commas
        '：', ':',  # Colons
        '）', ')', ']', '】', '}', '」', '』',  # Closing parentheses and brackets
        '、',  # Chinese enumeration comma
        '—', '-', '–',  # Dashes
        ' ',  # Spaces as last resort
    ]
    
    parts = []
    remaining = sentence
    
    while remaining:
        if len(remaining) <= max_chars:
            parts.append(remaining)
            break
        
        # Try to find the best split point based on punctuation marks
        best_split_idx = -1
        
        for punctuation in punctuations:
            # Find the rightmost occurrence of the punctuation within max_chars
            split_idx = remaining[:max_chars].rfind(punctuation)
            
            if split_idx != -1:
                # For punctuation marks that are not spaces, include them in the current chunk
                if punctuation != ' ':
                    split_idx += len(punctuation)
                else:
                    # For spaces, exclude them from both chunks
                    split_idx += 1
                
                best_split_idx = split_idx
                break
        
        # If no punctuation is found, split at max_chars
        if best_split_idx == -1:
            best_split_idx = max_chars
        
        parts.append(remaining[:best_split_idx])
        remaining = remaining[best_split_idx:]
    
    return parts


def _add_id3_text_tags(tags: ID3, audio_tags: AudioTags) -> None:
    tags.add(TIT2(encoding=3, text=audio_tags.title))
    tags.add(TPE1(encoding=3, text=audio_tags.author))
    tags.add(TALB(encoding=3, text=audio_tags.book_title))
    tags.add(TRCK(encoding=3, text=str(audio_tags.idx)))


def set_audio_tags(output_file, audio_tags: AudioTags) -> None:
    if os.path.splitext(output_file)[1].lower() != ".mp3":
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

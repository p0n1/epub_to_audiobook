import io
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import List

import mutagen
from mutagen.id3 import APIC, ID3, ID3NoHeaderError, TALB, TIT2, TPE1, TRCK
from mutagen.wave import WAVE
from pydub import AudioSegment
from sentencex import segment

from audiobook_generator.core.audio_packager import build_concat_list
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


def pydub_merge_audio_segments(tmp_files: List[str], output_file: str, output_format: str) -> None:
    """
    Merge multiple audio segments into one and set audio tags
    
    Args:
        tmp_files: List of temporary file paths
        output_file: Path to the final output file
        output_format: Audio file format
    """
    if not tmp_files:
        logger.warning("No temporary files to merge")
        return
        
    try:
        combined = AudioSegment.empty()
        for tmp_file in tmp_files:
            logger.debug(f"Loading chunk from temporary file: {tmp_file}")
            input_format = "wav" if os.path.splitext(tmp_file)[1].lower() == ".wav" else None
            with open(tmp_file, "rb") as source:
                segment = AudioSegment.from_file(source, format=input_format)
            combined += segment

        logger.debug(f"Exporting to final output file: {output_file}")
        with tempfile.TemporaryDirectory(dir=Path(output_file).absolute().parent) as directory:
            decoded = Path(directory) / "decoded.wav"
            with decoded.open("wb") as destination:
                combined.export(destination, format="wav")
            merged = decoded
            if output_format != "wav":
                merged = Path(directory) / f"merged.{output_format}"
                # Azure's Ogg chunks contain Opus. Some FFmpeg builds lack libvorbis.
                codec = ["-c:a", "libopus"] if output_format == "ogg" else []
                subprocess.run(
                    ["ffmpeg", "-nostdin", "-v", "error", "-i", str(decoded), *codec, str(merged)],
                    capture_output=True, text=True, check=True,
                )
            os.replace(merged, output_file)
        logger.debug(f"Final output file exported: {output_file}")
    finally:
        for tmp_file in tmp_files:
            Path(tmp_file).unlink(missing_ok=True)


def direct_merge_audio_segments(audio_segments: List[io.BytesIO], output_file: str) -> None:
    """
    Directly write multiple audio segments into one file without using pydub
    
    Args:
        audio_segments: List of audio segments in memory
        output_file: Path to the final output file
    """
    if not audio_segments:
        logger.warning("No audio segments to write")
        return
        
    logger.debug(f"Writing audio segments directly to file: {output_file}")
    with open(output_file, "wb") as outfile:
        for segment in audio_segments:
            segment.seek(0)
            outfile.write(segment.read())
    logger.debug(f"Direct writing completed: {output_file}")


def _probe_merge_stream(path: str) -> dict:
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "a:0",
         "-read_intervals", "%+#1", "-show_entries",
         "stream=codec_name,sample_rate,channels,channel_layout,extradata_hash:packet_side_data=side_data_type",
         "-show_data_hash", "sha256", "-of", "json", "-i", path],
        capture_output=True, text=True, check=True, timeout=60,
    )
    info = json.loads(result.stdout)
    streams = info["streams"]
    if not streams:
        raise ValueError(f"No audio stream in {path}")
    stream = streams[0]
    stream["skip_samples"] = any(
        side.get("side_data_type") == "Skip Samples"
        for packet in info.get("packets", []) for side in packet.get("side_data_list", [])
    )
    return stream


def ffmpeg_merge_audio_segments(audio_segments: List[io.BytesIO], output_file: str, output_format: str) -> None:
    """Join compatible chunks by stream copy and decode incompatible chunks separately."""
    with tempfile.TemporaryDirectory(dir=Path(output_file).absolute().parent) as directory:
        staging = Path(directory).absolute()
        files = []
        for index, segment in enumerate(audio_segments):
            path = staging / f"chunk_{index:04d}.{output_format}"
            with path.open("wb") as chunk:
                segment.seek(0)
                shutil.copyfileobj(segment, chunk)
            files.append(str(path))

        merged = staging / f"merged.{output_format}"
        command = ["ffmpeg", "-nostdin", "-y", "-xerror", "-v", "error"]
        try:
            if output_format == "pcm":
                # Azure's headerless mono 16-bit PCM can be read as one raw stream.
                raw_chunks = "|".join(Path(path).name for path in files)
                command += ["-f", "s16le", "-i", f"concat:{raw_chunks}", "-c:a", "copy", "-f", "s16le"]
            else:
                # The concat demuxer can accept incompatible streams without reporting an error.
                first = _probe_merge_stream(files[0])
                if first.get("codec_name") == "flac":
                    # FLAC frames carry their own sample positions, which restart in every chunk.
                    raise ValueError("FLAC chunks require lossless re-encoding")
                if first["skip_samples"] or first["codec_name"] in {"opus", "vorbis"}:
                    raise ValueError("Independent chunk boundaries require trimming encoder delay")
                if any(_probe_merge_stream(path) != first for path in files[1:]):
                    raise ValueError("Audio chunk stream parameters differ")
                concat_path = staging / "concat.txt"
                concat_path.write_text(build_concat_list(files), encoding="utf-8")
                command += ["-f", "concat", "-safe", "0", "-i", str(concat_path), "-map", "0:a:0", "-c:a", "copy"]
            subprocess.run(command + [str(merged)], cwd=staging, capture_output=True, text=True, check=True)
        except (subprocess.SubprocessError, OSError, ValueError) as copy_error:
            diagnostic = getattr(copy_error, "stderr", None) or str(copy_error)
            logger.debug("Audio stream copy unavailable, decoding chunks separately: %s", diagnostic.strip())
            try:
                pydub_merge_audio_segments(files, str(merged), output_format)
            except Exception as decode_error:
                raise RuntimeError(
                    f"Could not merge {output_format} audio chunks. "
                    f"FFmpeg stream copy: {diagnostic.strip()}. "
                    f"Decode and export: {getattr(decode_error, 'stderr', None) or decode_error}"
                ) from decode_error
        os.replace(merged, output_file)


def merge_audio_segments(audio_segments: List[io.BytesIO], output_file: str, output_format: str,
                         chunk_ids: List[str], use_pydub_merge: bool) -> None:
    """Merge audio chunks, preserving the original bytes for single-chunk output."""
    if not audio_segments:
        logger.warning("No audio segments to write")
        return
    # These raw Azure formats can be concatenated directly without container headers.
    if len(audio_segments) == 1 or output_format in {"g722", "alaw", "mulaw"}:
        with tempfile.TemporaryDirectory(dir=Path(output_file).absolute().parent) as directory:
            staged = Path(directory) / "output"
            direct_merge_audio_segments(audio_segments, staged)
            os.replace(staged, output_file)
        return
    if not use_pydub_merge:
        logger.info("Using FFmpeg to merge audio segments: %s", chunk_ids)
        ffmpeg_merge_audio_segments(audio_segments, output_file, output_format)
        return

    logger.info("Using pydub to merge audio segments: %s", chunk_ids)
    tmp_files = []
    try:
        for index, segment in enumerate(audio_segments):
            tmp_files.append(save_segment_tmp(segment, output_format, chunk_ids[index]))
        pydub_merge_audio_segments(tmp_files, output_file, output_format)
    finally:
        for tmp_file in tmp_files:
            Path(tmp_file).unlink(missing_ok=True)

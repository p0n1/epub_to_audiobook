import asyncio
import errno
import math
import shutil
from itertools import groupby
from pathlib import Path
from tempfile import TemporaryDirectory
from time import sleep

import edge_tts

from audiobook_generator.config.general_config import GeneralConfig
from audiobook_generator.core import audio_io
from audiobook_generator.core.audio_tags import AudioTags
from audiobook_generator.core.diagnostics import NoAudioError, synthesis_diagnostic
from audiobook_generator.core.synthesis_log import progress, stage, with_chapter
from audiobook_generator.tts_providers.base_tts_provider import BaseTTSProvider
from audiobook_generator.tts_providers.microsoft import (
    DEFAULT_VOICES,
    MICROSOFT_BREAK,
    language_voices,
    validate_break_duration,
)
from audiobook_generator.utils.pauses import synthesis_text
from audiobook_generator.utils.utils import (
    set_audio_tags,
    split_text,
)

MAX_RETRIES = 6  # Total attempts per chunk
# edge-tts' receive_timeout does not cover a stalled websocket, so a dropped
# connection can hang forever; cap each chunk so it fails and gets retried.
CHUNK_TIMEOUT_SECONDS = 300


# Credit: https://gist.github.com/moha-abdi/8ddbcb206c38f592c65ada1e5479f2bf
# @phuchoang2603 contributed pause support in https://github.com/p0n1/epub_to_audiobook/pull/45
class CommWithPauses:
    # This class uses edge_tts to generate text
    # but with pauses for example:- text: 'Hello
    # this is simple text. [pause: 1000] Paused 1000ms'
    def __init__(
        self,
        text: str,
        voice_name: str,
        break_string: str,
        break_duration: int = 1250,
        output_format_ext: str = "mp3",
        batch_short_paragraphs: bool = False,
        language: str = "en-US",
        **kwargs,
    ) -> None:
        self.full_text = text
        self.voice_name = voice_name
        self.break_string = break_string
        self.break_duration = int(break_duration)
        self.output_format_ext = output_format_ext
        self.batch_short_paragraphs = batch_short_paragraphs
        cjk = language.lower().startswith(("zh", "ja", "ko"))
        self.short_limit, self.batch_budget = (50, 240) if cjk else (120, 600)
        self.batch_pause = min(self.break_duration, 500)
        self.short_run_mask: list[bool] | None = None
        self.streams = 0
        self.kwargs = kwargs

        self.parsed = self.parse_text()

    def parse_text(self):
        parts = self.full_text.split(self.break_string)

        # Filter out empty parts and parts that don't contain meaningful text which may cause NoAudioReceived error in Edge TTS, then strip each meaningful part
        meaningful_parts = []
        for part in parts:
            if self._is_meaningful_text(part):
                meaningful_parts.append(part.strip())
        
        progress.debug("Edge stream parts=%d", len(meaningful_parts))
        return meaningful_parts

    def _is_meaningful_text(self, text: str) -> bool:
        """
        Check if a text chunk contains meaningful content for Edge TTS generation.

        Args:
            text: The text chunk to check

        Returns:
            True if the text is meaningful for Edge TTS, False otherwise
        """

        stripped_text = text.strip()
        if not stripped_text:
            return False

        # Check if the text contains any alphanumeric characters
        # This filters out problematic pure punctuations without alphanumeric content which may cause NoAudioReceived error in Edge TTS
        # but keeps single letters like 'A', 'B', 'C', or 'A,' 'B,' 'C,'
        if not any(
            char.isalnum() for char in stripped_text
        ):  # means every character in the text is not alphanumeric
            if len(stripped_text) >= 50:
                progress.warning("Edge skipping %d characters without alphanumeric content", len(stripped_text))
            return False
        return True

    @staticmethod
    def _short_runs(short: list[bool]) -> list[bool]:
        """Mark every paragraph in a run of at least three short paragraphs."""
        mask = []
        for is_short, group in groupby(short):
            count = sum(1 for _ in group)
            mask.extend([is_short and count >= 3] * count)
        return mask

    def _utterances(self) -> list[tuple[str, int]]:
        """Pair each stream's text with the silence to insert after it."""
        if not self.parsed:
            return []
        if self.break_duration <= 0:
            return [("\n\n".join(self.parsed), 0)]

        mask = self.short_run_mask
        if mask is None:
            mask = self._short_runs([len(part) <= self.short_limit for part in self.parsed])

        utterances = []
        for batchable, group in groupby(zip(mask, self.parsed, strict=True), key=lambda item: item[0]):
            parts = [part for _, part in group]
            if not self.batch_short_paragraphs or not batchable:
                utterances.extend((part, self.break_duration) for part in parts)
                continue

            batch = parts[0]
            for part in parts[1:]:
                if len(batch) + 2 + len(part) > self.batch_budget:
                    utterances.append((batch, self.batch_pause))
                    batch = part
                else:
                    batch += "\n\n" + part
            utterances.append((batch, self.break_duration))

        # The provider handles pauses between chunks.
        utterances[-1] = (utterances[-1][0], 0)
        return utterances

    def write_pause(self, output, duration_ms=None):
        remaining = 48 * (self.break_duration if duration_ms is None else duration_ms)
        while remaining > 0:
            length = min(remaining, 65536)
            output.write(bytes(length))
            remaining -= length

    async def write_pcm(self, attempt: Path, cancel_event=None):
        with attempt.open("wb") as output:
            for content, pause_ms in self._utterances():
                audio_io.check_cancelled(cancel_event)
                decoded = attempt.with_suffix(".decoded")
                await self.generate_audio(content, decoded, cancel_event)
                with decoded.open("rb") as source:
                    shutil.copyfileobj(source, output)
                if pause_ms:
                    self.write_pause(output, pause_ms)

    async def generate_audio(self, text, decoded, cancel_event):
        # One stream may deliver many packets belonging to the same MP3.
        source = decoded.with_suffix(".mp3")
        communicate = edge_tts.Communicate(text, self.voice_name, **self.kwargs)
        self.streams += 1
        with source.open("wb") as stream:
            async for chunk in communicate.stream():
                audio_io.check_cancelled(cancel_event)
                if chunk["type"] == "audio":
                    stream.write(chunk["data"])
            if not stream.tell():
                raise NoAudioError("EdgeTTS received empty audio stream for text chunk")
        try:
            with stage("encoding"):
                size = await audio_io.async_decode_audio_to_pcm_file(source, decoded, cancel_event=cancel_event)
        except (InterruptedError, FileNotFoundError, asyncio.CancelledError):
            raise
        except Exception as exc:
            detail = getattr(exc, "stderr", None) or str(exc)
            if getattr(exc, "errno", None) == errno.ENOSPC or "No space left" in detail:
                raise OSError(errno.ENOSPC, detail) from exc
            raise RuntimeError(f"Failed to decode EdgeTTS audio chunk: {detail}") from exc
        if not size or size % 2:
            raise RuntimeError("EdgeTTS decoded empty audio or incomplete PCM frame")


class EdgeTTSProvider(BaseTTSProvider):
    def __init__(self, config: GeneralConfig):
        if not config.voice_name:
            language = config.language or "en-US"
            if language not in get_edge_tts_supported_language():
                raise ValueError(f"EdgeTTS: Unsupported language: {language}")
            _, config.voice_name = language_voices(
                language, get_edge_tts_supported_voices(), DEFAULT_VOICES["edge"]
            )
        config.output_format = config.output_format or "audio-24khz-48kbitrate-mono-mp3"
        config.voice_rate = config.voice_rate or "+0%"
        config.voice_volume = config.voice_volume or "+0%"
        config.voice_pitch = config.voice_pitch or "+0Hz"
        config.proxy = config.proxy or None

        # 0.000$ per 1 million characters
        # or 0.000$ per 1000 characters
        self.price = 0.000
        super().__init__(config)

    def validate_config(self):
        self.config.break_duration = validate_break_duration(self.config.break_duration)
        # no need to send request to edge-tts to get supported voices, just use the hardcoded list.
        supported_voices = get_edge_tts_supported_voices()
        if self.config.voice_name not in supported_voices:
            raise ValueError(
                f"EdgeTTS: Unsupported voice name: {self.config.voice_name}"
            )

    @with_chapter
    def text_to_speech(
        self,
        text: str,
        output_file: str,
        audio_tags: AudioTags,
    ):
        # edge-tts package has a much higher limit than below, but I feels better to use a smaller limit to reduce the risk of error.
        # just use the same value as azure-tts-provider now, change it if needed.
        max_chars = 1800 if self.config.language.lower().startswith("zh") else 3000

        cancel_event = getattr(self.config, "_cancel_event", None)
        audio_io.check_cancelled(cancel_event)
        text, marker = synthesis_text(text, self.get_break_string().strip())
        chunks = list(self._split_chunks(text, marker, max_chars))
        if not chunks:
            raise ValueError("EdgeTTS found no meaningful text to synthesize")
        progress.debug("Edge split chunks=%d max_chars=%d", len(chunks), max_chars)
        comms = []
        short = []
        for chunk, pause_before in chunks:
            comm = CommWithPauses(
                chunk, self.config.voice_name, marker, self.config.break_duration,
                batch_short_paragraphs=True, language=self.config.language,
                rate=self.config.voice_rate, volume=self.config.voice_volume,
                pitch=self.config.voice_pitch, proxy=self.config.proxy,
            )
            comms.append((comm, pause_before))
            start = len(short)
            short.extend(len(part) <= comm.short_limit for part in comm.parsed)
            if start and not pause_before:
                # Both pieces belong to a single length-split long paragraph.
                short[start - 1] = short[start] = False
        mask = CommWithPauses._short_runs(short)

        streams = paragraphs = 0

        with TemporaryDirectory() as directory:
            chapter = Path(directory) / "chapter.pcm"
            attempt = Path(directory) / "attempt.pcm"
            with chapter.open("wb") as output:
                offset = 0
                for i, (comm, pause_before) in enumerate(comms, 1):
                    end = offset + len(comm.parsed)
                    comm.short_run_mask = mask[offset:end]
                    same_run = pause_before and mask[offset - 1] and mask[offset]
                    offset = end
                    progress.info("Edge chunk=%d/%d chars=%d", i, len(chunks), sum(map(len, comm.parsed)))
                    self._write_chunk(comm, attempt, cancel_event, i, len(chunks))
                    streams += comm.streams
                    paragraphs += len(comm.parsed)
                    if i > 1 and not pause_before:
                        paragraphs -= 1  # Continuation of a length-split paragraph.
                    # Commit only a complete attempt. write_pcm truncates partial attempts on retry.
                    if pause_before and comm.break_duration > 0:
                        duration = comm.batch_pause if same_run else comm.break_duration
                        comm.write_pause(output, duration)
                    with attempt.open("rb") as source:
                        shutil.copyfileobj(source, output)

            progress.info("Edge chunks=%d streams=%d paragraphs=%d", len(chunks), streams, paragraphs)
            with audio_io.stage_atomic_output(output_file) as staged:
                audio_io.export_pcm_file_to_audio(chapter, staged, self.get_output_file_extension(),
                                                  bitrate=self._get_target_bitrate(), cancel_event=cancel_event)
                set_audio_tags(staged, audio_tags)
                audio_io.check_cancelled(cancel_event)

    def _split_chunks(self, text, marker, max_chars):
        """Keep pause markers intact and distinguish semantic breaks from length splits."""
        # Streams replace each marker with two newlines, including one-character fallback markers.
        separator_size = max(len(marker), 2)
        pending_size = 0
        pending = ""
        pause_before = False
        for part in text.split(marker):
            first = True
            for piece in split_text(part, max_chars, self.config.language):
                if not any(char.isalnum() for char in piece):
                    continue
                if pending and first and pending_size + separator_size + len(piece) <= max_chars:
                    pending += marker + piece
                    pending_size += separator_size + len(piece)
                else:
                    if pending:
                        yield pending, pause_before
                        pause_before = first
                    pending = piece
                    pending_size = len(piece)
                first = False
        if pending:
            yield pending, pause_before

    def _write_chunk(self, comm, attempt, cancel_event, i, total):
        for retry in range(MAX_RETRIES):
            audio_io.check_cancelled(cancel_event)
            try:
                asyncio.run(asyncio.wait_for(comm.write_pcm(attempt, cancel_event), CHUNK_TIMEOUT_SECONDS))
                return
            except (InterruptedError, FileNotFoundError, ValueError):
                raise
            except Exception as exc:
                diag = synthesis_diagnostic(exc)
                no_audio = isinstance(exc, edge_tts.exceptions.NoAudioReceived)
                if no_audio or diag["code"] == "authentication_failed" or getattr(exc, "errno", None) == errno.ENOSPC or retry == MAX_RETRIES - 1:
                    raise
                delay = min(60, 2**retry)
                progress.warning("Edge chunk=%d/%d retry=%d/%d wait=%ds code=%s",
                                 i, total, retry + 1, MAX_RETRIES - 1, delay, diag["code"])
                with stage("retry"):
                    if cancel_event is None:
                        sleep(delay)
                    elif cancel_event.wait(delay):
                        raise InterruptedError("Conversion cancelled") from exc

    def estimate_cost(self, total_chars):
        return math.ceil(total_chars / 1000) * self.price

    def is_free(self) -> bool:
        return True

    def get_break_string(self):
        return MICROSOFT_BREAK

    def get_output_file_extension(self):
        if self.config.output_format.endswith("mp3"):
            return "mp3"
        else:
            # Only mp3 supported in edge-tts https://github.com/rany2/edge-tts/issues/179
            raise NotImplementedError(
                f"Unknown file extension for output format: {self.config.output_format}. Only mp3 supported in edge-tts. See https://github.com/rany2/edge-tts/issues/179."
            )

    def _get_target_bitrate(self) -> str:
        """
        Edge TTS only supports MP3; use 48 kbps to match edge-tts stream quality.
        """
        return "48k"


def get_edge_tts_supported_language():
    return [
        "af-ZA", "am-ET", "ar-AE", "ar-BH", "ar-DZ", "ar-EG", "ar-IQ", "ar-JO", "ar-KW", "ar-LB", "ar-LY", "ar-MA",
        "ar-OM", "ar-QA", "ar-SA", "ar-SY", "ar-TN", "ar-YE", "az-AZ", "bg-BG", "bn-BD", "bn-IN", "bs-BA", "ca-ES",
        "cs-CZ", "cy-GB", "da-DK", "de-AT", "de-CH", "de-DE", "el-GR", "en-AU", "en-CA", "en-GB", "en-HK", "en-IE",
        "en-IN", "en-KE", "en-NG", "en-NZ", "en-PH", "en-SG", "en-TZ", "en-US", "en-ZA", "es-AR", "es-BO", "es-CL",
        "es-CO", "es-CR", "es-CU", "es-DO", "es-EC", "es-ES", "es-GQ", "es-GT", "es-HN", "es-MX", "es-NI", "es-PA",
        "es-PE", "es-PR", "es-PY", "es-SV", "es-US", "es-UY", "es-VE", "et-EE", "fa-IR", "fi-FI", "fil-PH", "fr-BE",
        "fr-CA", "fr-CH", "fr-FR", "ga-IE", "gl-ES", "gu-IN", "he-IL", "hi-IN", "hr-HR", "hu-HU", "id-ID", "is-IS",
        "it-IT", "iu-Cans-CA", "iu-Latn-CA", "ja-JP", "jv-ID", "ka-GE", "kk-KZ", "km-KH", "kn-IN", "ko-KR", "lo-LA", "lt-LT",
        "lv-LV", "mk-MK", "ml-IN", "mn-MN", "mr-IN", "ms-MY", "mt-MT", "my-MM", "nb-NO", "ne-NP", "nl-BE", "nl-NL",
        "pl-PL", "ps-AF", "pt-BR", "pt-PT", "ro-RO", "ru-RU", "si-LK", "sk-SK", "sl-SI", "so-SO", "sq-AL", "sr-RS",
        "su-ID", "sv-SE", "sw-KE", "sw-TZ", "ta-IN", "ta-LK", "ta-MY", "ta-SG", "te-IN", "th-TH", "tr-TR", "uk-UA",
        "ur-IN", "ur-PK", "uz-UZ", "vi-VN", "zh-CN", "zh-HK", "zh-TW", "zu-ZA"
    ]

def get_edge_tts_supported_voices():
    return [
        "af-ZA-AdriNeural", "af-ZA-WillemNeural", "am-ET-AmehaNeural", "am-ET-MekdesNeural", "ar-AE-FatimaNeural",
        "ar-AE-HamdanNeural", "ar-BH-AliNeural", "ar-BH-LailaNeural", "ar-DZ-AminaNeural", "ar-DZ-IsmaelNeural",
        "ar-EG-SalmaNeural", "ar-EG-ShakirNeural", "ar-IQ-BasselNeural", "ar-IQ-RanaNeural", "ar-JO-SanaNeural",
        "ar-JO-TaimNeural", "ar-KW-FahedNeural", "ar-KW-NouraNeural", "ar-LB-LaylaNeural", "ar-LB-RamiNeural",
        "ar-LY-ImanNeural", "ar-LY-OmarNeural", "ar-MA-JamalNeural", "ar-MA-MounaNeural", "ar-OM-AbdullahNeural",
        "ar-OM-AyshaNeural", "ar-QA-AmalNeural", "ar-QA-MoazNeural", "ar-SA-HamedNeural", "ar-SA-ZariyahNeural",
        "ar-SY-AmanyNeural", "ar-SY-LaithNeural", "ar-TN-HediNeural", "ar-TN-ReemNeural", "ar-YE-MaryamNeural",
        "ar-YE-SalehNeural", "az-AZ-BabekNeural", "az-AZ-BanuNeural", "bg-BG-BorislavNeural", "bg-BG-KalinaNeural",
        "bn-BD-NabanitaNeural", "bn-BD-PradeepNeural", "bn-IN-BashkarNeural", "bn-IN-TanishaaNeural",
        "bs-BA-GoranNeural", "bs-BA-VesnaNeural", "ca-ES-EnricNeural", "ca-ES-JoanaNeural", "cs-CZ-AntoninNeural",
        "cs-CZ-VlastaNeural", "cy-GB-AledNeural", "cy-GB-NiaNeural", "da-DK-ChristelNeural", "da-DK-JeppeNeural",
        "de-AT-IngridNeural", "de-AT-JonasNeural", "de-CH-JanNeural", "de-CH-LeniNeural", "de-DE-AmalaNeural",
        "de-DE-ConradNeural", "de-DE-FlorianMultilingualNeural", "de-DE-KatjaNeural", "de-DE-KillianNeural",
        "de-DE-SeraphinaMultilingualNeural", "el-GR-AthinaNeural", "el-GR-NestorasNeural", "en-AU-NatashaNeural",
        "en-AU-WilliamNeural", "en-CA-ClaraNeural", "en-CA-LiamNeural", "en-GB-LibbyNeural", "en-GB-MaisieNeural",
        "en-GB-RyanNeural", "en-GB-SoniaNeural", "en-GB-ThomasNeural", "en-HK-SamNeural", "en-HK-YanNeural",
        "en-IE-ConnorNeural", "en-IE-EmilyNeural", "en-IN-NeerjaExpressiveNeural", "en-IN-NeerjaNeural",
        "en-IN-PrabhatNeural", "en-KE-AsiliaNeural", "en-KE-ChilembaNeural", "en-NG-AbeoNeural", "en-NG-EzinneNeural",
        "en-NZ-MitchellNeural", "en-NZ-MollyNeural", "en-PH-JamesNeural", "en-PH-RosaNeural", "en-SG-LunaNeural",
        "en-SG-WayneNeural", "en-TZ-ElimuNeural", "en-TZ-ImaniNeural", "en-US-AnaNeural", "en-US-AndrewMultilingualNeural",
        "en-US-AndrewNeural", "en-US-AriaNeural", "en-US-AvaMultilingualNeural", "en-US-AvaNeural",
        "en-US-BrianMultilingualNeural", "en-US-BrianNeural", "en-US-ChristopherNeural", "en-US-EmmaMultilingualNeural",
        "en-US-EmmaNeural", "en-US-EricNeural", "en-US-GuyNeural", "en-US-JennyNeural", "en-US-MichelleNeural",
        "en-US-RogerNeural", "en-US-SteffanNeural", "en-ZA-LeahNeural", "en-ZA-LukeNeural", "es-AR-ElenaNeural",
        "es-AR-TomasNeural", "es-BO-MarceloNeural", "es-BO-SofiaNeural", "es-CL-CatalinaNeural", "es-CL-LorenzoNeural",
        "es-CO-GonzaloNeural", "es-CO-SalomeNeural", "es-CR-JuanNeural", "es-CR-MariaNeural", "es-CU-BelkysNeural",
        "es-CU-ManuelNeural", "es-DO-EmilioNeural", "es-DO-RamonaNeural", "es-EC-AndreaNeural", "es-EC-LuisNeural",
        "es-ES-AlvaroNeural", "es-ES-ElviraNeural", "es-ES-XimenaNeural", "es-GQ-JavierNeural", "es-GQ-TeresaNeural",
        "es-GT-AndresNeural", "es-GT-MartaNeural", "es-HN-CarlosNeural", "es-HN-KarlaNeural", "es-MX-DaliaNeural",
        "es-MX-JorgeNeural", "es-NI-FedericoNeural", "es-NI-YolandaNeural", "es-PA-MargaritaNeural", "es-PA-RobertoNeural",
        "es-PE-AlexNeural", "es-PE-CamilaNeural", "es-PR-KarinaNeural", "es-PR-VictorNeural", "es-PY-MarioNeural",
        "es-PY-TaniaNeural", "es-SV-LorenaNeural", "es-SV-RodrigoNeural", "es-US-AlonsoNeural", "es-US-PalomaNeural",
        "es-UY-MateoNeural", "es-UY-ValentinaNeural", "es-VE-PaolaNeural", "es-VE-SebastianNeural", "et-EE-AnuNeural",
        "et-EE-KertNeural", "fa-IR-DilaraNeural", "fa-IR-FaridNeural", "fi-FI-HarriNeural", "fi-FI-NooraNeural",
        "fil-PH-AngeloNeural", "fil-PH-BlessicaNeural", "fr-BE-CharlineNeural", "fr-BE-GerardNeural", "fr-CA-AntoineNeural",
        "fr-CA-JeanNeural", "fr-CA-SylvieNeural", "fr-CA-ThierryNeural", "fr-CH-ArianeNeural", "fr-CH-FabriceNeural",
        "fr-FR-DeniseNeural", "fr-FR-EloiseNeural", "fr-FR-HenriNeural", "fr-FR-RemyMultilingualNeural",
        "fr-FR-VivienneMultilingualNeural", "ga-IE-ColmNeural", "ga-IE-OrlaNeural", "gl-ES-RoiNeural", "gl-ES-SabelaNeural",
        "gu-IN-DhwaniNeural", "gu-IN-NiranjanNeural", "he-IL-AvriNeural", "he-IL-HilaNeural", "hi-IN-MadhurNeural",
        "hi-IN-SwaraNeural", "hr-HR-GabrijelaNeural", "hr-HR-SreckoNeural", "hu-HU-NoemiNeural", "hu-HU-TamasNeural",
        "id-ID-ArdiNeural", "id-ID-GadisNeural", "is-IS-GudrunNeural", "is-IS-GunnarNeural", "it-IT-DiegoNeural",
        "it-IT-ElsaNeural", "it-IT-GiuseppeMultilingualNeural", "it-IT-IsabellaNeural", "iu-Cans-CA-SiqiniqNeural",
        "iu-Cans-CA-TaqqiqNeural", "iu-Latn-CA-SiqiniqNeural", "iu-Latn-CA-TaqqiqNeural", "ja-JP-KeitaNeural",
        "ja-JP-NanamiNeural", "jv-ID-DimasNeural", "jv-ID-SitiNeural", "ka-GE-EkaNeural", "ka-GE-GiorgiNeural",
        "kk-KZ-AigulNeural", "kk-KZ-DauletNeural", "km-KH-PisethNeural", "km-KH-SreymomNeural", "kn-IN-GaganNeural",
        "kn-IN-SapnaNeural", "ko-KR-HyunsuMultilingualNeural", "ko-KR-InJoonNeural", "ko-KR-SunHiNeural",
        "lo-LA-ChanthavongNeural", "lo-LA-KeomanyNeural", "lt-LT-LeonasNeural", "lt-LT-OnaNeural", "lv-LV-EveritaNeural",
        "lv-LV-NilsNeural", "mk-MK-AleksandarNeural", "mk-MK-MarijaNeural", "ml-IN-MidhunNeural", "ml-IN-SobhanaNeural",
        "mn-MN-BataaNeural", "mn-MN-YesuiNeural", "mr-IN-AarohiNeural", "mr-IN-ManoharNeural", "ms-MY-OsmanNeural",
        "ms-MY-YasminNeural", "mt-MT-GraceNeural", "mt-MT-JosephNeural", "my-MM-NilarNeural", "my-MM-ThihaNeural",
        "nb-NO-FinnNeural", "nb-NO-PernilleNeural", "ne-NP-HemkalaNeural", "ne-NP-SagarNeural", "nl-BE-ArnaudNeural",
        "nl-BE-DenaNeural", "nl-NL-ColetteNeural", "nl-NL-FennaNeural", "nl-NL-MaartenNeural", "pl-PL-MarekNeural",
        "pl-PL-ZofiaNeural", "ps-AF-GulNawazNeural", "ps-AF-LatifaNeural", "pt-BR-AntonioNeural", "pt-BR-FranciscaNeural",
        "pt-BR-ThalitaMultilingualNeural", "pt-PT-DuarteNeural", "pt-PT-RaquelNeural", "ro-RO-AlinaNeural",
        "ro-RO-EmilNeural", "ru-RU-DmitryNeural", "ru-RU-SvetlanaNeural", "si-LK-SameeraNeural", "si-LK-ThiliniNeural",
        "sk-SK-LukasNeural", "sk-SK-ViktoriaNeural", "sl-SI-PetraNeural", "sl-SI-RokNeural", "so-SO-MuuseNeural",
        "so-SO-UbaxNeural", "sq-AL-AnilaNeural", "sq-AL-IlirNeural", "sr-RS-NicholasNeural", "sr-RS-SophieNeural",
        "su-ID-JajangNeural", "su-ID-TutiNeural", "sv-SE-MattiasNeural", "sv-SE-SofieNeural", "sw-KE-RafikiNeural",
        "sw-KE-ZuriNeural", "sw-TZ-DaudiNeural", "sw-TZ-RehemaNeural", "ta-IN-PallaviNeural", "ta-IN-ValluvarNeural",
        "ta-LK-KumarNeural", "ta-LK-SaranyaNeural", "ta-MY-KaniNeural", "ta-MY-SuryaNeural", "ta-SG-AnbuNeural",
        "ta-SG-VenbaNeural", "te-IN-MohanNeural", "te-IN-ShrutiNeural", "th-TH-NiwatNeural", "th-TH-PremwadeeNeural",
        "tr-TR-AhmetNeural", "tr-TR-EmelNeural", "uk-UA-OstapNeural", "uk-UA-PolinaNeural", "ur-IN-GulNeural",
        "ur-IN-SalmanNeural", "ur-PK-AsadNeural", "ur-PK-UzmaNeural", "uz-UZ-MadinaNeural", "uz-UZ-SardorNeural",
        "vi-VN-HoaiMyNeural", "vi-VN-NamMinhNeural", "zh-CN-XiaoxiaoNeural", "zh-CN-XiaoyiNeural", "zh-CN-YunjianNeural",
        "zh-CN-YunxiNeural", "zh-CN-YunxiaNeural", "zh-CN-YunyangNeural", "zh-CN-liaoning-XiaobeiNeural",
        "zh-CN-shaanxi-XiaoniNeural", "zh-HK-HiuGaaiNeural", "zh-HK-HiuMaanNeural", "zh-HK-WanLungNeural",
        "zh-TW-HsiaoChenNeural", "zh-TW-HsiaoYuNeural", "zh-TW-YunJheNeural", "zu-ZA-ThandoNeural", "zu-ZA-ThembaNeural"
    ]

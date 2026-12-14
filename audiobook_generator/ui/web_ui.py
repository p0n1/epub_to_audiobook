import os
import shutil
from datetime import datetime
from multiprocessing import Event, Process
from pathlib import Path
from threading import Lock
from uuid import uuid4

import gradio as gr
from gradio_log import Log

from audiobook_generator.cli import main
from audiobook_generator.config.general_config import GeneralConfig
from audiobook_generator.tts_providers.azure_tts_provider import (
    get_azure_supported_languages,
    get_azure_supported_output_formats,
    get_azure_supported_voices,
)
from audiobook_generator.tts_providers.edge_tts_provider import (
    get_edge_tts_supported_language,
    get_edge_tts_supported_output_formats,
    get_edge_tts_supported_voices,
)
from audiobook_generator.tts_providers.openai_tts_provider import (
    get_openai_instructions_example,
    get_openai_supported_models,
    get_openai_supported_output_formats,
    get_openai_supported_voices,
)
from audiobook_generator.tts_providers.piper_tts_provider import (
    get_piper_supported_languages,
    get_piper_supported_qualities,
    get_piper_supported_speakers,
    get_piper_supported_voices,
)
from audiobook_generator.utils.log_handler import generate_unique_log_path

DEFAULT_PIPER_PATH = "piper"
DEFAULT_PIPER_DOCKER_IMAGE = "lscr.io/linuxserver/piper:latest"

running_process: Process | None = None
running_cancel = None
running_process_lock = Lock()
webui_log_file = None

def on_tab_change(evt: gr.SelectData):
    return evt.value


def resolve_safe_output_dir(user_output_dir: str | None, base_root: Path | None = None) -> str:
    """Resolve a Web UI output directory within the server's configured root."""
    if base_root is None:
        base_root = Path(os.environ.get("ETA_OUTPUT_ROOT", "audiobook_output"))
    root = base_root.resolve()
    requested_dir = (user_output_dir or "").strip()

    if not requested_dir:
        timestamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        candidate = root / f"{timestamp}_{uuid4().hex}"
    else:
        candidate = Path(requested_dir)
        if not candidate.is_absolute():
            # Accept paths prefixed with the configured root as well as plain subdirectories.
            root_prefix = base_root if not base_root.is_absolute() else Path(base_root.name)
            if candidate.is_relative_to(root_prefix):
                candidate = candidate.relative_to(root_prefix)
            candidate = root / candidate

    resolved = candidate.resolve()
    if not resolved.is_relative_to(root):
        raise ValueError("Output directory must be within the configured output root.")
    return str(resolved)


def get_azure_voices_by_language(language):
    voices_list = [voice for voice in get_azure_supported_voices() if voice.lower().startswith(language.lower())]
    return gr.Dropdown(voices_list, value=voices_list[0] if voices_list else None, label="Voice", interactive=True, info="Select the voice")

def get_edge_voices_by_language(language):
    voices_list = [voice for voice in get_edge_tts_supported_voices() if voice.lower().startswith(language.lower())]
    return gr.Dropdown(voices_list, value=voices_list[0] if voices_list else None, label="Voice", interactive=True, info="Select the voice")

def get_piper_supported_voices_gui(language):
    voices_list = get_piper_supported_voices(language)
    return gr.Dropdown(voices_list, value=voices_list[0] if voices_list else None, label="Voice", interactive=True, info="Select the voice")

def get_piper_supported_qualities_gui(language, voice):
    qualities_list = get_piper_supported_qualities(language, voice) if voice else []
    return gr.Dropdown(qualities_list, value=qualities_list[0] if qualities_list else None, label="Quality", interactive=True, info="Select the quality")

def get_piper_supported_speakers_gui(language, voice, quality):
    speakers_list = get_piper_supported_speakers(language, voice, quality) if voice and quality else []
    return gr.Dropdown(speakers_list, value=speakers_list[0] if speakers_list else None, label="Speaker", interactive=True, info="Select the speaker")


def process_ui_form(input_file, output_dir, worker_count, log_level, output_text, preview, skip_existing, use_pydub_merge,
                    search_and_replace_file, title_mode, new_line_mode, chapter_start, chapter_end, remove_endnotes, remove_reference_numbers,
                    model, voices, speed, openai_output_format, instructions,
                    azure_language, azure_voice, azure_output_format, azure_break_duration,
                    edge_language, edge_voice, edge_output_format, proxy, edge_voice_rate, edge_volume, edge_pitch, edge_break_duration,
                    piper_executable_path, piper_docker_image, piper_language, piper_voice, piper_quality, piper_speaker,
                    piper_noise_scale, piper_noise_w_scale, piper_length_scale, piper_sentence_silence,
                    selected_tts="Edge", piper_deployment="Docker"):

    input_path = getattr(input_file, "name", input_file)
    if not input_path:
        raise gr.Error("Please upload an EPUB file first.")

    config = GeneralConfig(None)
    config.input_file = input_path
    config.output_folder = resolve_safe_output_dir(output_dir)
    config.preview = preview
    config.output_text = output_text
    config.log = log_level
    config.worker_count = worker_count
    config.no_prompt = True
    config.skip_existing = skip_existing
    config.use_pydub_merge = use_pydub_merge

    config.title_mode = title_mode
    config.newline_mode = new_line_mode
    config.chapter_start = chapter_start
    config.chapter_end = chapter_end
    config.remove_endnotes = remove_endnotes
    config.remove_reference_numbers = remove_reference_numbers
    config.search_and_replace_file = search_and_replace_file.name if hasattr(search_and_replace_file, 'name') else search_and_replace_file

    if selected_tts == "OpenAI":
        config.tts = "openai"
        config.language = "en-US"
        config.output_format = openai_output_format
        config.voice_name = voices
        config.model_name = model
        config.instructions = instructions
        config.speed = speed
    elif selected_tts == "Azure":
        config.tts = "azure"
        config.language = azure_language
        config.voice_name = azure_voice
        config.output_format = azure_output_format
        config.break_duration = azure_break_duration
    elif selected_tts == "Edge":
        config.tts = "edge"
        config.language = edge_language
        config.voice_name = edge_voice
        config.output_format = edge_output_format
        config.proxy = proxy
        config.voice_rate = f"{edge_voice_rate:+}%"
        config.voice_volume = f"{edge_volume:+}%"
        config.voice_pitch = f"{edge_pitch:+}Hz"
        config.break_duration = edge_break_duration
    elif selected_tts == "Piper":
        config.tts = "piper"
        # Resolve these server-side even if a caller supplies values for the display fields.
        if piper_deployment == "Local":
            server_path = os.environ.get("PIPER_PATH") or DEFAULT_PIPER_PATH
            config.piper_path = shutil.which(server_path) or server_path
            config.piper_docker_image = None
        elif piper_deployment == "Docker":
            config.piper_path = None
            config.piper_docker_image = os.environ.get("PIPER_DOCKER_IMAGE") or DEFAULT_PIPER_DOCKER_IMAGE
        else:
            raise ValueError("Unsupported Piper deployment selected")
        config.model_name = f"{piper_language}-{piper_voice}-{piper_quality}"
        config.piper_speaker = piper_speaker
        config.piper_noise_scale = piper_noise_scale
        config.piper_noise_w_scale = piper_noise_w_scale
        config.piper_length_scale = piper_length_scale
        config.piper_sentence_silence = piper_sentence_silence
    else:
        raise ValueError("Unsupported TTS provider selected")

    launch_audiobook_generator(config)


def launch_audiobook_generator(config):
    global running_process, running_cancel
    with running_process_lock:
        if running_process is not None:
            try:
                if running_process.is_alive():
                    print("Audiobook generator already running")
                    return
                running_process.join()
                running_process.close()
            except ValueError:
                pass  # The process has already been closed.
            running_process = None

        running_cancel = Event()
        process = Process(target=main, args=(config, str(webui_log_file.absolute()), running_cancel))
        process.start()
        running_process = process


def terminate_audiobook_generator():
    global running_process, running_cancel
    with running_process_lock:
        if running_process is None:
            return
        try:
            was_running = running_process.is_alive()
            if was_running:
                running_cancel.set()
                running_process.join(timeout=5)
                if running_process.is_alive():
                    running_process.terminate()
            running_process.join()
            running_process.close()
            if was_running:
                print("Audiobook generator terminated manually")
        except ValueError:
            pass  # The process has already been closed.
        finally:
            running_process = running_cancel = None

def host_ui(config):
    with gr.Blocks(analytics_enabled=False, title="Epub to Audiobook Converter") as ui:
        selected_tts = gr.State("Edge")
        with gr.Row(equal_height=True):
            with gr.Column():
                input_file = gr.File(label="Select the book file to process", file_types=[".epub"], 
                                    file_count="single", interactive=True)

            with gr.Column():
                output_dir = gr.Textbox(label="Set Output Directory", value="", interactive=True,
                                        placeholder="Leave blank for auto-timestamped folder under audiobook_output")
                log_level = gr.Dropdown(["INFO", "DEBUG", "WARNING", "ERROR", "CRITICAL"], label="Log Level", value="INFO", interactive=True)

            with gr.Column():
                worker_count = gr.Slider(minimum=1, maximum=8, step=1, label="Worker Count", value=1,
                                     info="Number of workers to use for processing. More workers may speed up the process but will use more resources or cause instability. ***Only change if you know how to debug potential issues.***")

            with gr.Column():
                output_text = gr.Checkbox(label="Enable Output Text", value=False,
                                      info="Export a plain text file for each chapter.")
                preview = gr.Checkbox(label="Enable Preview Mode", value=False,
                                  info="It will not convert the to audio, only prepare chapters and cost. Recommended to toggle on when testing book parsing ***without*** audio generation.")
                skip_existing = gr.Checkbox(label="Skip Existing Chapters", value=False,
                                            info="Reuse chapter audio files already in the output directory.")
                use_pydub_merge = gr.Checkbox(label="Force decode-and-reencode merge (OpenAI and Azure)", value=False,
                                              info="Decode and re-encode even compatible audio chunks with FFmpeg.")

        gr.Markdown("---")
        with gr.Row(equal_height=True):
            with gr.Column():
                search_and_replace_file = gr.File(label="Select search and replace file (optional)", file_types=[".txt"], 
                                                 file_count="single", interactive=True)

            title_mode = gr.Dropdown(["auto", "tag_text", "first_few"], label="Title Mode", value="auto",
                                     interactive=True, info="Choose the parse mode for chapter title.")
            new_line_mode = gr.Dropdown(["single", "double", "none"], label="New Line Mode", value="double",
                                 interactive=True, info="Choose the mode of detecting new paragraphs")
            chapter_start = gr.Slider(minimum=1, maximum=9999, step=1, label="Chapter Start", value=1,
                                      interactive=True, info="Select chapter start index (default: 1)")
            chapter_end = gr.Slider(minimum=-1, maximum=9999, step=1, label="Chapter End", value=-1,
                                    interactive=True, info="Chapter end index (default: -1, means last chapter)")
            with gr.Column():
                remove_endnotes = gr.Checkbox(label="Remove Endnotes", value=False, info="Remove endnotes from text")

                remove_reference_numbers = gr.Checkbox(label="Remove Reference Numbers", value=False,
                                                       info="Remove reference numbers from text")


        gr.Markdown("---")
        with gr.Tabs(selected="edge_tab_id"):
            with gr.Tab("OpenAI", id="openai_tab_id") as open_ai_tab:
                gr.Markdown("Set the `OPENAI_API_KEY` environment variable. To use a custom API endpoint, set `OPENAI_BASE_URL`.")
                with gr.Row(equal_height=True):
                    model = gr.Dropdown(get_openai_supported_models(), label="Model", interactive=True, allow_custom_value=True)
                    voices = gr.Dropdown(get_openai_supported_voices(), label="Voice", interactive=True, allow_custom_value=True)
                    speed = gr.Slider(minimum=0.25, maximum=4.0, step=0.1, label="Speed", value=1.0,
                                      info="Speed of the speech, 1.0 is normal speed")
                    openai_output_format = gr.Dropdown(get_openai_supported_output_formats(), label="Output Format", interactive=True)
                with gr.Row(equal_height=True):
                    instructions = gr.TextArea(label="Voice Instructions", interactive=True, lines=3,
                                               value="", placeholder=get_openai_instructions_example())
                open_ai_tab.select(on_tab_change, inputs=None, outputs=selected_tts)
            with gr.Tab("Azure", id="azure_tab_id") as azure_tab:
                gr.Markdown("It is expected that user configured: `MS_TTS_KEY` and `MS_TTS_REGION` in the environment variables.")
                with gr.Row(equal_height=True):
                    azure_language = gr.Dropdown(get_azure_supported_languages(), value="en-US", label="Language",
                                               interactive=True, info="Select source language")
                    azure_voice = get_azure_voices_by_language(azure_language.value)
                    azure_output_format = gr.Dropdown(get_azure_supported_output_formats(), label="Output Format", interactive=True,
                                                value="audio-24khz-48kbitrate-mono-mp3", info="Select output format")
                    azure_break_duration = gr.Slider(minimum=0, maximum=5000, step=1, label="Break Duration", value=1250,
                                               info="Break duration in milliseconds. Valid values range from 0 to 5000, default: 1250ms")
                    azure_language.change(
                        fn=get_azure_voices_by_language,
                        inputs=azure_language,
                        outputs=azure_voice,
                    )
                azure_tab.select(on_tab_change, inputs=None, outputs=selected_tts)

            with gr.Tab("Edge", id="edge_tab_id") as edge_tab:
                with gr.Row(equal_height=True):
                    edge_language = gr.Dropdown(get_edge_tts_supported_language(), value="en-US", label="Language",
                                           interactive=True, info="Select source language")
                    edge_voice = get_edge_voices_by_language(edge_language.value)
                    edge_output_format = gr.Dropdown(get_edge_tts_supported_output_formats(), label="Output Format",
                                                      interactive=True, info="Select output format")
                    proxy = gr.Textbox(label="Proxy", value="", interactive=True, info="Optional proxy server for the TTS provider")
                    edge_voice_rate = gr.Slider(minimum=-50, maximum=100, step=1, label="Voice Rate", value=0,
                                           info="Speaking rate (speed) of the text.")
                    edge_volume = gr.Slider(minimum=-100, maximum=100, step=1, label="Voice Volume", value=0,
                                            info="Volume level of the speaking voice.")
                    edge_pitch = gr.Slider(minimum=-100, maximum=100, step=1, label="Voice Pitch", value=0,
                                           info="Baseline pitch tone for the text.")
                    edge_break_duration = gr.Slider(minimum=0, maximum=5000, step=1, label="Break Duration", value=1250,
                                               info="Break duration in milliseconds. Valid values range from 0 to 5000, default: 1250ms")

                    edge_language.change(
                        fn=get_edge_voices_by_language,
                        inputs=edge_language,
                        outputs=edge_voice,
                    )
                edge_tab.select(on_tab_change, inputs=None, outputs=selected_tts)

            with gr.Tab("Piper", id="piper_tab_id") as piper_tab:
                piper_tab.select(on_tab_change, inputs=None, outputs=selected_tts)
                with gr.Row(equal_height=True):
                    with gr.Column():
                        piper_deployment = gr.Dropdown(["Docker", "Local"], value="Docker",
                                                       label="Select Piper Deployment", interactive=True)

                        local_group = gr.Group(visible=False)
                        with local_group:
                            piper_executable_path = gr.Textbox(
                                label="Piper executable path",
                                value=os.environ.get("PIPER_PATH") or DEFAULT_PIPER_PATH,
                                interactive=False,
                            )

                        docker_group = gr.Row(visible=True, equal_height=True)
                        with docker_group:
                            piper_docker_image = gr.Textbox(
                                label="Piper Docker Image",
                                value=os.environ.get("PIPER_DOCKER_IMAGE") or DEFAULT_PIPER_DOCKER_IMAGE,
                                interactive=False,
                            )

                    piper_deployment.change(
                        fn=lambda x: (gr.update(visible=x == "Local"), gr.update(visible=x == "Docker")),
                        inputs=piper_deployment,
                        outputs=[local_group, docker_group]
                    )

                    with gr.Column():
                        with gr.Row(equal_height=True):
                            piper_language = gr.Dropdown(get_piper_supported_languages(), label="Language", value="en_US", interactive=True, info="Select language")
                            piper_voice = get_piper_supported_voices_gui(piper_language.value)
                        with gr.Row(equal_height=True):
                            piper_quality = get_piper_supported_qualities_gui(piper_language.value, piper_voice.value)
                            piper_speaker = get_piper_supported_speakers_gui(
                                piper_language.value, piper_voice.value, piper_quality.value
                            )

                    piper_language.change(
                        fn=get_piper_supported_voices_gui,
                        inputs=piper_language,
                        outputs=piper_voice,
                    )

                    piper_voice.change(
                        fn=get_piper_supported_qualities_gui,
                        inputs=[piper_language, piper_voice],
                        outputs=piper_quality,
                    )

                    piper_quality.change(
                        fn=get_piper_supported_speakers_gui,
                        inputs=[piper_language, piper_voice, piper_quality],
                        outputs=piper_speaker,
                    )

                    with gr.Column():
                        with gr.Row(equal_height=True):
                            piper_noise_scale = gr.Slider(minimum=0.0, maximum=2.0, step=0.01, label="Audio Noise Scale", value=0.667)
                            piper_noise_w_scale = gr.Slider(minimum=0.0, maximum=2.0, step=0.1, label="Width Noise Scale", value=0.8)
                        with gr.Row(equal_height=True):
                            piper_length_scale = gr.Slider(minimum=0.0, maximum=5.0, step=0.1, label="Audio Length Scale", value=1.0)
                            piper_sentence_silence = gr.Slider(minimum=0.0, maximum=2.0, step=0.1, label="Sentence Silence", value=0.2)
        gr.Markdown("---")
        with gr.Row(equal_height=True):
            gr.Button("Stop").click(
                fn=terminate_audiobook_generator,
                inputs=None,
                outputs=None)
            gr.Markdown("**Cost warning** — Starting OpenAI or Azure synthesis may incur charges. "
                        "Custom endpoint pricing is unknown. Conversion starts without further confirmation.")
            gr.Button("Start", variant="primary").click(
                fn=process_ui_form,
                inputs=[
                    input_file, output_dir, worker_count, log_level, output_text, preview, skip_existing, use_pydub_merge,
                    search_and_replace_file, title_mode, new_line_mode, chapter_start, chapter_end, remove_endnotes, remove_reference_numbers,
                    model, voices, speed, openai_output_format, instructions,
                    azure_language, azure_voice, azure_output_format, azure_break_duration,
                    edge_language, edge_voice, edge_output_format, proxy, edge_voice_rate, edge_volume, edge_pitch, edge_break_duration,
                    piper_executable_path, piper_docker_image, piper_language, piper_voice, piper_quality, piper_speaker,
                    piper_noise_scale, piper_noise_w_scale, piper_length_scale, piper_sentence_silence,
                    selected_tts, piper_deployment,
                ],
                outputs=None)
        with gr.Row():
            global webui_log_file
            webui_log_file = generate_unique_log_path("EtA_WebUI")
            webui_log_file.touch()
            Log(str(webui_log_file.absolute()), dark=True, xterm_font_size=12)

    ui.launch(server_name=config.host, server_port=config.port)

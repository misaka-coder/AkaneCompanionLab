"""Local ASR compatibility methods and the single per-Bot model cache."""

from __future__ import annotations
from typing import Any
from services.asr_business import module as asr_business_module


class LocalTranscriptionService:
    def __init__(self) -> None:
        self._whisper_model_cache: dict[tuple[str, str, str, str], Any] = {}

    def _normalize_transcript_language(self, value):
        return asr_business_module("compatibility").normalize_language(value)

    def _normalize_whisper_model_size(self, value):
        return asr_business_module("compatibility").normalize_model(value)

    def _normalize_whisper_device(self, value):
        return asr_business_module("compatibility").normalize_device(value)

    def _normalize_whisper_compute_type(self, value):
        return asr_business_module("compatibility").normalize_compute(value)

    def _load_faster_whisper_model(self, *, model_size, device, compute_type, download_root=None):
        return asr_business_module("compatibility").cached_model(
            self._whisper_model_cache,
            model_size=model_size,
            device=device,
            compute_type=compute_type,
            download_root=download_root,
        )

    def _prepare_transcription_input(self, *, ffmpeg_path, source_path, prepared_path):
        return asr_business_module("compatibility").prepare_input(
            ffmpeg_path=ffmpeg_path,
            source_path=source_path,
            prepared_path=prepared_path,
        )

    def _transcribe_prepared_audio(self, **kwargs):
        return asr_business_module("compatibility").transcribe_prepared(**kwargs)

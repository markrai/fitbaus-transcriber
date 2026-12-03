from transcriber.engine import normalize_segments, BYTES_PER_MS


REVISION = "edaa852ec7e145841d8ffdb056a99866b5f0a478"
PROFILE_PREFIX = "faster-whisper-1.2.1-large-v3-fp16-" + REVISION + "-beam5-segments-v1:"


class GpuEngine:
    def __init__(self, language):
        self.language = None if language == "auto" else language
        self.model = None

    def transcribe(self, pcm, start, end):
        import numpy as np
        if self.model is None:
            import ctranslate2
            from faster_whisper import WhisperModel
            from huggingface_hub import snapshot_download
            if ctranslate2.get_cuda_device_count() < 1 or "float16" not in ctranslate2.get_supported_compute_types("cuda"):
                raise RuntimeError("CUDA FP16 unavailable")
            model = snapshot_download("Systran/faster-whisper-large-v3", revision=REVISION,
                                      allow_patterns=["config.json", "model.bin", "tokenizer.json",
                                                      "vocabulary.json", "preprocessor_config.json"])
            self.model = WhisperModel(model, device="cuda", compute_type="float16", num_workers=1, local_files_only=True)
        audio = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768
        segments, _ = self.model.transcribe(audio, language=self.language, task="transcribe",
                                             beam_size=5, temperature=0.0, condition_on_previous_text=False,
                                             vad_filter=True)
        return normalize_segments(segments, start, end, audio_duration_ms=len(pcm) // BYTES_PER_MS)

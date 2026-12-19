"""Oversampled lookahead limiter shared by new Workbench mastering and explicit CLI trials."""
import math
import subprocess

from .narrator_synthesis import SynthesisError
from .workbench import audiobook as book

NAME = book.LIMITED_MASTERING_POLICY
ATTACK_MS = 5
RELEASE_MS = 80
OVERSAMPLE = 96000
TARGET_TOLERANCE = 1.0


def filter_chain(gain, ceiling):
    if not math.isfinite(gain) or not -150 <= gain <= book.MAX_GAIN_DB:
        raise SynthesisError("Invalid trial mastering gain")
    if not math.isfinite(ceiling) or not -20 <= ceiling <= book.TRUE_PEAK_LIMIT:
        raise SynthesisError("Invalid trial limiter ceiling")
    limit = 10 ** (ceiling / 20)
    return (f"aresample={OVERSAMPLE},volume={gain:.2f}dB,"
            f"alimiter=limit={limit:.9f}:attack={ATTACK_MS}:release={RELEASE_MS}:level=0:latency=1,"
            "aresample=24000")


def master_limited(ffmpeg, wav, meta, cover, title, author, output, *, seconds=None, progress=None):
    def stage(name, attempt=1):
        book.report_progress(progress, name, 0, 100, attempt)
        if progress is None:
            return None
        return lambda percent: book.report_progress(progress, name, percent, 100, attempt)

    integrated, peak = book.measure_loudness(ffmpeg, wav, seconds=seconds,
                                             progress=stage("analyze_loudness"))
    if integrated is None:
        raise SynthesisError("No measurable integrated loudness")
    gain = round(min(book.MAX_GAIN_DB, book.LOUDNESS_TARGET - integrated), 2)
    ceiling = book.TRUE_PEAK_LIMIT - book.ENCODER_HEADROOM
    for attempt in (1,2):
        command = [ffmpeg, "-y", "-nostdin", "-hide_banner", "-loglevel", "error",
                   "-i", str(wav), "-i", str(meta)]
        if cover is not None:
            command += ["-i", str(cover)]
        command += ["-map", "0:a:0", "-af", filter_chain(gain, ceiling), "-c:a", "aac", "-b:a", book.BITRATE,
                    "-ac", "1", "-ar", "24000"]
        if cover is not None:
            command += ["-map", "2:v:0", "-c:v", "copy", "-disposition:v:0", "attached_pic"]
        command += ["-map_metadata", "1", "-map_chapters", "1", "-movflags", "+faststart",
                    "-metadata", "title="+title, "-metadata", "artist="+author, str(output)]
        try:
            result = book.run_ffmpeg(command, seconds=seconds, progress=stage("encode_m4b", attempt))
        except (OSError, subprocess.SubprocessError):
            raise SynthesisError("Limited mastering failed to launch") from None
        if result.returncode or not output.is_file() or not 0 < output.stat().st_size <= book.MAX_FFMPEG_BYTES:
            raise SynthesisError("Limited mastering failed")
        out_i, out_peak = book.measure_loudness(ffmpeg, output, seconds=seconds,
                                                progress=stage("verify_output", attempt))
        if out_peak <= book.TRUE_PEAK_LIMIT and out_i is not None:
            return {"policy": NAME, "target_lufs": book.LOUDNESS_TARGET, "true_peak_limit_dbtp": book.TRUE_PEAK_LIMIT,
                    "input_lufs": integrated, "input_true_peak_dbtp": peak, "gain_db": gain,
                    "limiter_ceiling_dbfs": ceiling, "output_lufs": out_i, "output_true_peak_dbtp": out_peak,
                    "target_met": abs(out_i-book.LOUDNESS_TARGET) <= TARGET_TOLERANCE,
                    "attempt": attempt, "qualified": False}
        ceiling = round(ceiling - max(0.5, out_peak-book.TRUE_PEAK_LIMIT+0.5), 2)
    raise SynthesisError("Limited mastering did not meet the encoded true-peak ceiling")

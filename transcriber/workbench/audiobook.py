"""Local audiobook assembly from verified B1 research checkpoints.

Pure research-local mastering: concatenates checkpoint WAVs in reading order,
applies one conservative global peak gain, inserts fixed chapter pauses, and
muxes a chaptered M4B with ffmpeg. No inference, no publication, no settings
changes. Every input WAV is re-verified against its checkpoint marker.
"""

import hashlib
import io
import json
import math
import re
import os
from pathlib import Path
import tempfile
import struct
import subprocess
import time
import wave
import zipfile
import xml.etree.ElementTree as XML

from transcriber.enrichment.epub_inventory import (
    archive_members, read_xml, resolve_href, CONTAINER, OPF,
)
from transcriber.narrator_synthesis import MAX_AUDIO_BYTES, SAMPLE_RATE, SynthesisError


BOOK_SCHEMA = "fitbaus.narrator-audiobook/v1"
MASTERED_BOOK_SCHEMA = "fitbaus.narrator-audiobook/v2"
LOUDNESS_TARGET = -19.0
TRUE_PEAK_LIMIT = -3.0
ENCODER_HEADROOM = 1.0
MAX_GAIN_DB = 12.0
MASTERING_POLICY = "linear-integrated-loudness-v1"
LIMITED_MASTERING_POLICY = "lookahead-limited-mastering-v1"
DEFAULT_MASTERING_POLICY = LIMITED_MASTERING_POLICY
CHAPTER_PAUSE_S = 1.0
PEAK_DBFS = -3.0
BITRATE = "64k"
MAX_FFMPEG_BYTES = 4 * 1024 * 1024 * 1024
MAX_COVER_BYTES = 16 * 1024 * 1024
FFMPEG_TIMEOUT_S = 3600


def read_wav(raw):
    """Decode bounded 24 kHz mono PCM16 WAV bytes to a frame list."""
    if not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_AUDIO_BYTES:
        raise SynthesisError("Invalid checkpoint audio for assembly")
    try:
        with wave.open(io.BytesIO(raw), "rb") as stream:
            if (stream.getnchannels(), stream.getsampwidth(), stream.getframerate(),
                    stream.getcomptype()) != (1, 2, SAMPLE_RATE, "NONE"):
                raise SynthesisError("Assembly expects 24 kHz mono PCM16 WAV")
            frames = stream.getnframes()
            pcm = stream.readframes(frames)
            if len(pcm) != frames * 2:
                raise SynthesisError("Checkpoint WAV is truncated")
    except (wave.Error, EOFError):
        raise SynthesisError("Invalid checkpoint WAV") from None
    return list(struct.unpack("<%dh" % frames, pcm))


def encode_wav(frames):
    stream = io.BytesIO()
    with wave.open(stream, "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(SAMPLE_RATE)
        audio.writeframes(struct.pack("<%dh" % len(frames), *frames))
    return stream.getvalue()


def assemble_program(sections):
    """Join section frame lists with fixed pauses; apply one global peak gain.

    sections: ordered list of frame lists (one per selected section).
    Returns (wav_bytes, chapters, total_seconds) where chapters hold
    title/start/end in seconds. Gain is linear-only to PEAK_DBFS; when the
    program already peaks below target, audio is untouched.
    """
    if not sections or any(not frames for frames in sections):
        raise SynthesisError("Audiobook needs nonempty audio for every section")
    peak = 0
    for frames in sections:
        peak = max(peak, max(abs(sample) for sample in frames))
    if peak <= 0:
        raise SynthesisError("Audiobook source is silent")
    target = 10.0 ** (PEAK_DBFS / 20.0) * 32768.0
    gain = min(1.0, target / peak)
    pause = [0] * int(CHAPTER_PAUSE_S * SAMPLE_RATE)
    program, chapters, cursor = [], [], 0.0
    for position, frames in enumerate(sections, start=1):
        if position > 1:
            program.extend(pause)
            cursor += CHAPTER_PAUSE_S
        start = cursor
        if gain == 1.0:
            program.extend(frames)
        else:
            program.extend(max(-32768, min(32767, round(sample * gain))) for sample in frames)
        cursor += len(frames) / SAMPLE_RATE
        chapters.append({"title": "Section %d" % position,
                         "start_s": round(start, 3), "end_s": round(cursor, 3)})
    return encode_wav(program), chapters, round(cursor, 3)


def file_digest(stream):
    digest = hashlib.sha256()
    size = 0
    while chunk := stream.read(1024 * 1024):
        size += len(chunk)
        if size > MAX_FFMPEG_BYTES:
            raise SynthesisError("Audiobook exceeds size limit")
        digest.update(chunk)
    return digest.hexdigest(), size


def report_progress(progress, stage, completed=None, total=None, attempt=1):
    if progress is not None:
        progress({"stage": stage, "completed": completed, "total": total, "attempt": attempt})


def assemble_checkpoint_program(segments, load, destination, titles, *, progress=None, capture=None):
    peak, total_frames = 0, 0
    report_progress(progress, "verify_checkpoints", 0, len(segments))
    for position, segment in enumerate(segments, 1):
        frames = read_wav(load(segment["index"]))
        if not frames:
            raise SynthesisError("Empty checkpoint audio")
        peak = max(peak, max(abs(sample) for sample in frames))
        total_frames += len(frames)
        report_progress(progress, "verify_checkpoints", position, len(segments))
    count = sum(a == 0 or segments[a - 1]["section_index"] != row["section_index"]
                for a, row in enumerate(segments))
    pause_frames = int(CHAPTER_PAUSE_S * SAMPLE_RATE)
    if not peak or (total_frames + max(0, count - 1) * pause_frames) * 2 + 44 >= MAX_FFMPEG_BYTES:
        raise SynthesisError("Silent or oversized audiobook program")
    gain = min(1.0, 10.0 ** (PEAK_DBFS / 20.0) * 32768.0 / peak)
    chapters, cursor, prior = [], 0, None
    fd, name = tempfile.mkstemp(dir=destination.parent, suffix=".wav")
    os.close(fd)
    try:
        report_progress(progress, "assemble_chapters", 0, len(segments))
        with wave.open(name, "wb") as audio:
            audio.setnchannels(1)
            audio.setsampwidth(2)
            audio.setframerate(SAMPLE_RATE)
            for position, segment in enumerate(segments, 1):
                index = segment["section_index"]
                if prior != index:
                    if chapters:
                        chapters[-1]["end_s"] = round(cursor / SAMPLE_RATE, 3)
                        audio.writeframesraw(b"\x00" * (2 * pause_frames))
                        cursor += pause_frames
                    chapters.append({"title": titles.get(index, "Section %d" % (index + 1)),
                                     "start_s": round(cursor / SAMPLE_RATE, 3)})
                    prior = index
                raw = load(segment["index"])
                frames = read_wav(raw)
                if capture is not None:
                    capture(segment, cursor, len(frames), hashlib.sha256(raw).hexdigest())
                if gain != 1.0:
                    frames = [round(sample * gain) for sample in frames]
                audio.writeframesraw(struct.pack("<%dh" % len(frames), *frames))
                cursor += len(frames)
                report_progress(progress, "assemble_chapters", position, len(segments))
            chapters[-1]["end_s"] = round(cursor / SAMPLE_RATE, 3)
        os.replace(name, destination)
    finally:
        Path(name).unlink(missing_ok=True)
    return chapters, round(cursor / SAMPLE_RATE, 3)


def epub_presentation(raw, source):
    from transcriber.narrator_epub_sections import section_labels

    labels = section_labels(source)
    if labels is not None:
        return ({index: label["title"] for index, label in enumerate(labels) if label["title"]},
                cover_from_epub(raw))
    titles = {}
    cover = None
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            members = archive_members(archive)
            container = read_xml(archive, members, "META-INF/container.xml")
            package = container.find(CONTAINER + "rootfiles/" + CONTAINER + "rootfile").get("full-path")
            root = read_xml(archive, members, package)
            items = root.findall(OPF + "manifest/" + OPF + "item")
            paths = {row["locator"].get("member"): row["index"] for row in source["sections"]}
            xhtml = "{http://www.w3.org/1999/xhtml}"
            ncx = "{http://www.daisy.org/z3986/2005/ncx/}"
            for item in items:
                nav = "nav" in (item.get("properties") or "").split()
                legacy = item.get("media-type") == "application/x-dtbncx+xml"
                if not (nav or legacy):
                    continue
                path = resolve_href(package, item.get("href"))
                try:
                    tree = read_xml(archive, members, path, allow_html_doctype=nav)
                    entries = []
                    if nav:
                        for node in tree.iter(xhtml + "nav"):
                            if "toc" in (node.get("{http://www.idpf.org/2007/ops}type") or "").split():
                                entries.extend((a.get("href"), a) for a in node.iter(xhtml + "a"))
                    else:
                        for point in tree.iter(ncx + "navPoint"):
                            label, content = point.find(ncx + "navLabel"), point.find(ncx + "content")
                            if label is not None and content is not None:
                                entries.append((content.get("src"), label))
                    for href, label in entries:
                        if not href:
                            continue
                        try:
                            target = resolve_href(path, href.split("#", 1)[0])
                        except ValueError:
                            continue
                        title = " ".join("".join(label.itertext()).split())[:300]
                        if target in paths and title:
                            titles.setdefault(paths[target], title)
                except ValueError:
                    continue
            for path, index in paths.items():
                if index in titles or path not in members:
                    continue
                try:
                    tree = read_xml(archive, members, path, allow_html_doctype=True)
                    body = tree.find(xhtml + "body")
                    heading = next((node for node in body.iter()
                                    if node.tag in (xhtml + "h1", xhtml + "h2")), None) if body is not None else None
                    if heading is not None:
                        title = " ".join("".join(heading.itertext()).split())[:300]
                        if title:
                            titles[index] = title
                except ValueError:
                    continue
            cover = cover_from_epub(raw)
    except (ValueError, AttributeError, TypeError, OSError, zipfile.BadZipFile, RuntimeError, KeyError):
        pass
    return titles, cover


def ffmetadata(title, author, chapters):
    def escape(value):
        return "".join("\\" + c if c in "\\=;#\n" else c for c in value)
    lines = [";FFMETADATA1", "title=" + escape(title), "artist=" + escape(author or "")]
    for chapter in chapters:
        lines += ["[CHAPTER]", "TIMEBASE=1/1000",
                  "START=%d" % round(chapter["start_s"] * 1000),
                  "END=%d" % round(chapter["end_s"] * 1000),
                  "title=" + escape(chapter["title"])]
    return ("\n".join(lines) + "\n").encode("utf-8")


def sanitize_ascii(value, limit):
    text = "".join(char if 32 <= ord(char) < 127 else "?" for char in (value or ""))
    return text.strip()[:limit] or "Untitled"


def run_ffmpeg(command, *, progress=None, seconds=None):
    if progress is None:
        return subprocess.run(command, stdin=subprocess.DEVNULL,
                              stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                              timeout=FFMPEG_TIMEOUT_S, check=False)
    if not isinstance(seconds, (int, float)) or not math.isfinite(seconds) or seconds <= 0:
        raise SynthesisError("Invalid mastering progress duration")
    duration_us = max(1, round(seconds * 1_000_000))
    last = 0
    command = [command[0], "-progress", "pipe:1", "-stats_period", "0.5", *command[1:]]
    with tempfile.TemporaryDirectory(prefix="fitbaus-master-progress-") as directory:
        progress_path = Path(directory) / "progress.txt"
        with progress_path.open("wb") as writer, progress_path.open("rb") as reader, \
                tempfile.TemporaryFile() as errors:
            with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=writer, stderr=errors) as process:
                deadline = time.monotonic() + FFMPEG_TIMEOUT_S

                def read_progress():
                    nonlocal last
                    while True:
                        offset = reader.tell()
                        line = reader.readline(1024)
                        if not line:
                            return
                        if not line.endswith(b"\n"):
                            if len(line) < 1024:
                                reader.seek(offset)
                                return
                            continue
                        if not line.startswith(b"out_time_us="):
                            continue
                        value = line.removeprefix(b"out_time_us=").strip()
                        if not value.isdigit() or len(value) > 16:
                            continue
                        percent = min(99, int(value) * 100 // duration_us)
                        if percent > last:
                            last = percent
                            progress(percent)

                try:
                    while True:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise subprocess.TimeoutExpired(command, FFMPEG_TIMEOUT_S)
                        try:
                            process.wait(timeout=min(0.25, remaining))
                        except subprocess.TimeoutExpired:
                            read_progress()
                            continue
                        read_progress()
                        break
                finally:
                    if process.poll() is None:
                        process.kill()
                        process.wait()
                errors.seek(0)
                return subprocess.CompletedProcess(command, process.returncode, stderr=errors.read())


def measure_loudness(ffmpeg, path, *, progress=None, seconds=None):
    command = [ffmpeg, "-nostdin", "-hide_banner", "-nostats", "-loglevel", "info",
               "-i", str(path), "-map", "0:a:0", "-vn", "-sn", "-dn",
               "-af", "loudnorm=I=-19:TP=-3:LRA=11:print_format=json", "-f", "null", "-"]
    try:
        completed = run_ffmpeg(command, progress=progress, seconds=seconds)
        if completed.returncode:
            raise SynthesisError("Audiobook loudness measurement failed")
        matches = re.findall(rb'\{\s*"input_i"\s*:[^{}]{1,4096}\}', completed.stderr)
        if len(matches) != 1:
            raise SynthesisError("Missing or ambiguous loudness measurement")
        value = json.loads(matches[0])
        integrated, peak = float(value["input_i"]), float(value["input_tp"])
        if not math.isfinite(peak) or not -150 <= peak <= 20:
            raise SynthesisError("Invalid measured true peak")
        if integrated == -math.inf:
            integrated = None
        elif not math.isfinite(integrated) or not -100 <= integrated <= 20:
            raise SynthesisError("Invalid integrated loudness")
        return integrated, peak
    except (OSError, subprocess.SubprocessError, KeyError, TypeError, ValueError) as error:
        if isinstance(error, SynthesisError):
            raise
        raise SynthesisError("Audiobook loudness analysis failed") from None


def mastering_gain(integrated, peak):
    desired = 0.0 if integrated is None else min(MAX_GAIN_DB, LOUDNESS_TARGET - integrated)
    return round(min(desired, TRUE_PEAK_LIMIT - ENCODER_HEADROOM - peak), 2)


def mux_m4b(ffmpeg, wav_path, meta_path, cover_path, title, author, m4b_path, *,
            gain_db=0.0, progress=None, seconds=None):
    """Mux one AAC M4B with chapters, title/author, and optional cover art."""
    command = [ffmpeg, "-y", "-nostdin", "-hide_banner", "-loglevel", "error",
               "-i", str(wav_path), "-i", str(meta_path)]
    if cover_path is not None:
        command += ["-i", str(cover_path)]
    command += ["-map", "0:a", "-c:a", "aac", "-b:a", BITRATE, "-ac", "1", "-ar", "24000"]
    if not math.isfinite(gain_db) or not -150 <= gain_db <= MAX_GAIN_DB:
        raise SynthesisError("Invalid mastering gain")
    if gain_db:
        command += ["-af", "volume=%.2fdB" % gain_db]
    if cover_path is not None:
        command += ["-map", "2:v", "-c:v", "copy", "-disposition:v:0", "attached_pic"]
    command += ["-map_metadata", "1", "-movflags", "+faststart",
                "-metadata", "title=" + title, "-metadata", "artist=" + author,
                str(m4b_path)]
    try:
        completed = run_ffmpeg(command, progress=progress, seconds=seconds)
    except (OSError, subprocess.SubprocessError):
        raise SynthesisError("Audiobook muxing failed to launch") from None
    if completed.returncode or not m4b_path.is_file() or not m4b_path.stat().st_size:
        raise SynthesisError("Audiobook M4B muxing failed")
    if m4b_path.stat().st_size > MAX_FFMPEG_BYTES:
        raise SynthesisError("Assembled audiobook exceeds size limit")
    return m4b_path


def master_m4b(ffmpeg, wav_path, meta_path, cover_path, title, author, m4b_path, *,
               progress=None, seconds=None):
    def stage(name, attempt=1):
        report_progress(progress, name, 0, 100, attempt)
        if progress is None:
            return None
        return lambda percent: report_progress(progress, name, percent, 100, attempt)

    integrated, peak = measure_loudness(ffmpeg, wav_path, progress=stage("analyze_loudness"),
                                        seconds=seconds)
    gain = mastering_gain(integrated, peak)
    for attempt in (1, 2):
        mux_m4b(ffmpeg, wav_path, meta_path, cover_path, title, author, m4b_path, gain_db=gain,
                progress=stage("encode_m4b", attempt), seconds=seconds)
        output_i, output_peak = measure_loudness(ffmpeg, m4b_path,
                                                progress=stage("verify_output", attempt), seconds=seconds)
        if output_peak <= TRUE_PEAK_LIMIT:
            return {"policy": MASTERING_POLICY, "target_lufs": LOUDNESS_TARGET,
                    "true_peak_limit_dbtp": TRUE_PEAK_LIMIT,
                    "input_lufs": integrated, "input_true_peak_dbtp": peak,
                    "gain_db": gain, "output_lufs": output_i,
                    "output_true_peak_dbtp": output_peak}
        gain = round(gain - (output_peak - TRUE_PEAK_LIMIT) - 0.5, 2)
    raise SynthesisError("Mastered audiobook exceeded the true-peak ceiling")


def master_default_m4b(ffmpeg, wav_path, meta_path, cover_path, title, author, m4b_path, *,
                       progress=None, seconds=None):
    from transcriber.narrator_mastering_limiter import master_limited
    record = master_limited(ffmpeg, wav_path, meta_path, cover_path, title, author, m4b_path,
                            progress=progress, seconds=seconds)
    record = {key: value for key, value in record.items() if key != "qualified"}
    if not valid_mastering(record):
        raise SynthesisError("Invalid limited mastering result")
    return record


def valid_mastering(record):
    keys = {"policy", "target_lufs", "true_peak_limit_dbtp", "input_lufs",
            "input_true_peak_dbtp", "gain_db", "output_lufs", "output_true_peak_dbtp"}
    def number(value, low, high):
        return type(value) in (int, float) and low <= value <= high
    if not isinstance(record, dict):
        return False
    policy = record.get("policy")
    if policy == LIMITED_MASTERING_POLICY:
        extra = {"limiter_ceiling_dbfs", "target_met", "attempt"}
        if (set(record) != keys | extra
                or not number(record["limiter_ceiling_dbfs"], -20, TRUE_PEAK_LIMIT - ENCODER_HEADROOM)
                or type(record["attempt"]) is not int or record["attempt"] not in (1, 2)
                or record["input_lufs"] is None or record["output_lufs"] is None
                or not number(record["output_lufs"], -100, 20)
                or type(record["target_met"]) is not bool
                or record["target_met"] != (abs(record["output_lufs"] - LOUDNESS_TARGET) <= 1.0)):
            return False
    elif policy != MASTERING_POLICY or set(record) != keys:
        return False
    return (record["target_lufs"] == LOUDNESS_TARGET
            and record["true_peak_limit_dbtp"] == TRUE_PEAK_LIMIT
            and all(record[key] is None or number(record[key], -100, 20)
                    for key in ("input_lufs", "output_lufs"))
            and number(record["input_true_peak_dbtp"], -150, 20)
            and number(record["output_true_peak_dbtp"], -150, TRUE_PEAK_LIMIT)
            and number(record["gain_db"], -150, MAX_GAIN_DB))


def cover_from_epub(raw):
    """Extract the declared EPUB cover image, or None when absent.

    EPUB3: manifest item with properties containing "cover-image".
    EPUB2 fallback: metadata meta tag named "cover" referencing a manifest id.
    Only embedded JPEG/PNG images within bounds are returned.
    """
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            members = archive_members(archive)
            names = set(members)
            container = read_xml(archive, members, "META-INF/container.xml")
            opf_path = container.find(
                ".//{urn:oasis:names:tc:opendocument:xmlns:container}rootfile")
            if opf_path is None:
                return None
            opf_name = opf_path.get("full-path")
            if not opf_name or opf_name not in names:
                return None
            root = read_xml(archive, members, opf_name)
            namespace = "{http://www.idpf.org/2007/opf}"
            manifest = {item.get("id"): item for item in root.findall(namespace + "manifest/" + namespace + "item")}
            cover_id = next((key for key, item in manifest.items()
                             if "cover-image" in (item.get("properties") or "").split()), None)
            if cover_id is None:
                metadata = root.find(namespace + "metadata")
                if metadata is not None:
                    for meta in metadata.findall(namespace + "meta"):
                        if meta.get("name") == "cover" and meta.get("content") in manifest:
                            cover_id = meta.get("content")
                            break
            if cover_id is None:
                return None
            item = manifest[cover_id]
            media = item.get("media-type", "")
            if media not in ("image/jpeg", "image/png"):
                return None
            href = item.get("href", "")
            name = resolve_href(opf_name, href)
            if name not in names:
                return None
            info = archive.getinfo(name)
            if info.file_size > MAX_COVER_BYTES or info.file_size <= 0:
                return None
            data = archive.read(name)
            if (media == "image/jpeg" and data[:2] != b"\xff\xd8") or (
                    media == "image/png" and data[:8] != b"\x89PNG\r\n\x1a\n"):
                return None
            return data, media
    except (zipfile.BadZipFile, XML.ParseError, KeyError, OSError, EOFError,
            RuntimeError, NotImplementedError, ValueError):
        return None

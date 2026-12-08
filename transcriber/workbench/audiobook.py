"""Local audiobook assembly from verified B1 research checkpoints.

Pure research-local mastering: concatenates checkpoint WAVs in reading order,
applies one conservative global peak gain, inserts fixed chapter pauses, and
muxes a chaptered M4B with ffmpeg. No inference, no publication, no settings
changes. Every input WAV is re-verified against its checkpoint marker.
"""

import io
import struct
import subprocess
import wave
import zipfile
import xml.etree.ElementTree as XML

from transcriber.narrator_synthesis import MAX_AUDIO_BYTES, SAMPLE_RATE, SynthesisError


BOOK_SCHEMA = "fitbaus.narrator-audiobook/v1"
CHAPTER_PAUSE_S = 1.0
PEAK_DBFS = -3.0
BITRATE = "64k"
MAX_FFMPEG_BYTES = 4 * 1024 * 1024 * 1024
MAX_COVER_BYTES = 16 * 1024 * 1024
FFMPEG_TIMEOUT_S = 600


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


def ffmetadata(title, author, chapters):
    """Build an ffmetadata chapter file (ASCII only)."""
    lines = [";FFMETADATA1", "title=" + title, "artist=" + (author or "")]
    for chapter in chapters:
        lines += ["[CHAPTER]", "TIMEBASE=1/1000",
                  "START=%d" % round(chapter["start_s"] * 1000),
                  "END=%d" % round(chapter["end_s"] * 1000),
                  "title=" + chapter["title"]]
    return ("\n".join(lines) + "\n").encode("ascii")


def sanitize_ascii(value, limit):
    text = "".join(char if 32 <= ord(char) < 127 else "?" for char in (value or ""))
    return text.strip()[:limit] or "Untitled"


def mux_m4b(ffmpeg, wav_path, meta_path, cover_path, title, author, m4b_path):
    """Mux one AAC M4B with chapters, title/author, and optional cover art."""
    command = [ffmpeg, "-y", "-nostdin", "-hide_banner", "-loglevel", "error",
               "-i", str(wav_path), "-i", str(meta_path)]
    if cover_path is not None:
        command += ["-i", str(cover_path)]
    command += ["-map", "0:a", "-c:a", "aac", "-b:a", BITRATE, "-ac", "1", "-ar", "24000"]
    if cover_path is not None:
        command += ["-map", "2:v", "-c:v", "copy", "-disposition:v:0", "attached_pic"]
    command += ["-map_metadata", "1", "-movflags", "+faststart",
                "-metadata", "title=" + title, "-metadata", "artist=" + author,
                str(m4b_path)]
    try:
        completed = subprocess.run(command, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   timeout=FFMPEG_TIMEOUT_S, check=False)
    except (OSError, subprocess.SubprocessError):
        raise SynthesisError("Audiobook muxing failed to launch") from None
    if completed.returncode or not m4b_path.is_file() or not m4b_path.stat().st_size:
        raise SynthesisError("Audiobook M4B muxing failed")
    if m4b_path.stat().st_size > MAX_FFMPEG_BYTES:
        raise SynthesisError("Assembled audiobook exceeds size limit")
    return m4b_path


def cover_from_epub(raw):
    """Extract the declared EPUB cover image, or None when absent.

    EPUB3: manifest item with properties containing "cover-image".
    EPUB2 fallback: metadata meta tag named "cover" referencing a manifest id.
    Only embedded JPEG/PNG images within bounds are returned.
    """
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            names = set(archive.namelist())
            container = archive.read("META-INF/container.xml")
            opf_path = XML.fromstring(container).find(
                ".//{urn:oasis:names:tc:opendocument:xmlns:container}rootfile")
            if opf_path is None:
                return None
            opf_name = opf_path.get("full-path")
            if not opf_name or opf_name not in names:
                return None
            root = XML.fromstring(archive.read(opf_name))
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
            base = opf_name.rpartition("/")[0]
            name = (base + "/" + href).replace("//", "/") if base else href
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

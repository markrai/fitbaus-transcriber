import argparse
import base64
from collections import Counter
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import re
import sys

from transcriber.workbench.coordinator import MAX_BOOK_MS, PROFILE_PREFIX, ROOT, checkpoint_directory, read_window
from transcriber.contract import AudioIdentity, Cue, MAX_WINDOW_MS, TranscriptWindow

from transcriber.enrichment.epub_delivery import MAX_ASSETS, MAX_TOTAL_PNG, png_dimensions
from transcriber.enrichment.epub_enrichment import canonical, store_artifact, MAX_ARTIFACT_BYTES

from .explicit_notation import NOTATION_VERSION
from .notation_latex import LATEX_VERSION
from .notation_narration import NARRATION_NOTATION_VERSION, recognize_window
from .notation_render import BATCH, render_batch, renderer_identity

SCHEMA = "fitbaus.notation-annotation-candidate/v1"
MAX_CUES = 100000
MAX_TRANSCRIPT_BYTES = 32 * 1024 * 1024


def profile_valid(profile):
    return isinstance(profile, str) and re.fullmatch(re.escape(PROFILE_PREFIX) + r"(auto|[a-z]{2})", profile)


def window_neighbors(windows):
    iterator = iter(windows)
    sentinel = object()
    current = next(iterator, sentinel)
    previous = None
    while current is not sentinel:
        following = next(iterator, sentinel)
        yield previous, current, None if following is sentinel else following
        previous, current = current, following


def collect_recognition(identity, profile, duration_ms, windows):
    if (type(identity) is not AudioIdentity or not profile_valid(profile)
            or type(duration_ms) is not int or not 0 < duration_ms <= MAX_BOOK_MS):
        raise ValueError("Invalid notation source identity")
    digest = hashlib.sha256()
    source_windows, recognized = [], []
    cursor = total_bytes = cue_count = 0
    for previous, window, following in window_neighbors(windows):
        if (type(window) is not TranscriptWindow or window.identity != identity
                or any(type(cue) is not Cue for cue in window.cues)
                or cursor >= duration_ms or window.start_ms != cursor
                or window.end_ms != min(cursor + MAX_WINDOW_MS, duration_ms)):
            raise ValueError("Expected complete ordered transcript coverage for this revision")
        window = TranscriptWindow(identity, window.start_ms, window.end_ms, window.cues)
        raw = canonical(window.to_json())
        total_bytes += len(raw) + 1
        cue_count += len(window.cues)
        if total_bytes > MAX_TRANSCRIPT_BYTES or cue_count > MAX_CUES:
            raise ValueError("Notation transcript exceeds size or cue limit")
        digest.update(raw + b"\n")
        window_hash = hashlib.sha256(raw).hexdigest()
        source_windows.append({"start_ms": window.start_ms, "end_ms": window.end_ms,
                               "sha256": window_hash, "cue_count": len(window.cues)})
        for match in recognize_window(window, following, previous).matches:
            recognized.append({"window_start_ms": window.start_ms, "window_sha256": window_hash,
                               "start_ms": match.start_ms, "end_ms": match.end_ms,
                               "latex": match.latex, "rule": match.rule,
                               "spans": [asdict(span) for span in match.spans]})
            if len(recognized) > MAX_ASSETS:
                raise ValueError("Notation annotation count exceeds candidate limit")
        cursor = window.end_ms
    if cursor != duration_ms:
        raise ValueError("Expected complete ordered transcript coverage for this revision")

    return {
        "identity": {"source_id": identity.source_id, "item_id": identity.item_id,
                     "audio_revision": identity.audio_revision, "profile": profile,
                     "duration_ms": duration_ms, "transcript_sha256": digest.hexdigest()},
        "policy": {"recognition": NOTATION_VERSION, "latex": LATEX_VERSION,
                   "narration": NARRATION_NOTATION_VERSION},
        "source_windows": source_windows,
        "recognized": recognized,
        "cue_count": cue_count,
    }


def build_artifact(identity, profile, duration_ms, windows):
    evidence = collect_recognition(identity, profile, duration_ms, windows)
    source_windows = evidence["source_windows"]
    recognized = evidence["recognized"]
    cue_count = evidence["cue_count"]
    renderer = renderer_identity()
    formulas = sorted({row["latex"] for row in recognized})
    rendered, failures, pngs = {}, {}, {}
    total_png = 0
    image_formulas = {}
    ambiguous_images = set()
    for offset in range(0, len(formulas), BATCH):
        selected = formulas[offset:offset + BATCH]
        outcomes = render_batch(selected)
        if set(outcomes) != set(selected):
            raise RuntimeError("Notation render results do not match requested formulas")
        for latex in selected:
            output, reason = outcomes[latex]
            if output is None:
                failures[latex] = reason or "render_rejected"
                continue
            raw = base64.b64decode(output["payload_base64"], validate=True)
            key = hashlib.sha256(raw).hexdigest()
            if (png_dimensions(raw) != (output["width"], output["height"])
                    or key != output["png_sha256"] or len(raw) != output["size"]):
                raise ValueError("Invalid normalized notation PNG")
            previous = image_formulas.setdefault(key, latex)
            if previous != latex:
                ambiguous_images.add(key)
            if key not in pngs:
                total_png += len(raw)
                if total_png > MAX_TOTAL_PNG:
                    raise ValueError("Notation candidate exceeds PNG budget")
                pngs[key] = output
            rendered[latex] = key
    for latex, key in list(rendered.items()):
        if key in ambiguous_images:
            del rendered[latex]
            failures[latex] = "ambiguous_png_identity"
    for key in ambiguous_images:
        del pngs[key]
    if renderer_identity() != renderer:
        raise RuntimeError("Notation renderer changed during preparation")
    annotations, withheld = [], Counter()
    for row in recognized:
        latex = row["latex"]
        if latex not in rendered:
            withheld[failures[latex]] += 1
            continue
        annotations.append({"annotation_index": len(annotations), **row, "png_sha256": rendered[latex]})
    artifact = {
        "schema": SCHEMA,
        "identity": evidence["identity"],
        "policy": {**evidence["policy"], "renderer": renderer},
        "edition_verified": False, "render_qualified": False, "playback_qualified": False,
        "source_windows": source_windows,
        "annotations": annotations,
        "pngs": sorted(pngs.values(), key=lambda row: row["png_sha256"]),
        "summary": {"window_count": len(source_windows), "cue_count": cue_count,
                    "recognized_count": len(recognized), "candidate_count": len(annotations),
                    "unique_png_count": len(pngs), "withheld_count": sum(withheld.values()),
                    "withheld_reasons": dict(sorted(withheld.items()))},
    }
    if len(canonical(artifact)) > MAX_ARTIFACT_BYTES:
        raise ValueError("Notation candidate exceeds artifact size limit")
    return artifact


def retained_windows(root, identity, profile, duration_ms):
    directory = checkpoint_directory(Path(root), identity, profile)
    for start in range(0, duration_ms, MAX_WINDOW_MS):
        end = min(start + MAX_WINDOW_MS, duration_ms)
        path = directory / f"{start}.json"
        if any(p.is_symlink() or getattr(p, "is_junction", lambda: False)()
               for p in (path, directory, directory.parent)):
            raise ValueError("Notation checkpoint must not traverse a link")
        value = read_window(path, identity, start, end)
        yield TranscriptWindow(identity, start, end, tuple(
            Cue(row["start_ms"], row["end_ms"], row["text"]) for row in value["cues"]))


def prepare(root, identity, profile, duration_ms):
    artifact = build_artifact(identity, profile, duration_ms,
                              retained_windows(root, identity, profile, duration_ms))
    return store_artifact(root, artifact, store_name="notation", schema=SCHEMA)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Prepare local spoken notation annotation candidate; does not publish")
    parser.add_argument("--source-id", required=True)
    parser.add_argument("--item-id", required=True)
    parser.add_argument("--audio-revision", required=True)
    parser.add_argument("--duration-ms", type=int, required=True)
    parser.add_argument("--profile", default=PROFILE_PREFIX + "auto")
    parser.add_argument("--work-dir", type=Path, default=ROOT / "work")
    args = parser.parse_args(argv)
    try:
        identity = AudioIdentity(args.source_id, args.item_id, args.audio_revision)
        print(json.dumps(prepare(args.work_dir, identity, args.profile, args.duration_ms), sort_keys=True))
    except (OSError, ValueError, RuntimeError, TypeError, KeyError, AttributeError, RecursionError) as error:
        print("Notation preparation failed: " + str(error), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

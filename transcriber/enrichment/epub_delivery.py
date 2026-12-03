import argparse
import base64
from collections import Counter
import hashlib
import json
from pathlib import Path
import sys

from .epub_assets import RASTER
from .epub_enrichment import (DIGEST, EnrichmentError, MAX_ARTIFACT_BYTES, SCHEMA as SOURCE_SCHEMA,
                             build_artifact, canonical, store_artifact)
from .epub_timing import SCHEMA as TIMING_SCHEMA
from .epub_vector import VectorRejected, VectorUnavailable, render_vector
from transcriber.png import DeliveryError, MAX_PNG, MAX_WIDTH, MAX_HEIGHT, png_dimensions
from transcriber.stem.raster import normalize_raster


SCHEMA = "fitbaus.epub-delivery-candidate/v1"
POLICY = "static-rgba-png/v2"
MAX_ASSETS = 2048
MAX_TOTAL_PNG = 16 * 1024 * 1024


def read_source(root, artifact_id):
    if not isinstance(artifact_id, str) or not DIGEST.fullmatch(artifact_id):
        raise DeliveryError("Invalid enrichment artifact ID")
    directory = Path(root) / "enrichment"
    path = directory / (artifact_id + ".json")
    if directory.is_symlink() or path.is_symlink() or not path.is_file():
        raise DeliveryError("Enrichment artifact unavailable")
    with path.open("rb") as stream:
        raw = stream.read(MAX_ARTIFACT_BYTES + 1)
    if len(raw) > MAX_ARTIFACT_BYTES or hashlib.sha256(raw).hexdigest() != artifact_id:
        raise DeliveryError("Enrichment artifact digest or size mismatch")
    try:
        artifact = json.loads(raw)
        if artifact["schema"] != SOURCE_SCHEMA or canonical(artifact) != raw:
            raise ValueError()
        assets = []
        for asset in artifact["assets"]:
            row = dict(asset)
            row["payload"] = base64.b64decode(row.pop("payload_base64"), validate=True)
            assets.append(row)
        result = {**artifact["identity"], **artifact["summary"], "schema": TIMING_SCHEMA,
                  "policy": artifact["timing_policy"], "assets": assets,
                  "occurrences": artifact["occurrences"],
                  **{key: artifact[key] for key in
                     ("edition_verified", "render_qualified", "playback_qualified")}}
        if canonical(build_artifact(result)) != raw:
            raise ValueError()
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError):
        raise DeliveryError("Invalid enrichment artifact contract") from None
    return artifact, assets


def normalize_visual(asset):
    if asset["media_type"] in RASTER:
        return normalize_raster(asset)
    try:
        png = render_vector(asset)
    except VectorRejected as error:
        return None, str(error)
    except VectorUnavailable as error:
        raise DeliveryError(str(error)) from None
    return normalize_raster({"media_type": "image/png", "payload": png})


def build_delivery(artifact_id, artifact, assets):
    timed = {row["asset_id"] for row in artifact["occurrences"] if row["evidence"] is not None}
    eligible = [asset for asset in assets if asset["asset_id"] in timed]
    if len(eligible) > MAX_ASSETS:
        raise DeliveryError("Timed visual count exceeds delivery candidate limit")
    rendered, failures, pngs = {}, {}, {}
    total = 0
    for asset in eligible:
        output, reason = normalize_visual(asset)
        key = asset["asset_id"]
        if output is None:
            failures[key] = reason
            continue
        digest = output["png_sha256"]
        if digest not in pngs:
            total += output["size"]
            if total > MAX_TOTAL_PNG:
                raise DeliveryError("Delivery candidate exceeds normalized payload limit")
            pngs[digest] = output
        rendered[key] = digest
    occurrences, reasons = [], Counter()
    for row in artifact["occurrences"]:
        key, evidence = row["asset_id"], row["evidence"]
        if evidence is None:
            reason = "no_timing_evidence"
        elif key not in rendered:
            reason = failures.get(key, "renderer_not_supported")
        else:
            occurrences.append({"occurrence_index": row["occurrence_index"], "source_asset_id": key,
                                "png_sha256": rendered[key], "earliest_ms": evidence["earliest_ms"],
                                "latest_ms": evidence["latest_ms"], "method": evidence["method"]})
            continue
        reasons[reason] += 1
    return {"schema": SCHEMA, "render_policy": POLICY, "source_artifact_id": artifact_id,
            "identity": artifact["identity"], "timing_policy": artifact["timing_policy"],
            "edition_verified": False, "render_qualified": False, "playback_qualified": False,
            "summary": {"candidate_count": len(occurrences), "unique_png_count": len(pngs),
                        "withheld_count": sum(reasons.values()), "withheld_reasons": dict(reasons)},
            "pngs": sorted(pngs.values(), key=lambda row: row["png_sha256"]),
            "occurrences": occurrences}


def prepare_delivery(root, artifact_id):
    artifact, assets = read_source(root, artifact_id)
    candidate = build_delivery(artifact_id, artifact, assets)
    return store_artifact(root, candidate, store_name="delivery", schema=SCHEMA)


def main(argv=None, *, default_work_dir=None):
    parser = argparse.ArgumentParser(description="Prepare local PNG delivery candidate; does not publish")
    parser.add_argument("artifact_id")
    parser.add_argument("--work-dir", type=Path, default=default_work_dir,
                        required=default_work_dir is None)
    args = parser.parse_args(argv)
    try:
        print(json.dumps(prepare_delivery(args.work_dir, args.artifact_id), sort_keys=True))
    except (DeliveryError, EnrichmentError, OSError) as error:
        print("Delivery preparation failed: " + str(error), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

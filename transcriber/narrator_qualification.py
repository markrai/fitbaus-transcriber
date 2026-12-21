import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import sys

from .narrator_source import SCHEMA as SOURCE_SCHEMA, POLICY, MAX_SECTIONS, MAX_TEXT_BYTES


REFERENCE_SCHEMA = "fitbaus.narrator-extraction-reference/v1"
REPORT_SCHEMA = "fitbaus.narrator-extraction-report/v1"
MAX_JSON_BYTES = 128 * 1024 * 1024
MAX_REFERENCE_BYTES = 4 * 1024 * 1024
MAX_SAMPLE_SECTIONS = 128
MAX_SECTION_CHARS = 16000
MAX_SAMPLE_CHARS = 500000
MAX_CANDIDATES = 8
DIGEST = re.compile(r"[0-9a-f]{64}")
CATEGORIES = frozenset(("prose", "columns", "footnotes", "stem", "tables", "blank", "other"))


class QualificationError(ValueError):
    pass


def canonical(value):
    try:
        return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"),
                          allow_nan=False).encode("ascii")
    except (TypeError, ValueError, UnicodeError):
        raise QualificationError("Invalid qualification JSON value") from None


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def is_digest(value):
    return isinstance(value, str) and DIGEST.fullmatch(value) is not None


def unique_object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise QualificationError("Duplicate JSON key")
        value[key] = item
    return value


def read_json(path, limit):
    try:
        with Path(path).open("rb") as stream:
            raw = stream.read(limit + 1)
        if not raw or len(raw) > limit:
            raise QualificationError("Qualification input is empty or oversized")
        return json.loads(raw.decode("utf-8-sig"), object_pairs_hook=unique_object)
    except QualificationError:
        raise
    except (OSError, ValueError, RecursionError):
        raise QualificationError("Cannot read qualification JSON") from None


def valid_index(index):
    return type(index) is int and 0 <= index < MAX_SECTIONS


def valid_locator(kind, index, locator):
    if not isinstance(locator, dict):
        return False
    if kind == "pdf":
        return set(locator) == {"page"} and type(locator["page"]) is int and locator["page"] == index + 1
    base = {"spine_index", "member", "linear"}
    if (not base <= set(locator) or type(locator["spine_index"]) is not int
            or not 0 <= locator["spine_index"] <= index
            or not isinstance(locator["member"], str) or not 0 < len(locator["member"]) <= 1024
            or type(locator["linear"]) is not bool):
        return False
    if set(locator) == base:
        return locator["spine_index"] == index
    return (set(locator) == base | {"start_char", "end_char"}
            and type(locator["start_char"]) is int and type(locator["end_char"]) is int
            and 0 <= locator["start_char"] <= locator["end_char"] <= MAX_TEXT_BYTES)


def valid_text(value):
    if not isinstance(value, str) or "\x00" in value:
        return False
    try:
        value.encode("utf-8")
    except UnicodeError:
        return False
    return True


def validate_reference(value):
    if (not isinstance(value, dict)
            or set(value) != {"schema", "source_sha256", "source_format", "sections"}
            or value["schema"] != REFERENCE_SCHEMA or not is_digest(value["source_sha256"])
            or value["source_format"] not in ("pdf", "epub")
            or not isinstance(value["sections"], list)
            or not 1 <= len(value["sections"]) <= MAX_SAMPLE_SECTIONS):
        raise QualificationError("Invalid reference contract")
    previous = -1
    total = 0
    for row in value["sections"]:
        if (not isinstance(row, dict) or set(row) != {"index", "locator", "category", "text"}
                or not valid_index(row["index"]) or row["index"] <= previous
                or not valid_locator(value["source_format"], row["index"], row["locator"])
                or not isinstance(row["category"], str) or row["category"] not in CATEGORIES
                or not valid_text(row["text"]) or len(row["text"]) > MAX_SECTION_CHARS
                or (row["category"] == "blank") != (not row["text"].strip())):
            raise QualificationError("Invalid, duplicate or unordered reference section")
        previous = row["index"]
        total += len(row["text"])
    if not 0 < total <= MAX_SAMPLE_CHARS or not any(row["text"].strip() for row in value["sections"]):
        raise QualificationError("Reference must contain bounded nonempty ground truth")
    return value


def validate_manifest(value, reference):
    if (not isinstance(value, dict) or value.get("schema") != SOURCE_SCHEMA
            or value.get("policy") != POLICY or not is_digest(value.get("manifest_sha256"))
            or value.get("source_sha256") != reference["source_sha256"]
            or value.get("source_format") != reference["source_format"]
            or value.get("review_required") is not True or value.get("synthesis_qualified") is not False
            or not isinstance(value.get("extraction"), dict)
            or not isinstance(value.get("sections"), list)
            or not 1 <= len(value["sections"]) <= MAX_SECTIONS
            or type(value.get("section_count")) is not int
            or value["section_count"] != len(value["sections"])):
        raise QualificationError("Candidate does not match reference source or manifest contract")
    content = {key: item for key, item in value.items() if key != "manifest_sha256"}
    if sha(canonical(content)) != value["manifest_sha256"]:
        raise QualificationError("Candidate manifest hash mismatch")
    total_bytes = total_words = 0
    for index, row in enumerate(value["sections"]):
        if (not isinstance(row, dict) or set(row) != {"index", "locator", "text", "text_sha256",
                                                      "word_count", "findings"}
                or not valid_index(row["index"]) or row["index"] != index
                or not valid_locator(value["source_format"], index, row["locator"])
                or not valid_text(row["text"]) or not is_digest(row["text_sha256"])
                or type(row["word_count"]) is not int or not isinstance(row["findings"], dict)
                or any(not isinstance(key, str) or type(count) is not int or count <= 0
                       for key, count in row["findings"].items())):
            raise QualificationError("Invalid candidate section")
        raw = row["text"].encode("utf-8")
        count = len(row["text"].split())
        if sha(raw) != row["text_sha256"] or count != row["word_count"]:
            raise QualificationError("Candidate section identity mismatch")
        total_bytes += len(raw)
        total_words += count
    if (not 0 < total_bytes <= MAX_TEXT_BYTES or type(value.get("text_bytes")) is not int
            or total_bytes != value["text_bytes"] or type(value.get("word_count")) is not int
            or total_words != value["word_count"]):
        raise QualificationError("Candidate aggregate text counts disagree")
    if "note_references" in value["extraction"]:
        from .narrator_notes import NoteEvidenceError, checked_evidence
        if value["source_format"] != "epub":
            raise QualificationError("Note reference evidence requires an EPUB source")
        try:
            checked_evidence(value["extraction"]["note_references"], value["sections"])
        except NoteEvidenceError as error:
            raise QualificationError(str(error)) from None
    logical = value["extraction"].get("reading_order") in ("logical-sections-v2", "logical-sections-v3")
    if logical:
        labels = value["extraction"].get("logical_sections")
        if (value["source_format"] != "epub" or not isinstance(labels, list)
                or len(labels) != len(value["sections"]) or "note_references" in value["extraction"]
                or any(not isinstance(label, dict) or set(label) != {"title", "back_matter"}
                       or not isinstance(label["title"], str) or len(label["title"]) > 300
                       or type(label["back_matter"]) is not bool for label in labels)):
            raise QualificationError("Invalid logical EPUB section metadata")
        previous = None
        for row in value["sections"]:
            locator = row["locator"]
            if ("start_char" not in locator or locator["end_char"] - locator["start_char"] != len(row["text"])
                    or (not locator["linear"] and row["text"])):
                raise QualificationError("Invalid logical EPUB source range")
            if previous is not None and locator["spine_index"] == previous["spine_index"]:
                if (locator["member"] != previous["member"] or locator["linear"] != previous["linear"]
                        or locator["start_char"] != previous["end_char"] or not row["text"]):
                    raise QualificationError("Noncontiguous logical EPUB source range")
            elif (locator["spine_index"] != (previous["spine_index"] + 1 if previous else 0)
                  or locator["start_char"] != 0):
                raise QualificationError("Invalid logical EPUB reading order")
            previous = locator
    elif ("logical_sections" in value["extraction"]
          or any("start_char" in row["locator"] for row in value["sections"])):
        raise QualificationError("Logical EPUB ranges require their extraction identity")
    total_sample = 0
    for row in reference["sections"]:
        index = row["index"]
        if index >= len(value["sections"]) or row["locator"] != value["sections"][index]["locator"]:
            raise QualificationError("Candidate is missing a referenced source section")
        text = value["sections"][index]["text"]
        if len(text) > MAX_SECTION_CHARS:
            raise QualificationError("Candidate sample section exceeds scoring limit")
        total_sample += len(text)
    if total_sample > MAX_SAMPLE_CHARS:
        raise QualificationError("Candidate sample exceeds scoring limit")
    return value


def edit_distance(reference, candidate):
    if len(reference) > len(candidate):
        reference, candidate = candidate, reference
    length = len(reference)
    if not length:
        return len(candidate)
    masks = {}
    for index, symbol in enumerate(reference):
        masks[symbol] = masks.get(symbol, 0) | (1 << index)
    mask = (1 << length) - 1
    last = 1 << (length - 1)
    positive = mask
    negative = 0
    score = length
    for symbol in candidate:
        equal = masks.get(symbol, 0)
        vertical = equal | negative
        horizontal = (((equal & positive) + positive) ^ positive) | equal
        ph = negative | ~(horizontal | positive)
        mh = positive & horizontal
        score += bool(ph & last) - bool(mh & last)
        ph = ((ph << 1) | 1) & mask
        mh = (mh << 1) & mask
        positive = (mh | ~(vertical | ph)) & mask
        negative = ph & vertical
    return score


def normalize(text):
    return " ".join(text.split())


def ratio(numerator, denominator):
    return round(numerator / denominator, 6) if denominator else None


def score_section(reference, candidate):
    expected = normalize(reference["text"])
    actual = normalize(candidate["text"])
    expected_words, actual_words = expected.split(), actual.split()
    expected_bag, actual_bag = Counter(expected_words), Counter(actual_words)
    return {
        "index": reference["index"],
        "category": reference["category"],
        "reference_chars": len(expected),
        "candidate_chars": len(actual),
        "character_edits": edit_distance(expected, actual),
        "reference_words": len(expected_words),
        "candidate_words": len(actual_words),
        "word_edits": edit_distance(expected_words, actual_words),
        "missing_word_occurrences": sum((expected_bag - actual_bag).values()),
        "extra_word_occurrences": sum((actual_bag - expected_bag).values()),
        "word_order_mismatch_same_bag": expected_bag == actual_bag and expected_words != actual_words,
        "empty_expected_text_missing": bool(expected and not actual),
        "unexpected_text_on_blank": bool(not expected and actual),
        "exact_after_whitespace": expected == actual,
    }


def aggregate(rows):
    counts = {key: sum(row[key] for row in rows) for key in
              ("reference_chars", "candidate_chars", "character_edits", "reference_words",
               "candidate_words", "word_edits", "missing_word_occurrences", "extra_word_occurrences",
               "word_order_mismatch_same_bag", "empty_expected_text_missing", "unexpected_text_on_blank",
               "exact_after_whitespace")}
    return {"section_count": len(rows), **counts,
            "character_error_rate": ratio(counts["character_edits"], counts["reference_chars"]),
            "word_error_rate": ratio(counts["word_edits"], counts["reference_words"])}


def compare(reference, candidates):
    validate_reference(reference)
    if not 1 <= len(candidates) <= MAX_CANDIDATES:
        raise QualificationError("Provide one to eight candidate manifests")
    reports = []
    seen = set()
    for candidate in candidates:
        validate_manifest(candidate, reference)
        ident = candidate["manifest_sha256"]
        if ident in seen:
            raise QualificationError("Duplicate candidate manifest")
        seen.add(ident)
        rows = [score_section(row, candidate["sections"][row["index"]]) for row in reference["sections"]]
        reports.append({
            "manifest_sha256": ident,
            "source_section_count": len(candidate["sections"]),
            "all_sections_labeled": len(rows) == len(candidate["sections"]),
            "aggregate": aggregate(rows),
            "categories": {category: aggregate([row for row in rows if row["category"] == category])
                           for category in sorted({row["category"] for row in rows})},
            "sections": rows,
        })
    return {
        "schema": REPORT_SCHEMA,
        "source_sha256": reference["source_sha256"],
        "reference_sha256": sha(canonical(reference)),
        "normalization": "collapse Unicode whitespace only; case and punctuation retained",
        "reference_sections": len(reference["sections"]),
        "status": "REVIEW_REQUIRED",
        "synthesis_qualified": False,
        "candidates": reports,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description="Score local extraction manifests against independent labels")
    parser.add_argument("reference", type=Path)
    parser.add_argument("candidates", nargs="+", type=Path)
    args = parser.parse_args(argv)
    try:
        if len(args.candidates) > MAX_CANDIDATES:
            raise QualificationError("Provide one to eight candidate manifests")
        reference = read_json(args.reference, MAX_REFERENCE_BYTES)
        validate_reference(reference)
        candidates = [read_json(path, MAX_JSON_BYTES) for path in args.candidates]
        result = compare(reference, candidates)
    except (QualificationError, RecursionError):
        print("Extraction qualification rejected; check reference, manifest identities and bounds", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=True, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

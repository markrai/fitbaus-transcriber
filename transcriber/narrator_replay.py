"""Offline replay of a risk-v3 job's retained verdict evidence under another content verifier.

A risk-v3 attempt record keeps everything its content verdict was made from: the spoken text, the first transcript
and the second reading's transcript and context kind. This module re-runs a content verifier over those stored
transcripts: it renders, transcribes and changes nothing, and it reads only the job's JSON records, its policy
and its plan.

Fidelity comes first: risk-v3 replayed over the stored transcripts must reproduce every stored disposition, reason and
difference, and the reconstructed context of every second reading must have the stored kind. Only then is a
counterfactual meaningful.

A counterfactual runs n5's attempt loop over the retained attempts with another verifier. When it would accept an
attempt the real run rejected, later pieces and passages would have been read after other audio, and possibly
rendered when the real run never rendered them. Each passage's result says how far the evidence carries it:

- complete: every attempt the loop needs is retained, and every second reading it needs was made after the same
  context audio as in the real run. The counterfactual verdict is exactly what the job would have recorded, given
  the same transcripts.
- screened: every attempt is retained, but at least one second reading was made after other context audio (or
  after silence where the loop would now have audio). The stored second reading stands in for one never made, so
  the result is a screen, not a replay.
- undetermined: the loop needs an attempt or a second reading that was never made.

Jobs whose passages were regenerated after review are refused: their rounds are not replayed.
"""
import argparse
import json
from pathlib import Path
import re

from . import narrator_content
from . import narrator_content_v3c
from . import narrator_policy as policies
from . import narrator_presentation as presentation
from .narrator_synthesis import SynthesisError


VERIFIERS = {"risk-v3": narrator_content.content_verdict, "risk-v3c": narrator_content_v3c.content_verdict}
ATTEMPT = re.compile(r"[0-9]{6}\.l[0-9]\.p[0-9]{2}\.a[0-9]{2}\.json")
CHECKPOINT = re.compile(r"[0-9]{6}\.json")
REVIEW = re.compile(r"[0-9]{6}\.review\.json")
ARCHIVED_REVIEW = re.compile(r"[0-9]{6}\.review\.r[0-9]+\.json")


class Unavailable(Exception):
    """The replay needs evidence the job never produced."""


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


class Job:
    def __init__(self, directory, plan):
        directory = Path(directory)
        self.policy = read(directory / "policy.json")
        if self.policy["verification"].get("name") != "risk-v3":
            raise SynthesisError("Replay needs a risk-v3 job")
        self.segments = plan["segments"]
        self.attempts, self.checkpoints, self.reviews = {}, {}, {}
        for path in sorted(directory.iterdir()):
            if ARCHIVED_REVIEW.fullmatch(path.name):
                raise SynthesisError("Replay does not cover regenerated passages")
            if ATTEMPT.fullmatch(path.name):
                record = read(path)
                self.attempts[(record["segment_index"], record["layout_level"], record["piece"], record["attempt"])] = record
            elif CHECKPOINT.fullmatch(path.name):
                record = read(path)
                self.checkpoints[record["segment_index"]] = record
            elif REVIEW.fullmatch(path.name):
                record = read(path)
                self.reviews[record["segment_index"]] = record
        self.presentation = self.policy["presentation"]["name"]

    def layout(self, index, level):
        return presentation.layout_segment(self.segments[index], self.policy, level)

    def spoken(self, index, span):
        return presentation.present_piece(self.segments[index], span, self.presentation)[0]

    def context(self, index, level, piece, chosen, previous):
        """(kind, text, audio identity) for a second reading, as narrator_n5's preceding and edge_context build it.
        `chosen` lists the passed attempts of the earlier pieces; `previous` is the previous passage's checkpoint."""
        if piece:
            audio = chosen[piece - 1]["audio_sha256"] if len(chosen) >= piece else None
            if audio is None:
                return "silence", "", None
            return "previous-piece", self.spoken(index, self.layout(index, level)["pieces"][piece - 1]), audio
        if index == 0 or self.segments[index - 1]["section_index"] != self.segments[index]["section_index"]:
            return "silence", "", None
        if previous is None:
            return "silence", "", None
        text = " ".join(self.spoken(index - 1, span) for span in previous["layout"]["pieces"])
        return "previous-segment", text, previous["audio_sha256"]

    def passed(self, index, level, piece):
        return next((record for key, record in sorted(self.attempts.items())
                     if key[:3] == (index, level, piece) and record["outcome"] == "passed"), None)

    def real_context(self, key):
        """The context of an attempt's second reading in the real run."""
        index, level, piece, _ = key
        chosen = []
        for earlier in range(piece):
            record = self.passed(index, level, earlier)
            if record is None:
                break
            chosen.append(record)
        return self.context(index, level, piece, chosen, self.checkpoints.get(index - 1) if index else None)


def stored_second(record):
    return (record["verification"]["checks"].get("content") or {}).get("second") or {}


def content(verifier, job, record, kind, text):
    """A content verdict over an attempt's stored transcripts: (disposition, reasons, evidence)."""
    verification = record["verification"]
    if "content" not in verification["checks"]:
        return verification["disposition"], verification["reasons"], None
    second = stored_second(record)

    def corroborate():
        if "transcript" not in second:
            raise Unavailable("no second reading")
        return {"transcript": second["transcript"], "context": kind}
    edges = {"inside": verification["checks"]["content"]["inside"], "context_text": text, "corroborate": corroborate}
    return VERIFIERS[verifier](job.policy["verification"], verification["presentation"]["spoken_text"],
                               verification["transcript"], edges)


def rows(found):
    return [(row["kind"], row["start"], row["end"], row["heard"]) for row in found]


def fidelity(job):
    """Problems found replaying risk-v3 over every retained attempt; an empty list is a faithful replay."""
    problems = []
    for key, record in sorted(job.attempts.items()):
        name = "%06d.l%d.p%02d.a%02d" % key
        kind, text, _ = job.real_context(key)
        second = stored_second(record)
        if second and second.get("context") != kind:
            problems.append({"attempt": name, "problem": "context", "stored": second.get("context"), "rebuilt": kind})
        if "content" not in record["verification"]["checks"]:
            continue
        try:
            disposition, reasons, evidence = content("risk-v3", job, record, kind, text)
        except Unavailable:
            problems.append({"attempt": name, "problem": "no-second-reading"})
            continue
        stored = record["verification"]
        if (disposition, sorted(reasons)) != (stored["disposition"], sorted(stored["reasons"])):
            problems.append({"attempt": name, "problem": "verdict", "stored": [stored["disposition"], stored["reasons"]],
                             "replayed": [disposition, reasons]})
        if rows(evidence["differences"]) != rows(stored["checks"]["content"]["differences"]) or (
                evidence["second"] and rows(evidence["second"]["differences"]) != rows(second.get("differences", []))):
            problems.append({"attempt": name, "problem": "differences"})
    return problems


def simulate(job, verifier):
    """n5's attempt loop over the retained attempts with another content verifier."""
    passages, verdicts, checkpoints = {}, {}, {}
    for segment in job.segments:
        index, level, notes, status = segment["index"], 0, set(), None
        while status is None:
            layout = job.layout(index, level)
            chosen, picked, exhausted, relayout = [], [], [], False
            try:
                for piece, span in enumerate(layout["pieces"]):
                    history, passed = [], None
                    while passed is None:
                        if history and history[-1][0] == "review":
                            exhausted.append(piece)
                            break
                        if level < presentation.MAX_LEVEL and history and "over-cap" in history[-1][1]:
                            relayout = True
                            break
                        if policies.route(job.policy, span["content_class"], len(history), 0) is None:
                            exhausted.append(piece)
                            break
                        key = (index, level, piece, len(history))
                        if key not in job.attempts:
                            raise Unavailable("attempt %06d.l%d.p%02d.a%02d was never rendered" % key)
                        kind, text, audio = job.context(index, level, piece, chosen,
                                                        checkpoints.get(index - 1) if index else None)
                        record = job.attempts[key]
                        real = job.real_context(key)
                        disposition, reasons, _ = content(verifier, job, record, kind, text)
                        if "content" in record["verification"]["checks"] and (kind, audio) != (real[0], real[2]):
                            notes.add("context-differs")
                        verdicts[key] = [disposition, sorted(reasons)]
                        history.append((disposition, reasons))
                        if disposition == "accept":
                            passed = key
                    if relayout:
                        break
                    if passed is not None:
                        chosen.append(job.attempts[passed])
                        picked.append(passed)
            except Unavailable as missing:
                status, notes = "undetermined", notes | {str(missing)}
                break
            if relayout:
                level += 1
                continue
            status = "review" if exhausted else "accept"
            if status == "accept":
                checkpoints[index] = checkpoint(job, index, level, layout, picked)
        evidence = "undetermined" if status == "undetermined" else "screened" if "context-differs" in notes else "complete"
        passages[index] = {"status": status, "level": level, "evidence": evidence, "notes": sorted(notes),
                           "accepted_attempts": ["%06d.l%d.p%02d.a%02d" % key for key in picked]
                           if status == "accept" else []}
    return passages, verdicts


def checkpoint(job, index, level, layout, picked):
    """The checkpoint the loop would write; the real one when the same attempts were chosen, so contexts compare
    equal to the real run's."""
    real = job.checkpoints.get(index)
    if real is not None and real["layout"]["level"] == level and [
            (row["piece"], row["attempt"]) for row in real["pieces"]] == [(key[2], key[3]) for key in picked]:
        return real
    return {"layout": layout, "audio_sha256": "counterfactual:" + ",".join(
        job.attempts[key]["audio_sha256"] for key in picked)}


def loop_fidelity(job, passages):
    """Problems found comparing the risk-v3 loop over retained attempts with the real run's passages."""
    problems = []
    for index, passage in passages.items():
        real = job.checkpoints.get(index)
        expected = (("accept", real["layout"]["level"], ["%06d.l%d.p%02d.a%02d" % (
            index, real["layout"]["level"], row["piece"], row["attempt"]) for row in real["pieces"]])
                    if real is not None else ("review", None, []) if index in job.reviews else ("undetermined", None, []))
        found = (passage["status"], passage["level"] if real is not None else None, passage["accepted_attempts"])
        if found != expected or passage["evidence"] != ("complete" if expected[0] != "undetermined" else "undetermined"):
            problems.append({"passage": index, "problem": "loop", "real": expected, "replayed": found})
    return problems


def replay(job, verifiers=("risk-v3c",)):
    report = {"attempts": len(job.attempts), "passages": len(job.segments),
              "accepted": sorted(job.checkpoints), "in_review": sorted(job.reviews), "fidelity": fidelity(job),
              "verifiers": {}}
    if report["fidelity"]:
        return report
    for name in ("risk-v3", *verifiers):
        passages, verdicts = simulate(job, name)
        if name == "risk-v3":
            report["fidelity"] = loop_fidelity(job, passages)
            if report["fidelity"]:
                return report
        report["verifiers"][name] = {
            "passages": passages,
            "attempt_dispositions": {d: sum(1 for v in verdicts.values() if v[0] == d)
                                     for d in ("accept", "reject", "review")},
            "review_now_accepted": sorted(i for i in job.reviews if passages[i]["status"] == "accept"),
            "accepted_now_not_accepted": sorted(i for i in job.checkpoints if passages[i]["status"] != "accept"),
            "verdicts": {"%06d.l%d.p%02d.a%02d" % key: value for key, value in sorted(verdicts.items())}}
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--job", required=True, help="the job's directory (read only)")
    parser.add_argument("--plan", required=True, help="the job's plan.json")
    parser.add_argument("--out", required=True, help="where to write the JSON report")
    args = parser.parse_args(argv)
    report = replay(Job(args.job, read(args.plan)))
    Path(args.out).write_text(json.dumps(report, indent=1, ensure_ascii=False), encoding="utf-8")
    if report["fidelity"]:
        raise SystemExit("risk-v3 replay is not faithful: %d problems; no counterfactual" % len(report["fidelity"]))


if __name__ == "__main__":
    main()

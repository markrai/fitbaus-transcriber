from dataclasses import asdict, dataclass
from enum import Enum
import json
import re

from .background import PreparedSpec
from .contract import AudioIdentity, MAX_WINDOW_MS
from .jobs import JobSpec, MAX_RESULT_BYTES
from .notation_window import BOUNDARY_POLICY, MAX_BOOK_MS, WindowEvidence, digest
from .stem.explicit_notation import NAMED_SYMBOL_RULE, NOTATION_VERSION
from .stem.notation_latex import LATEX_VERSION
from .stem.notation_narration import NARRATION_NOTATION_VERSION, recognize_window
from .visual_delivery import canonical

POLICY = "fitbaus.stem-relevance/v1"
RECOGNITION_POLICY = (NOTATION_VERSION, LATEX_VERSION, NARRATION_NOTATION_VERSION, BOUNDARY_POLICY)
MAX_OBSERVATIONS = 2 * (MAX_BOOK_MS // MAX_WINDOW_MS)
HIGH_EXPRESSIONS = 8
HIGH_WINDOWS = 3
HIGH_STRONG_WINDOWS = 2
LOW_COVERAGE_PERCENT = 80
LOW_QUARTER_PERCENT = 60
LOW_WEAK_LIMIT = 2
LOW_MIN_WINDOWS = 3
LOW_MIN_WORDS = 600
LOW_SPEECH_PERCENT = 50
LOW_WORDS_PER_MINUTE = 50
_DIGEST = re.compile(r"[0-9a-f]{64}")
_WORD = re.compile(r"[^\W\d_]+(?:['’][^\W\d_]+)*", re.UNICODE)


class Relevance(str, Enum):
    HIGH = "high"
    UNCERTAIN = "uncertain"
    VERY_LOW = "very_low"


@dataclass(frozen=True, slots=True)
class BookScope:
    identity: AudioIdentity
    profile: str
    duration_ms: int
    parent_id: str | None = None
    policy: str = POLICY
    recognition_policy: tuple[str, ...] = RECOGNITION_POLICY

    def __post_init__(self):
        if type(self.identity) is not AudioIdentity:
            raise ValueError("Invalid relevance identity")
        if type(self.duration_ms) is not int or not 0 < self.duration_ms <= MAX_BOOK_MS:
            raise ValueError("Invalid relevance duration")
        JobSpec(self.identity, 0, min(MAX_WINDOW_MS, self.duration_ms), self.profile)
        if self.parent_id is not None and (not isinstance(self.parent_id, str)
                                           or not _DIGEST.fullmatch(self.parent_id)):
            raise ValueError("Invalid relevance parent")
        if self.policy != POLICY or self.recognition_policy != RECOGNITION_POLICY:
            raise ValueError("Unsupported relevance policy")

    @classmethod
    def from_evidence(cls, evidence):
        spec = evidence.current.spec
        return cls(spec.identity, spec.profile, evidence.duration_ms,
                   spec.parent_id if isinstance(spec, PreparedSpec) else None)


@dataclass(frozen=True, slots=True)
class WindowObservation:
    scope: BookScope
    start_ms: int
    end_ms: int
    window_sha256: str
    context_sha256: str
    boundary_complete: bool
    strong_count: int
    weak_count: int
    withheld_count: int
    spoken_words: int
    spoken_ms: int

    def __post_init__(self):
        if type(self.scope) is not BookScope:
            raise ValueError("Invalid relevance scope")
        if (type(self.start_ms) is not int or type(self.end_ms) is not int
                or not 0 <= self.start_ms < self.scope.duration_ms
                or self.start_ms % MAX_WINDOW_MS
                or self.end_ms != min(self.start_ms + MAX_WINDOW_MS, self.scope.duration_ms)):
            raise ValueError("Relevance requires canonical book windows")
        for value in (self.window_sha256, self.context_sha256):
            if not isinstance(value, str) or not _DIGEST.fullmatch(value):
                raise ValueError("Invalid relevance digest")
        if type(self.boundary_complete) is not bool:
            raise ValueError("Invalid relevance boundary")
        for count in (self.strong_count, self.weak_count, self.withheld_count, self.spoken_words):
            if type(count) is not int or not 0 <= count <= MAX_RESULT_BYTES:
                raise ValueError("Invalid relevance count")
        if (type(self.spoken_ms) is not int or not 0 <= self.spoken_ms <= self.end_ms - self.start_ms
                or self.strong_count + self.weak_count + self.withheld_count > MAX_RESULT_BYTES
                or (self.spoken_ms == 0 and (self.spoken_words or self.strong_count
                                             or self.weak_count or self.withheld_count))
                or (self.boundary_complete and self.withheld_count)):
            raise ValueError("Invalid relevance evidence")

    @property
    def has_math(self):
        return self.strong_count + self.weak_count > 0

    @property
    def negative_eligible(self):
        duration = self.end_ms - self.start_ms
        return (self.boundary_complete and self.withheld_count == 0
                and self.spoken_ms * 100 >= duration * LOW_SPEECH_PERCENT
                and self.spoken_words * 60000 >= duration * LOW_WORDS_PER_MINUTE)


def observation_context(evidence: WindowEvidence):
    if type(evidence) is not WindowEvidence:
        raise ValueError("Expected validated notation evidence")
    scope = BookScope.from_evidence(evidence)
    current = evidence.current.window
    if (current.start_ms % MAX_WINDOW_MS
            or current.end_ms != min(current.start_ms + MAX_WINDOW_MS, scope.duration_ms)):
        raise ValueError("Relevance requires canonical book windows")
    for neighbor in (evidence.preceding, evidence.following):
        if neighbor is not None:
            parent = neighbor.spec.parent_id if isinstance(neighbor.spec, PreparedSpec) else None
            if parent != scope.parent_id:
                raise ValueError("Relevance neighbor belongs to a different transcript cohort")
    preceding = WindowEvidence.neighbor_binding(evidence.preceding, current.start_ms == 0)
    following = WindowEvidence.neighbor_binding(evidence.following, current.end_ms == scope.duration_ms)
    boundary_complete = preceding["state"] != "missing" and following["state"] != "missing"
    return (scope, current.start_ms, current.end_ms, evidence.current.sha256,
            digest(canonical({"preceding": preceding, "following": following})), boundary_complete)


def matches_context(observation, evidence):
    return (observation.scope, observation.start_ms, observation.end_ms,
            observation.window_sha256, observation.context_sha256,
            observation.boundary_complete) == observation_context(evidence)


def observe_matches(evidence, matches):
    context = observation_context(evidence)
    current = evidence.current.window
    strong = weak = withheld = 0
    for match in matches:
        if evidence.uncertain_edge(match):
            withheld += 1
        elif match.rule == NAMED_SYMBOL_RULE:
            weak += 1
        elif match.rule in ("literal_expression", "mass_energy_recitation"):
            strong += 1
        else:
            raise ValueError("Unsupported relevance recognition rule")
    return WindowObservation(
        *context, strong, weak, withheld,
        sum(sum(1 for _ in _WORD.finditer(cue.text)) for cue in current.cues),
        sum(cue.end_ms - cue.start_ms for cue in current.cues),
    )


def observe_window(evidence: WindowEvidence) -> WindowObservation:
    observation_context(evidence)
    result = recognize_window(evidence.current.window,
                              evidence.following.window if evidence.following else None,
                              evidence.preceding.window if evidence.preceding else None)
    return observe_matches(evidence, result.matches)


MAX_OBSERVATION_BYTES = 4096


def encode_observation(observation):
    if type(observation) is not WindowObservation:
        raise ValueError("Invalid relevance observation")
    raw = canonical(asdict(observation))
    if len(raw) > MAX_OBSERVATION_BYTES:
        raise ValueError("Relevance observation exceeds budget")
    return raw


def decode_observation(raw):
    if not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_OBSERVATION_BYTES:
        raise ValueError("Invalid relevance observation size")
    value = json.loads(raw)
    scope = value.pop("scope")
    scope["identity"] = AudioIdentity(**scope["identity"])
    scope["recognition_policy"] = tuple(scope["recognition_policy"])
    row = WindowObservation(BookScope(**scope), **value)
    if encode_observation(row) != raw:
        raise ValueError("Noncanonical relevance observation")
    return row


@dataclass(frozen=True, slots=True)
class BookRelevance:
    scope: BookScope
    classification: Relevance
    observed_windows: int
    observed_ms: int
    negative_eligible_ms: int
    strong_count: int
    weak_count: int
    withheld_count: int
    math_windows: int
    strong_windows: int
    conflicting_windows: int
    quarter_coverage_ms: tuple[int, ...]
    negative_words: int


def classify(scope: BookScope, observations, *, english_confirmed=False) -> BookRelevance:
    if type(scope) is not BookScope or type(english_confirmed) is not bool:
        raise ValueError("Invalid relevance classification context")
    by_start = {}
    conflicts = set()
    for index, observation in enumerate(observations):
        if index >= MAX_OBSERVATIONS:
            raise ValueError("Relevance observation budget exceeded")
        if type(observation) is not WindowObservation or observation.scope != scope:
            raise ValueError("Mixed relevance scope")
        start = observation.start_ms
        if start in by_start and by_start[start] != observation:
            conflicts.add(start)
        else:
            by_start[start] = observation
    rows = tuple(row for start, row in sorted(by_start.items()) if start not in conflicts)
    negative = tuple(row for row in rows if row.negative_eligible)
    observed_ms = sum(row.end_ms - row.start_ms for row in rows)
    negative_ms = sum(row.end_ms - row.start_ms for row in negative)
    strong = sum(row.strong_count for row in rows)
    weak = sum(row.weak_count for row in rows)
    withheld = sum(row.withheld_count for row in rows)
    math_windows = sum(row.has_math for row in rows)
    strong_windows = sum(row.strong_count > 0 for row in rows)
    negative_words = sum(row.spoken_words for row in negative)
    boundaries = tuple(scope.duration_ms * i // 4 for i in range(5))
    quarters = tuple(sum(max(0, min(row.end_ms, end) - max(row.start_ms, start))
                         for row in negative)
                     for start, end in zip(boundaries, boundaries[1:]))
    classification = Relevance.UNCERTAIN
    if (strong + weak >= HIGH_EXPRESSIONS and math_windows >= HIGH_WINDOWS
            and strong_windows >= HIGH_STRONG_WINDOWS):
        classification = Relevance.HIGH
    elif (english_confirmed and not conflicts and not strong and not withheld and weak <= LOW_WEAK_LIMIT
          and len(negative) >= LOW_MIN_WINDOWS and negative_words >= LOW_MIN_WORDS
          and negative_ms * 100 >= scope.duration_ms * LOW_COVERAGE_PERCENT
          and all(covered * 100 >= (end - start) * LOW_QUARTER_PERCENT
                  for covered, start, end in zip(quarters, boundaries, boundaries[1:]))):
        classification = Relevance.VERY_LOW
    return BookRelevance(scope, classification, len(rows), observed_ms, negative_ms,
                         strong, weak, withheld, math_windows, strong_windows, len(conflicts),
                         quarters, negative_words)

"""Offline failure-sensitive repair recommendations; no acceptance, synthesis or job mutations."""
NAME = "repair-routing-v1"
PHYSICAL = {"token-limit", "over-cap", "duration-long"}
CONTENT = {"word-wrong", "number-wrong", "words-missing", "words-added", "words-repeated", "word-ending"}
UNCERTAIN = {"readings-disagree", "name-uncertain", "reference-mark-missing", "unscorable"}
QUALITY = {"duration-short", "silence"}


def recommend(*, accepted, reasons, presentation_risks=(), retained_candidates=0,
              attempts_used=0, attempt_budget=2, independent_defect=False):
    """A deterministic next-action suggestion, not a verdict or authorization."""
    if type(attempts_used) is not int or type(attempt_budget) is not int or type(retained_candidates) is not int:
        raise ValueError("Budgets and candidate counts must be integers")
    if min(attempts_used, attempt_budget, retained_candidates) < 0:
        raise ValueError("Negative counts are not allowed")
    reasons = set(reasons)
    def result(action, rationale):
        return {"identity": NAME, "action": action, "rationale": rationale,
                "remaining_attempt_budget": max(0, attempt_budget - attempts_used),
                "acceptance_authorized": False}
    if accepted:
        return result("preserve-accepted", "Do not regenerate inherited or accepted audio")
    if retained_candidates:
        return result("adjudicate-retained", "Evaluate retained audio before paying for synthesis")
    if presentation_risks:
        return result("review-presentation", "Resolve source representation before synthesis")
    if reasons - (PHYSICAL | CONTENT | UNCERTAIN | QUALITY) or not reasons:
        return result("hold-unclassified", "No qualified repair rule for this evidence")
    if attempts_used >= attempt_budget:
        return result("hold-budget", "Bounded retry budget exhausted")
    if reasons & PHYSICAL:
        return result("resegment-candidate", "Replan the overlong or token-limited piece")
    if reasons & UNCERTAIN or (reasons & CONTENT and not independent_defect):
        return result("request-acoustic-evidence", "Transcript disagreement is not a confirmed audio defect")
    if reasons & (CONTENT | QUALITY):
        return result("regenerate-candidate", "Repair confirmed content or measurable audio quality failure")
    return result("hold-unclassified", "No qualified repair rule")

"""Trusted batch policy for semantic warnings. Safety gates stay separate."""

DEFAULTS = {
    "behavioral_risk": "advisory",
    "operational_concern": "advisory",
    "dependencies": "info",
    "ambiguous_grouping": "review_required",
    "generated_files": "review_required",
    "partial_staging": "review_required",
}
LEVELS = ("info", "advisory", "review_required")


def severity(category, policy):
    if category == "sensitive_content":
        return "REVIEW_REQUIRED"
    return policy.get(category, DEFAULTS.get(category, "review_required")).upper()

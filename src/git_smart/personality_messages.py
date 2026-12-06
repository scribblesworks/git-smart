"""Curated Agent 86 lines, keyed by confirmed presentation events."""

MESSAGES = {
    "automatic_start": (
        "Agent 86 reporting for duty.",
        "CONTROL has opened a case file.",
    ),
    "analysis_complete": (
        "CONTROL has identified the suspects.",
        "The Chief requested a full briefing.",
        "Agent 86 has arranged the evidence in a suspiciously neat pile.",
    ),
    "partial_stage": (
        "Surgical precision, Chief.",
        "A little undercover work in the index.",
    ),
    "stage_success": (
        "The evidence is in the file, Chief.",
        "CONTROL has secured the selected evidence.",
    ),
    "commit_success": (
        "And loving it.",
        "Another successful CONTROL operation.",
    ),
    "batch_success": (
        "And loving it.",
        "Mission accomplished, Chief.",
        "Would you believe… atomic commits?",
    ),
    "push_success": (
        "CONTROL confirms receipt.",
        "Headquarters has received the transmission.",
    ),
    "nothing": (
        "No eligible leads, Chief.",
        "Agent 86 can put the shoe phone back in its box.",
    ),
    "unrelated": (
        "KAOS detected in the working tree.",
        "The evidence appears to belong to separate case files.",
    ),
    "warning": (
        "This operation requires additional clearance.",
        "The Chief would like a word.",
    ),
    "sensitive": (
        "Activate the Cone of Silence.",
        "This intelligence requires special clearance.",
    ),
    "excluded": (
        "Those files are outside our jurisdiction.",
        "Leaving that operation to another agent.",
    ),
    "patch_failure": (
        "Missed it by that much.",
        "The Chief will want to see the patch.",
    ),
    "backend_failure": (
        "Sorry about that, Chief.",
        "The shoe phone appears to be out of range.",
    ),
    "push_failure": (
        "Sorry about that, Chief.",
        "The Chief has requested a transmission report.",
    ),
    "cancelled": (
        "Standing down.",
        "Mission postponed, Chief.",
    ),
}

"""Optional terminal remarks. Operational code only reports events to this layer."""

import json
import random
import re
from pathlib import Path

from .personality_messages import MESSAGES

ROOT = Path(__file__).resolve().parents[2]
MODES = ("classic", "agent86", "silent")
SOURCES = ("local", "hybrid", "ai")

OPENING = {"automatic_start", "analysis_complete"}
CAUTION = {"warning", "sensitive", "unrelated", "excluded"}

# Accept a deliberately narrow vocabulary for model text. A safe analysis
# sentence cannot contain repository identifiers, instructions, or outcomes.
AI_REMARK = re.compile(
    r"(?:CONTROL|Agent 86|The Chief) is "
    r"(?:examining|reviewing|sorting|studying|checking|investigating|organizing|reading|considering) "
    r"(?:the )?(?:case files?|evidence|briefing|intelligence|paperwork|clues|reports?|suspects|leads)"
    r"(?: (?:very carefully|with a magnifying glass|using the shoe phone|again|in triplicate|for the Chief))?[.]"
)


class Personality:
    def __init__(self, mode="classic", source="local", *, terminal=False,
                 choose=random.choice, write=print, frequency="normal"):
        self.silent = mode == "silent"
        self.enabled = terminal and mode == "agent86"
        self.source = source
        self.frequency = frequency
        self.choose = choose
        self.write = write
        self.seen = set()
        self.slots = set()
        self.ai_remark = None

    def request(self, schema, instruction):
        """Add a nullable display field only when it can be used."""
        if (not self.enabled or self.source == "local" or self.frequency == "subtle"
                or "opening" in self.slots):
            return schema, instruction
        try:
            field = json.loads((ROOT / "schemas/personality.json").read_text())
            brief = (ROOT / "prompts/personality.md").read_text()
        except (OSError, ValueError):
            return schema, instruction
        # Strict providers require all keys. A null value represents omission
        # on the wire. The application also accepts missing or invalid values.
        schema = {**schema, "properties": {**schema["properties"], "personality": field},
                  "required": [*schema["required"], "personality"]}
        return schema, instruction.rstrip() + "\n\n" + brief.strip()

    def separate(self, response):
        """Strip display data before operational validation or serialization."""
        self.ai_remark = None
        if not isinstance(response, dict) or "personality" not in response:
            return response
        display = response["personality"]
        if self.enabled and self.source != "local" and isinstance(display, dict):
            message = display.get("message")
            if (display.get("event") == "analysis_complete" and isinstance(message, str)
                    and len(message) <= 88 and message.isascii() and AI_REMARK.fullmatch(message)):
                self.ai_remark = message
        return {key: value for key, value in response.items() if key != "personality"}

    def remark(self, event):
        if not self.enabled:
            return
        slot = "opening" if event in OPENING else "caution" if event in CAUTION else "result"
        if self.frequency == "subtle" and slot == "opening":
            return
        if self.frequency == "frequent" and slot == "caution" and slot in self.slots:
            slot = "additional-caution"
        if slot in self.slots:
            return
        message = self.ai_remark if event == "analysis_complete" else None
        if not message and self.source != "ai":
            choices = tuple(text for text in MESSAGES.get(event, ()) if text not in self.seen)
            if choices:
                message = self.choose(choices)
        if message and message not in self.seen:
            self.slots.add(slot)
            self.seen.add(message)
            try:
                self.write(message, flush=True)
            except (OSError, UnicodeError):
                pass

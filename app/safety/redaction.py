"""PHI redaction before any external LLM call (docs/GUARDRAILS_AND_SAFETY.md §3).

Structured identifiers are found with regexes; names and places with Presidio (spaCy small model)
plus the names we already know (e.g. patients.display_name). Each value gets a stable token
like [PERSON_1] for the whole call, and the map lets us restore the LLM's output inside our system.
Clinical facts (age, sex, symptoms, vitals, meds, durations like "2 days ago") are kept.
"""

import logging
import re
from functools import lru_cache

# Presidio logs a warning per non-English recognizer at startup; we only use English
logging.getLogger("presidio-analyzer").setLevel(logging.ERROR)

# Order matters: earlier labels win when spans overlap at the same start.
_PATTERNS: list[tuple[str, re.Pattern]] = [
    ("EMAIL", re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")),
    ("ID", re.compile(r"\b\d{3}-\d{2}-\d{4}\b")),  # SSN
    ("ID", re.compile(r"\b(?:MRN|mrn|Mrn)[:#\s]*[A-Za-z0-9-]{4,}\b")),
    ("ID", re.compile(r"\bpt_[A-Za-z0-9]+\b")),  # our patient ids
    ("DATE", re.compile(r"\b\d{4}-\d{2}-\d{2}\b")),
    ("DATE", re.compile(r"\b\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}\b")),
    (
        "DATE",
        re.compile(
            r"\b(?:\d{1,2}(?:st|nd|rd|th)?\s+)?(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)"
            r"[a-z]*\.?\s+(?:\d{1,2}(?:st|nd|rd|th)?,?\s+)?\d{4}\b"
        ),
    ),
    (
        "PHONE",
        re.compile(
            r"(?<![\w/.])\+?(?:\d{1,3}[\s.-])?(?:\(\d{2,4}\)\s?)?\d{3,4}[\s.-]\d{3,4}(?:[\s.-]\d{2,4})?(?![\w/])"
        ),
    ),
    (
        "ADDRESS",
        re.compile(
            r"\b\d{1,5}\s+(?:[A-Z][a-z]+\s){1,3}"
            r"(?:Street|St|Avenue|Ave|Road|Rd|Lane|Ln|Drive|Dr|Boulevard|Blvd|Way|Court|Ct)\b\.?"
        ),
    ),
    # shortcut: any standalone 5-digit number is treated as a ZIP; refine if it eats clinical numbers
    ("ZIP", re.compile(r"\b\d{5}(?:-\d{4})?\b")),
]

_NER_LABELS = {"PERSON": "PERSON", "LOCATION": "LOC"}


@lru_cache
def _analyzer():
    from presidio_analyzer import AnalyzerEngine
    from presidio_analyzer.nlp_engine import NlpEngineProvider

    nlp = NlpEngineProvider(
        nlp_configuration={
            "nlp_engine_name": "spacy",
            "models": [{"lang_code": "en", "model_name": "en_core_web_sm"}],
        }
    ).create_engine()
    return AnalyzerEngine(nlp_engine=nlp, supported_languages=["en"])


class Redactor:
    """One instance per LLM call, shared by all messages so the same value gets the same token."""

    def __init__(self, known_names: list[str] | tuple[str, ...] = (), use_ner: bool = True):
        self.use_ner = use_ner
        self.to_token: dict[str, str] = {}
        self.to_value: dict[str, str] = {}
        self._counts: dict[str, int] = {}
        # full names first, then their parts ("Jane Doe", "Jane", "Doe")
        parts = {p for n in known_names for p in n.split() if len(p) > 1}
        self._names = sorted(
            {n.strip() for n in known_names if n.strip()} | parts, key=len, reverse=True
        )

    def _token(self, label: str, value: str) -> str:
        key = value.lower() if label == "PERSON" else value
        if key not in self.to_token:
            self._counts[label] = self._counts.get(label, 0) + 1
            token = f"[{label}_{self._counts[label]}]"
            self.to_token[key] = token
            self.to_value[token] = value
        return self.to_token[key]

    def _spans(self, text: str) -> list[tuple[int, int, str]]:
        spans = [(m.start(), m.end(), label) for label, rx in _PATTERNS for m in rx.finditer(text)]
        for name in self._names:
            spans += [
                (m.start(), m.end(), "PERSON")
                for m in re.finditer(rf"\b{re.escape(name)}\b", text, re.IGNORECASE)
            ]
        if self.use_ner:
            # spaCy tags "JSON" in our own node instructions as a PERSON
            hits = _analyzer().analyze(
                text, entities=list(_NER_LABELS), language="en", allow_list=["JSON"]
            )
            for r in hits:
                if r.score >= 0.5:
                    spans.append((r.start, r.end, _NER_LABELS[r.entity_type]))
        # keep the earliest, then longest span; drop anything overlapping it
        spans.sort(key=lambda s: (s[0], -(s[1] - s[0])))
        kept, last_end = [], -1
        for start, end, label in spans:
            if start >= last_end:
                kept.append((start, end, label))
                last_end = end
        return kept

    def redact(self, text: str) -> str:
        if not text:
            return text
        out, pos = [], 0
        for start, end, label in self._spans(text):
            out += [text[pos:start], self._token(label, text[start:end])]
            pos = end
        return "".join(out) + text[pos:]

    def restore(self, text: str) -> str:
        if not self.to_value:
            return text
        return re.sub(r"\[[A-Z]+_\d+\]", lambda m: self.to_value.get(m.group(0), m.group(0)), text)

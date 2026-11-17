"""Conservative provenance: exact answer excerpt and an exact quote from a fetched source."""
from pydantic import BaseModel, ConfigDict, Field


class GarantReference(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=6000)
    topic: int
    source_quote: str = Field(min_length=1, max_length=6000)


def validate_references(text, references, report):
    sources = {s["topic"]: s for s in (report or {}).get("sources", []) if s.get("text")}
    result = []
    occupied = []
    for reference in references:
        ref = reference.model_dump() if isinstance(reference, GarantReference) else reference
        excerpt = ref.get("text", "")
        quote = ref.get("source_quote", "")
        source = sources.get(ref.get("topic"))
        if not source or not excerpt.strip() or not quote.strip():
            continue
        if text.count(excerpt) != 1 or quote not in source["text"]:
            continue
        start = text.index(excerpt)
        end = start + len(excerpt)
        if any(start < b and end > a for a, b in occupied):
            continue
        occupied.append((start, end))
        result.append({"text": excerpt, "topic": ref["topic"], "source_quote": quote})
    return result

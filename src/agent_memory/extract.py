"""Fact extraction from conversation text (`extract` command).

Saving a whole chat transcript makes recall noisy, so ``extract``
pulls out short standalone facts ("the user lives in Colombo") and
saves each one as its own note, tagged ``extracted`` and carrying
``source`` / ``extract_method`` fields so the provenance stays
visible. ``--dry-run`` previews the facts without saving anything.

Two extraction methods, no API key either way:

- Ollama (preferred when reachable): a local model at
  ``AGENT_MEMORY_OLLAMA_URL`` (default ``http://127.0.0.1:11434``),
  model ``AGENT_MEMORY_OLLAMA_MODEL`` (default ``llama3.2``). The
  conversation never leaves the machine. Only the standard library
  HTTP client is used, so the core stays dependency-free.
- Rules (fallback): a small heuristic that keeps declarative
  sentences with fact-like cues (``I live``, ``we decided``,
  ``prefer``, ``always`` and friends) and drops questions, greetings
  and filler. It is honest about being a heuristic: it can keep a
  sentence that is not a durable fact and miss one that is, which is
  exactly what ``--dry-run`` is for.

When Ollama is unreachable the rules run instead and the result says
so (``method`` is ``"rules"``); pass ``fallback=False`` (CLI
``--no-fallback``) to fail instead, or ``use_ollama=False`` (CLI
``--rules``) to skip Ollama entirely. Tests and other tools can
inject any callable taking the conversation text and returning a
list of fact strings or ``{"text": ..., "tags": [...]}`` dicts; no
model or network is touched then.
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request

DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434"
DEFAULT_OLLAMA_MODEL = "llama3.2"
URL_ENV = "AGENT_MEMORY_OLLAMA_URL"
MODEL_ENV = "AGENT_MEMORY_OLLAMA_MODEL"
MAX_FACTS = 20

_PROMPT = """Extract durable facts from the conversation below.
Return ONLY JSON in this shape:
{"facts": [{"text": "one standalone fact", "tags": ["topic"]}]}
Rules:
- Each fact must stand alone without the conversation (name who or what it is about).
- Keep preferences, decisions, names, places, roles, plans and constraints.
- Skip greetings, questions, small talk and anything temporary.
- At most MAX_FACTS_PLACEHOLDER facts. If there are none, return {"facts": []}.

Conversation:
"""


class ExtractionUnavailable(RuntimeError):
    """Raised when Ollama extraction is required but cannot run."""


def ollama_url() -> str:
    return os.environ.get(URL_ENV, "").strip() or DEFAULT_OLLAMA_URL


def ollama_model() -> str:
    return os.environ.get(MODEL_ENV, "").strip() or DEFAULT_OLLAMA_MODEL


def _clean_facts(raw) -> list:
    """Normalize extractor output to deduped [{"text", "tags"}] dicts."""
    facts: list = []
    seen = set()
    for item in raw or []:
        if isinstance(item, dict):
            text = str(item.get("text") or "").strip()
            tags = item.get("tags") or []
        else:
            text = str(item or "").strip()
            tags = []
        text = re.sub(r"\s+", " ", text).strip(" -*")
        key = text.lower()
        if len(text) < 8 or key in seen:
            continue
        seen.add(key)
        clean_tags = []
        for raw_tag in tags if isinstance(tags, list) else [tags]:
            tag = re.sub(r"[^a-z0-9_-]+", "-", str(raw_tag).strip().lower()).strip("-")
            if tag and tag not in clean_tags:
                clean_tags.append(tag)
        facts.append({"text": text, "tags": clean_tags[:5]})
        if len(facts) >= MAX_FACTS:
            break
    return facts


def _parse_model_reply(reply: str) -> list:
    """Pull the facts list out of a model reply, tolerating stray prose."""
    text = (reply or "").strip()
    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        try:
            data = json.loads(text[start : end + 1])
        except ValueError:
            data = None
        if isinstance(data, dict) and isinstance(data.get("facts"), list):
            return _clean_facts(data["facts"])
        if isinstance(data, list):
            return _clean_facts(data)
    # Last resort: one fact per non-empty line, bullets stripped.
    lines = [line for line in text.splitlines() if line.strip()]
    return _clean_facts(lines)


def ollama_facts(
    text: str, *, url: str | None = None, model: str | None = None, timeout: float = 60.0
) -> list:
    """Extract facts with a local Ollama model. Raises ExtractionUnavailable."""
    base = (url or ollama_url()).rstrip("/")
    name = model or ollama_model()
    payload = json.dumps(
        {
            "model": name,
            "prompt": _PROMPT.replace("MAX_FACTS_PLACEHOLDER", str(MAX_FACTS)) + text,
            "stream": False,
            "format": "json",
        }
    ).encode("utf-8")
    request = urllib.request.Request(
        base + "/api/generate",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            data = json.loads(response.read().decode("utf-8"))
    except (OSError, ValueError) as exc:
        raise ExtractionUnavailable(
            f"Ollama extraction unavailable at {base} (model {name!r}): {exc}. "
            "Start Ollama and pull the model, set AGENT_MEMORY_OLLAMA_URL / "
            "AGENT_MEMORY_OLLAMA_MODEL, or use --rules."
        ) from exc
    reply = data.get("response") if isinstance(data, dict) else None
    if not isinstance(reply, str):
        raise ExtractionUnavailable(f"Ollama at {base} returned no usable response")
    return _parse_model_reply(reply)


_CUES = re.compile(
    r"\b(i|we|my|our|user|team|project)\b[^.?!]*\b"
    r"(live|lives|work|works|use|uses|using|prefer|prefers|like|likes|love|hate|"
    r"decided|decision|chose|chosen|always|never|must|need|needs|plan|plans|"
    r"moved|based|from|name is|called|is|are|was|were|has|have|will)\b",
    re.IGNORECASE,
)
_SKIP = re.compile(
    r"^(hi|hello|hey|thanks|thank you|ok|okay|sure|yes|no|please|can you|could you|"
    r"what|when|where|why|how|who|do you|does|did|is it|are you)\b",
    re.IGNORECASE,
)
_SPEAKER = re.compile(r"^(user|assistant|human|ai|system)\s*:\s*", re.IGNORECASE)


def rule_facts(text: str) -> list:
    """Heuristic extraction: declarative sentences with fact-like cues."""
    facts: list = []
    for raw_line in (text or "").splitlines():
        line = _SPEAKER.sub("", raw_line.strip())
        if not line:
            continue
        for raw_sentence in re.split(r"(?<=[.!?])\s+", line):
            sentence = raw_sentence.strip()
            if len(sentence) < 15 or len(sentence) > 300:
                continue
            if sentence.endswith("?") or _SKIP.match(sentence):
                continue
            if not _CUES.search(sentence):
                continue
            facts.append({"text": sentence.rstrip("."), "tags": []})
    return _clean_facts(facts)


def extract_facts(
    text: str,
    *,
    extractor=None,
    use_ollama: bool = True,
    fallback: bool = True,
    url: str | None = None,
    model: str | None = None,
    timeout: float = 60.0,
) -> dict:
    """Extract facts from `text`.

    Returns ``{"method": "ollama"|"rules"|"custom", "model": name or
    None, "facts": [{"text", "tags"}, ...]}``. With an injected
    `extractor` callable that callable is used and nothing else.
    Otherwise Ollama is tried first (unless `use_ollama` is False);
    when it is unreachable the rule heuristic runs, unless
    `fallback` is False, which raises ExtractionUnavailable instead.
    Raises ValueError on empty text.
    """
    if not (text or "").strip():
        raise ValueError("nothing to extract from: text is empty")
    if extractor is not None:
        return {"method": "custom", "model": None, "facts": _clean_facts(extractor(text))}
    if use_ollama:
        try:
            facts = ollama_facts(text, url=url, model=model, timeout=timeout)
            return {"method": "ollama", "model": model or ollama_model(), "facts": facts}
        except ExtractionUnavailable:
            if not fallback:
                raise
    return {"method": "rules", "model": None, "facts": rule_facts(text)}

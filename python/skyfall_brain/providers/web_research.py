"""Inspiration and facts from the web, answered by Gemini with Google Search grounding.

Used when the user asks SkyFall to take ideas from the web and apply them in an app ("look up
how Japanese tea houses look and build one in Blender"): the answer is short, concrete notes a
builder can follow (shapes, proportions, colours, materials, layout), with the pages it used.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from google import genai
from google.genai import types

from skyfall_brain.providers.quota_ledger import QuotaLedger, shared_ledger

RESEARCH_TIMEOUT_S = 45.0
MAX_SOURCES = 6
SEARCH_KEY_PREFIX = "search:"
"""Grounded calls have their own quota (often none on free keys): a refusal there must not
mark the model itself as used up."""


@dataclass(slots=True)
class ResearchNotes:
    text: str
    model: str
    sources: list[dict[str, str]] = field(default_factory=list)
    queries: list[str] = field(default_factory=list)
    searched: bool = True
    """False when web search was unavailable and the notes come from the model's own knowledge."""


def research_prompt(question: str, purpose: str) -> str:
    use = f" It will be used to {purpose}." if purpose else ""
    return (
        "Search the web and answer for someone about to make this on their computer." + use + "\n"
        f"QUESTION: {question}\n\n"
        "Answer in 6 to 12 short lines of concrete, usable detail: for visual subjects the "
        "overall shape and proportions, the parts and how they connect, colours (with hex codes), "
        "materials and textures, lighting and composition, and the details that make it "
        "recognisable; for other subjects the facts and steps that matter. No introduction, no "
        "filler, no links in the text."
    )


def sources_of(response: Any) -> tuple[list[dict[str, str]], list[str]]:
    """(pages the answer used, the searches the model ran) from grounding metadata."""
    sources: list[dict[str, str]] = []
    queries: list[str] = []
    for cand in getattr(response, "candidates", None) or []:
        meta = getattr(cand, "grounding_metadata", None)
        if meta is None:
            continue
        queries.extend(str(q) for q in (getattr(meta, "web_search_queries", None) or []))
        for chunk in getattr(meta, "grounding_chunks", None) or []:
            web = getattr(chunk, "web", None)
            if web is None:
                continue
            title = str(getattr(web, "title", "") or "")
            uri = str(getattr(web, "uri", "") or "")
            if (title or uri) and all(s["title"] != title for s in sources):
                sources.append({"title": title, "uri": uri})
    return sources[:MAX_SOURCES], queries[:6]


async def research(
    client: genai.Client | None,
    models: Sequence[str],
    question: str,
    *,
    purpose: str = "",
    ledger: QuotaLedger | None = None,
    timeout_s: float = RESEARCH_TIMEOUT_S,
    prompt: str | None = None,
) -> ResearchNotes:
    """Grounded notes from the first model that answers. Raises RuntimeError when none does.
    `prompt` replaces the default notes prompt; it should start with "Search the web and answer"
    so the no-search fallback can reword it."""
    if client is None:
        raise RuntimeError("No model client for web research")
    book = ledger if ledger is not None else shared_ledger()
    config = types.GenerateContentConfig(
        temperature=0.3,
        tools=[types.Tool(google_search=types.GoogleSearch())],
    )
    errors: list[str] = []
    prompt = prompt or research_prompt(question, purpose)
    candidates = [m for m in dict.fromkeys(models) if m]
    for model in candidates:
        key = SEARCH_KEY_PREFIX + model
        if not book.available(key):
            continue
        response = await _ask(client, model, prompt, config, timeout_s, errors)
        if isinstance(response, Exception):
            book.record_error(key, str(response))
            continue
        text = (getattr(response, "text", None) or "").strip() if response is not None else ""
        if not text:
            continue
        book.record_ok(key)
        sources, queries = sources_of(response)
        return ResearchNotes(text=text[:3000], model=model, sources=sources, queries=queries)
    # No web search on this key right now: the model's own knowledge still gives usable notes.
    plain = types.GenerateContentConfig(temperature=0.3)
    for model in book.filter(candidates):
        response = await _ask(
            client, model, prompt.replace("Search the web and answer", "Answer"), plain, timeout_s, errors
        )
        if isinstance(response, Exception):
            book.record_error(model, str(response))
            continue
        text = (getattr(response, "text", None) or "").strip() if response is not None else ""
        if text:
            book.record_ok(model)
            return ResearchNotes(text=text[:3000], model=model, searched=False)
    raise RuntimeError("; ".join(errors) or "No model is available for web research")


async def _ask(
    client: genai.Client,
    model: str,
    prompt: str,
    config: types.GenerateContentConfig,
    timeout_s: float,
    errors: list[str],
) -> Any:
    """The response, None after a timeout or empty answer, or the API exception."""
    try:
        response = await asyncio.wait_for(
            client.aio.models.generate_content(model=model, contents=prompt, config=config),
            timeout=timeout_s,
        )
    except TimeoutError:
        errors.append(f"{model}: slower than {timeout_s:.0f} s")
        return None
    except Exception as exc:
        errors.append(f"{model}: {type(exc).__name__} {str(exc)[:80]}")
        return exc
    if not (getattr(response, "text", None) or "").strip():
        errors.append(f"{model}: empty answer")
    return response

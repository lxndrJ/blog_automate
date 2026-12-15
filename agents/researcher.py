# agents/researcher.py
# Agent 1: Recherche – primär über die native Web-Suche des LLM (Gemini
# Grounding, llm_client.chat(web_search=True)), ergänzt um die
# modellunabhängige Websuche (websearch.py) als Kontext-Material.
# Output: {"research": str, "sources": [str]}
import websearch

import llm_client

from config import RESEARCH_MODEL, RESEARCH_SYSTEM, RESEARCH_BRIEF, MAX_TOKENS


def _queries(topic: str, context: str) -> list[str]:
    """Suchanfragen aus Thema + Kontext ableiten (zuerst die besten nennen)."""
    queries = [topic]
    if context and context.strip():
        queries.append(f"{topic} {context.strip()}")
    queries.append(f"{topic} Fakten Geschichte")
    return queries[:3]


def run(topic: str, context: str) -> dict:
    bundle, search_sources = websearch.research_queries(_queries(topic, context))

    brief = RESEARCH_BRIEF.format(
        topic=topic, context=context, search_results=bundle,
    )

    research, grounded = llm_client.chat(
        model=RESEARCH_MODEL,
        system=RESEARCH_SYSTEM,
        messages=[{"role": "user", "content": brief}],
        max_tokens=MAX_TOKENS,
        web_search=True,
    )

    if not research:
        research = bundle  # Notfall: Rohmaterial weiterreichen

    sources: list[str] = []
    for url in grounded + search_sources:
        if url and url not in sources:
            sources.append(url)

    # Fallback: URLs im Freitext, falls beide Suchen nichts geliefert haben
    if not sources:
        sources = llm_client.extract_urls(research)

    return {"research": research, "sources": sources[:10]}
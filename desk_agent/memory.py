import json
import re
from collections import Counter
from math import log1p

from desk_agent.sessions.store import SessionStore

HAN = re.compile(r"[\u3400-\u9fff]+")
WORD = re.compile(r"[a-z0-9][a-z0-9_-]*")
STOP_WORDS = {"the", "an", "and", "from", "with", "use", "same", "to", "of", "is", "for"}


def _terms(text: str) -> set[str]:
    words = set(WORD.findall(text.lower())) - STOP_WORDS
    for match in HAN.findall(text):
        words.update(match[i : i + 2] for i in range(len(match) - 1))
    return words


class Memory:
    def __init__(self, store: SessionStore, session_id: str):
        self.store = store
        self.session_id = session_id

    async def save(self, fact: str) -> dict:
        fact = fact.strip()
        if not fact:
            return {"error": "Provide a reusable fact or preference."}
        self.store.remember(self.session_id, fact)
        return {"status": "saved"}

    def recall(self, query: str, limit: int = 3) -> list[dict]:
        terms = _terms(query)
        ranked = []
        for row in self.store.memory_rows(self.session_id):
            overlap = terms & _terms(row["content"])
            if overlap:
                ranked.append((len(overlap), row["id"], row))
        ranked.sort(key=lambda item: item[:2], reverse=True)
        return [
            {"source_session": row["session_id"], "fact": row["content"]}
            for _, _, row in ranked[:limit]
        ]

    async def search(self, query: str) -> dict:
        return {"matches": self.recall(query)}

    async def search_history(self, query: str) -> dict:
        terms = _terms(query)
        chunks = self.store.archive_chunks(self.session_id)
        candidates = []
        frequency = Counter()
        for chunk in chunks:
            overlap = terms & _terms(chunk["content"])
            if overlap:
                frequency.update(overlap)
                candidates.append((chunk, overlap))
        scores: dict[int, float] = {}
        excerpts: dict[int, str] = {}
        for chunk, overlap in candidates:
            score = sum(log1p(len(chunks) / frequency[term]) for term in sorted(overlap))
            if score > scores.get(chunk["id"], 0):
                scores[chunk["id"]] = score
                excerpts[chunk["id"]] = chunk["content"]
        matches = []
        for archive_id in sorted(scores, key=lambda item: (scores[item], item), reverse=True)[:3]:
            row = self.store.archive(archive_id)
            matches.append(
                {
                    "source_session": row["session_id"],
                    "matched_excerpt": excerpts[archive_id],
                    "summary": row["summary"][:1000],
                    "user_inputs": [entry[:240] for entry in json.loads(row["inputs"])[-2:]],
                }
            )
        return {"matches": matches}

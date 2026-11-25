import re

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

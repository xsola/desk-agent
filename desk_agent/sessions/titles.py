import asyncio

from desk_agent.contracts import Emit
from desk_agent.sessions.store import SessionStore


async def create_title(
    model,
    store: SessionStore,
    session_id: str,
    request: str,
    emit: Emit,
) -> None:
    try:
        async with asyncio.timeout(8):
            candidate = await model.complete(
                [
                    {
                        "role": "system",
                        "content": (
                            "Generate a plain, short session title in the user's language. "
                            "Return one line, without quotes or Markdown. Summarize the task."
                        ),
                    },
                    {"role": "user", "content": request[:2000]},
                ],
                max_tokens=60,
            )
    except Exception:
        # start_run has already persisted a title that can be shown by the picker.
        return
    title = " ".join(candidate.split())[:60]
    if title:
        store.save_title(session_id, title)
        emit("session.title", {"title": title})

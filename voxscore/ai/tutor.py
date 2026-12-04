"""
AI feature 1: the music theory tutor (its own Tutor page, /tutor/).

Order: clean -> screen for prompt injection -> Groq -> local model (if enabled) -> the
lesson's built-in answer. Always returns a dict and never raises:

    {"answer": str,            the direct answer, about 60 words at most
     "try": str,               one thing to sing or listen for ("" if none)
     "example": [midi, ...],   notes the page can play, one per beat ([] if none)
     "source": "groq" | "local" | "rules" | "refused",
     "model": str, "note": str}

The model is asked for JSON. If it sends plain text instead, that text is still used as the
answer (trimmed and with markdown markers removed), so a formatting slip never loses an answer.
"""

from .. import lessons, music
from . import groq_client, guardrails, local_llm, prompts


def recording_context(score):
    """What the tutor is told about one of the user's own scores (first part only)."""
    part = score.sung_part() if score else None
    if part is None:
        return None
    return {
        "title": guardrails.clean_text(score.title, 80),
        "key": score.key_name,
        "tempo": score.tempo_bpm,
        "notes": music.describe_notes(part.notes, flats=music.key_uses_flats(score.key_name)),
    }


def parse_reply(text):
    """A validated {"answer", "try", "example"} from a model reply, or None."""
    obj = guardrails.parse_json_object(text or "")
    if obj is None and text and "{" not in text:
        obj = {"answer": text}
    return guardrails.validate_tutor(obj)


def _refused(note):
    return {"answer": "", "try": "", "example": [], "source": "refused", "model": "", "note": note}


def answer(question, topic_slug="", score=None):
    lesson = lessons.get(topic_slug)
    cleaned = guardrails.clean_text(question)
    if not cleaned:
        return _refused("Type a question first.")
    reasons = guardrails.find_injection(cleaned)
    if reasons:
        return _refused("That looks like an attempt to give the tutor instructions ("
                        + ", ".join(reasons) + "), so it wasn't answered.")

    topic = lesson["title"] if topic_slug in lessons.BY_SLUG else ""
    chat = prompts.build_tutor_messages(cleaned, topic, recording_context(score))
    notes = []
    try:
        reply = groq_client.chat(chat, max_tokens=500)
        parsed = parse_reply(reply["text"])
        if parsed:
            return {**parsed, "source": "groq", "model": reply["model"], "note": ""}
        notes.append("Groq's answer could not be used.")
    except groq_client.GroqUnavailable as exc:
        notes.append(str(exc))

    if local_llm.is_enabled():
        try:
            parsed = parse_reply(local_llm.generate(chat))
            if parsed:
                return {**parsed, "source": "local", "model": local_llm.model_name(),
                        "note": " ".join(notes)}
        except local_llm.LocalModelUnavailable as exc:
            notes.append(str(exc))
        except Exception as exc:  # a generation error must not become a 500
            notes.append(f"Local model error: {exc.__class__.__name__}")

    return {"answer": lesson["fallback"], "try": "", "example": list(lesson["example"]),
            "source": "rules", "model": "",
            "note": "No AI model was available, so this is the lesson's built-in tip. "
                    + " ".join(notes)}

"""Fixed student-facing text the server writes itself, in English and Spanish.

The model answers in the language the student writes in (see the system
prompt). Everything the *server* composes around or instead of the model's
words, such as the "not found" reply, blocker messages and stale-proposal
errors, comes from this small, dependency-free catalog so a Spanish
conversation stays Spanish.

Choosing the language (:func:`choose_language`):

1. an explicit setting wins: the ``X-Chat-Language`` request header, which the
   UI fills from ``navigator.language`` (``"es"``, ``"es-MX"``, ``"en-US"``);
2. otherwise a light, deterministic score on the student's latest message
   (Spanish stopwords, accented letters, ``¿``/``¡``) decides;
3. when unsure (short, mixed, or no clear Spanish signal) the answer is English.

The language type, the header name and :func:`explicit_language` live in
``scheduling.language``, shared with every other endpoint, and are
re-exported here. Plan explanations and head-start lines the model passes
through from its tools, and tool error text shown only to the model, stay in
English.
"""

import re
from typing import Final

from scheduling.language import (
    DEFAULT,
    LANGUAGE_HEADER,
    Catalog,
    Lang,
    explicit_language,
)

from . import byok

__all__ = [
    "CATALOG",
    "DEFAULT",
    "LANGUAGE_HEADER",
    "Lang",
    "byok_error",
    "choose_language",
    "explicit_language",
    "model_error",
    "proposal_status",
    "text",
]

# Words that are strongly Spanish and are not English words. Ambiguous short
# words ("a", "no", "me", "he", "sin", "son") are left out on purpose.
_SPANISH_WORDS: Final = frozenset(
    {
        *("el", "la", "los", "las", "de", "del", "que", "y", "en", "un", "una"),
        *("por", "para", "con", "es", "mi", "mis", "tu", "tus", "se", "lo", "al"),
        *("tengo", "tiene", "tienes", "puedo", "puedes", "quiero", "necesito"),
        *("hola", "gracias", "favor", "esta", "este", "esto", "como", "cuando"),
        *("donde", "cual", "cuanto", "muy", "pero", "tambien", "ayuda", "ayudame"),
        *("tarea", "examen", "entrega", "fecha", "clase", "cursor", "semana"),
        *("hoy", "manana", "ya", "estoy", "estas", "fue", "set", "ver", "mas"),
        *("menos", "nada", "algo", "todo", "todos"),
    }
)
# Common English function words, so an English sentence with a Spanish word
# or two ("tarea") is not mistaken for Spanish.
_ENGLISH_WORDS: Final = frozenset(
    {
        *("the", "a", "an", "of", "to", "and", "in", "is", "it", "that", "for"),
        *("with", "on", "my", "me", "you", "your", "can", "i", "this", "what"),
        *("when", "where", "how", "do", "does", "are", "was", "be", "have", "has"),
        *("not", "but", "or", "if", "at", "as", "by", "from", "please", "help"),
        *("need", "want", "am", "will", "would", "should", "could", "about"),
    }
)
_ACCENTED = re.compile(r"[áéíóúüñ]")
_WORD = re.compile(r"[^\W\d_]+", re.UNICODE)
# Minimum Spanish evidence, and how far it must beat the English evidence.
MIN_SPANISH_SCORE: Final = 2


def _spanish_score(message: str) -> tuple[int, int]:
    """Return ``(spanish, english)`` evidence counts for ``message``."""
    text = message.lower()
    spanish = 2 * sum(text.count(mark) for mark in "¿¡")
    english = 0
    for word in _WORD.findall(text):
        plain = (
            word.replace("á", "a")
            .replace("é", "e")
            .replace("í", "i")
            .replace("ó", "o")
            .replace("ú", "u")
            .replace("ñ", "n")
        )
        if _ACCENTED.search(word) or word in _SPANISH_WORDS or plain in _SPANISH_WORDS:
            spanish += 1
        elif word in _ENGLISH_WORDS:
            english += 1
    return spanish, english


def choose_language(message: str, explicit: str | None = None) -> Lang:
    """Pick the language for server-written text.

    An explicit setting wins; otherwise the message is scored, and only a
    clear Spanish signal (at least :data:`MIN_SPANISH_SCORE` and more than the
    English evidence) selects Spanish. Everything else is English.
    """
    chosen = explicit_language(explicit)
    if chosen is not None:
        return chosen
    spanish, english = _spanish_score(message)
    if spanish >= MIN_SPANISH_SCORE and spanish > english:
        return "es"
    return DEFAULT


_EN: Final[dict[str, str]] = {
    "not_found_core": (
        "I couldn't find that in your uploaded documents, so I won't guess. "
        "It may be in a document you haven't added yet, or worded differently. "
        "Check with your instructor if you can't find it."
    ),
    "not_found_tail": " I'm happy to help with the rest of your plan in the meantime.",
    "meanwhile": "{core} Meanwhile, this turn: {done}.",
    "no_documents": (
        "I don't have your syllabus yet — upload it and I can check that for you."
    ),
    "no_documents_attached": (
        "That file is only attached to this chat, so I can't check policies "
        "in it yet. Save it as one of your documents and I can check that for you."
    ),
    "unverified_quote": "[a quote I could not verify was removed]",
    "no_changes": "Your plan and records were not changed.",
    "already_done": "Already done this turn: {done}. Nothing else changed.",
    "drafted_one": "drafted a new schedule (not approved)",
    "drafted_many": "drafted {count} new schedules (not approved)",
    "proposal_one": "1 proposal waiting for you",
    "proposal_many": "{count} proposals waiting for you",
    "imported_calendar": "imported the attached calendar",
    "plan_preview": "prepared a plan preview below",
    "memory_blocked": (
        "I could not read your saved workspace just now. "
        "Your plan and records were not changed."
    ),
    "timed_out": "This turn ran out of time. {changes}",
    "step_limit": (
        "This request needed more steps than one turn allows. {changes} "
        "Try asking for one thing at a time."
    ),
    "tool_failed": (
        "I could not complete {name} after {count} attempts: {summary} {changes}"
    ),
    "try_again": " Please try again in a moment.",
    "ask_due_time": "What time on {date} is it due?",
    "due_time_earlier": "the time you mentioned earlier",
    "model_failure": "{detail} {changes}{again}",
    "busy_daily": "The assistant is busy and has reached its daily message limit.",
    "too_fast": "You are sending messages faster than the assistant allows.",
    "please_wait": "{reason} Please wait {wait} seconds and try again.",
    "write_message": "Write a message for the assistant.",
    "proposal_status": "That proposal is already {status}.",
    "proposal_unavailable": "That proposal is unavailable.",
    "task_changed": (
        "This task changed since you looked. Ask the assistant for a fresh suggestion."
    ),
    "apply_failed": "Could not apply this change: {detail}",
}

_ES: Final[dict[str, str]] = {
    "not_found_core": (
        "No encontré eso en los documentos que subiste, así que prefiero no "
        "adivinar. Puede estar en un documento que todavía no has agregado, o "
        "estar redactado de otra manera. Si no lo encuentras, consúltalo con "
        "tu docente."
    ),
    "not_found_tail": " Mientras tanto, con gusto te ayudo con el resto de tu plan.",
    "meanwhile": "{core} Mientras tanto, esto quedó listo: {done}.",
    "no_documents": ("Todavía no tengo tu sílabo — súbelo y puedo revisarlo por ti."),
    "no_documents_attached": (
        "Ese archivo solo está adjunto a este chat, así que todavía no puedo "
        "revisar políticas en él. Guárdalo como uno de tus documentos y puedo "
        "revisarlo por ti."
    ),
    "unverified_quote": "[se eliminó una cita que no pude verificar]",
    "no_changes": "No cambié tu plan ni tus registros.",
    "already_done": "Esto ya quedó hecho: {done}. No cambió nada más.",
    "drafted_one": "un nuevo horario preparado (sin aprobar)",
    "drafted_many": "{count} nuevos horarios preparados (sin aprobar)",
    "proposal_one": "1 propuesta esperando tu decisión",
    "proposal_many": "{count} propuestas esperando tu decisión",
    "imported_calendar": "el calendario adjunto, importado",
    "plan_preview": "una vista previa del plan, aquí abajo",
    "memory_blocked": (
        "No pude leer tu espacio de trabajo guardado en este momento. "
        "No cambié tu plan ni tus registros."
    ),
    "timed_out": "Esto tardó más de lo permitido. {changes}",
    "step_limit": (
        "Esta petición necesitaba más pasos de los que caben en un solo turno. "
        "{changes} Prueba pidiendo una cosa a la vez."
    ),
    "tool_failed": (
        "No pude completar {name} después de {count} intentos: {summary} {changes}"
    ),
    "try_again": " Inténtalo de nuevo en un momento.",
    "ask_due_time": "¿A qué hora vence el {date}?",
    "due_time_earlier": "la hora que mencionaste antes",
    "model_failure": "{detail} {changes}{again}",
    "busy_daily": (
        "El asistente está muy ocupado y llegó a su límite diario de mensajes."
    ),
    "too_fast": "Estás enviando mensajes más rápido de lo que el asistente permite.",
    "please_wait": "{reason} Espera {wait} segundos e inténtalo de nuevo.",
    "write_message": "Escribe un mensaje para el asistente.",
    "proposal_status": "Esa propuesta ya está {status}.",
    "proposal_unavailable": "Esa propuesta ya no está disponible.",
    "task_changed": (
        "Esta tarea cambió desde la última vez que la viste. "
        "Pídele al asistente una sugerencia nueva."
    ),
    "apply_failed": "No se pudo aplicar este cambio: {detail}",
}

# The agent's catalog, also used by ``LocalizedHTTPException`` for its HTTP errors.
CATALOG: Final = Catalog(_EN, _ES)

# Proposal states as the student reads them after "ya está ...".
_STATUS_ES: Final = {
    "applied": "aplicada",
    "dismissed": "descartada",
    "applying": "en proceso de aplicarse",
    "pending": "pendiente",
}

# Model failures by kind (``ModelErrorKind`` values), where the English text
# carries no provider-specific detail. Other kinds keep the English detail.
_MODEL_ERRORS_ES: Final = {
    "timeout": "El modelo no respondió a tiempo.",
    "rate_limited": (
        "Tu clave alcanzó su límite de uso; inténtalo de nuevo en un minuto."
    ),
    "key_rejected": "Tu clave fue rechazada: revísala en Ajustes.",
    "unavailable": "No se pudo conectar con el servicio del modelo.",
    "malformed": "El modelo devolvió una respuesta que no pude leer.",
    "token_limit": (
        "La respuesta del modelo se cortó; inténtalo de nuevo o elige otro modelo."
    ),
}

# The BYOK header errors (HTTP 400/422), keyed by their English text.
_BYOK_ES: Final = {
    byok.MISSING_KEY: (
        "Agrega tu propia clave de Gemini u OpenRouter en Ajustes → Asistente "
        "para usar el asistente."
    ),
    byok.UNKNOWN_PROVIDER: "Elige Gemini u OpenRouter como proveedor del asistente.",
    byok.BAD_MODEL: (
        "Ese nombre de modelo no es válido. Usa un ID como gemini-3-flash-preview "
        "o proveedor/modelo:free."
    ),
    byok.NEEDS_MODEL: "Elige un modelo para este proveedor en Ajustes → Asistente.",
    byok.BAD_KEY: (
        "Esa clave no parece correcta. Pega la clave completa, sin espacios, "
        "en Ajustes → Asistente."
    ),
}


def text(lang: Lang, key: str, **fields: object) -> str:
    """Return catalog entry ``key`` in ``lang`` with ``fields`` filled in."""
    return CATALOG.text(lang, key, **fields)


def proposal_status(lang: Lang, status: str) -> str:
    """Return the "That proposal is already ..." sentence for ``status``."""
    shown = _STATUS_ES.get(status, status) if lang == "es" else status
    return text(lang, "proposal_status", status=shown)


def model_error(lang: Lang, kind: str, detail: str) -> str:
    """Localize a model failure; unknown kinds keep the English ``detail``."""
    if lang == "es":
        return _MODEL_ERRORS_ES.get(kind, detail)
    return detail


def byok_error(lang: Lang, detail: str) -> str:
    """Localize a BYOK header error; unknown text is returned unchanged."""
    return _BYOK_ES.get(detail, detail) if lang == "es" else detail

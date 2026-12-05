r"""Course-policy questions: a small classifier and the server-run search.

A student who asks what a course document says ("what is the late policy",
"is the final cumulative") must get an answer that comes from their documents.
The prompt asks the model to search and cite, but a model that skips both
leaves nothing to catch an unquoted claim such as "late work loses 10% a day".
So the server decides, in code, whether the *student's message* is a policy
question, and the turn loop (:mod:`agent.loop`) refuses to finish such a turn
without a search it runs itself.

The classifier is deliberately plain: a short list of named topics, each one a
few regular expressions over the message after folding case and accents. It is
explainable (:func:`policy_topics` names the topics that matched) and it leans
toward catching: a false positive costs one local keyword search and, when
nothing verified comes back, a calm "I couldn't find it in your documents"
reply, which is far cheaper than an invented late penalty.

Every pattern is linear time. There are no nested or overlapping quantifiers;
the only repetition between words is a bounded gap, ``[^.?!\n]{0,N}``, which
cannot cross a sentence end, so a match attempt does at most N steps per
starting position. ``tests/test_policy_classifier.py`` pins that with a timing
test on 4,000-character hostile input.
"""

import json
import re
import unicodedata
from typing import Final

from intake.api import document_pieces

from .guardrails import MAX_MESSAGE_CHARS
from .tools import ToolContext, ToolOutcome, run_tool

# Longest query handed to ``search_documents`` (its own argument limit).
MAX_QUERY_CHARS = 200
# A bounded gap that stays inside one sentence.
_G = r"[^.?!\n]"


def _gap(most: int) -> str:
    """A gap of at most ``most`` characters that does not cross a sentence end."""
    return f"{_G}{{0,{most}}}"


_EXAMS = (
    r"(?:final|finals|midterms?|exams?|tests?|quiz(?:zes)?|parcial(?:es)?|"
    r"examen(?:es)?)"
)
_WORK = (
    r"(?:homework|assignments?|labs?|projects?|papers?|essays?|problem sets?|"
    r"participation|exams?|finals?|midterms?|quiz(?:zes)?|tests?|grade|course|class)"
)

# Topic name -> patterns, matched against the folded message (lower case, no
# accents, straight apostrophes). Spanish patterns are written accent-free.
_TOPICS: Final[dict[str, tuple[str, ...]]] = {
    "late work": (
        r"\blate (?:policy|policies|penalt(?:y|ies)|work|submissions?|assignments?|"
        r"homework|days?|fees?|turn-?ins?|hand-?ins?)\b",
        rf"\b(?:submit|submitted|submitting|turn(?:ed|ing)? in|hand(?:ed|ing)? in|"
        rf"accept(?:ed|s)?|allow(?:ed|s)?)\b{_gap(30)}\blate\b",
        rf"\blate\b{_gap(15)}\b(?:accepted|allowed|penali[sz]ed)\b",
        r"\b(?:entregas?|tareas?|trabajos?|envios?)\s+(?:tardias?|tardios?|"
        r"atrasad[ao]s?|fuera de (?:plazo|fecha|tiempo))\b",
        rf"\b(?:entregar|enviar|presentar|subir)\b{_gap(30)}"
        r"\b(?:tarde|fuera de (?:plazo|tiempo))\b",
        r"\bpolitica de (?:entregas?|retrasos?|plazos?)\b",
        r"\bpenalizacion(?:es)? por (?:retraso|tardanza|entrega)",
    ),
    "extensions": (
        r"\bextensions?\s+(?:policy|policies|allowed|permitted|accepted|possible|"
        r"available)\b",
        rf"\b(?:can|could|may|am)\s+(?:i|we)\b{_gap(25)}\bextensions?\b",
        r"\b(?:are|is)\s+(?:there\s+)?(?:an?\s+|any\s+)?extensions?\b",
        rf"\b(?:do|does)\b{_gap(30)}\b(?:allow|give|grant|offer|accept)\b"
        rf"{_gap(15)}\bextensions?\b",
        r"\bprorrog\w*",
        r"\bextension(?:es)? (?:de|del) (?:plazo|fecha|entrega)\b",
    ),
    "grading": (
        r"\bgrading\b",
        rf"\bhow\b{_gap(40)}\b(?:graded|assessed|evaluated|marked)\b",
        rf"\b(?:is|are)\b{_gap(30)}\bgraded\b",
        r"\b(?:passing|minimum) (?:grade|score|mark)\b",
        r"\bgrade (?:cut-?offs?|thresholds?|scale|breakdown|distribution)\b",
        r"\bcomo se (?:califica|evalua|calcula)\b",
        r"\b(?:politica|criterios?|sistema|escala|porcentajes?) de "
        r"(?:calificacion|calificaciones|evaluacion|notas)\b",
        r"\bponderacion\b",
    ),
    "weights": (
        rf"\b(?:weights?|weightings?|weighted)\b{_gap(25)}\b{_WORK}\b",
        rf"\b{_WORK}\b{_gap(25)}\b(?:weights?|weightings?|weighted)\b",
        rf"\b(?:worth|counts?|counted)\b{_gap(25)}"
        r"(?:\d+\s*%|percent|points?|of (?:my|the|your|our) (?:\w+ ){0,2}grade)",
        rf"\bhow much\b{_gap(40)}\b(?:worth|counts?)\b",
        r"\b(?:\d+\s*%|percent(?:age)?|points?) of (?:my|the|your|our) "
        r"(?:\w+ ){0,2}grade\b",
        r"\bcuanto\s+(?:vale|valen|cuenta|cuentan|pesa|pesan)\b",
        rf"\b(?:vale|valen|cuenta|cuentan|pesa|pesan|representa)\b{_gap(25)}\d+\s*%",
        r"\bporcentaje de (?:la|mi) (?:nota|calificacion)\b",
    ),
    "attendance": (
        r"\battendance\b",
        r"\babsences?\b",
        r"\b(?:have|need|required|supposed|obliged|mandatory) to attend\b",
        rf"\b(?:how many|can i|may i|am i allowed to|are we allowed to)\b{_gap(20)}"
        rf"\b(?:miss|skip)\b{_gap(15)}\b(?:classes|class|lectures?)\b",
        r"\basistencia\b",
        r"\b(?:inasistencias?|ausencias?)\b",
        rf"\bfaltar\b{_gap(20)}\bclases?\b",
    ),
    "exams": (
        r"\bcumulative\b",
        r"\bacumulativ[oa]s?\b",
        r"\b(?:open|closed)[- ]?book\b",
        r"\blibro (?:abierto|cerrado)\b",
        r"\bcheat ?sheets?\b",
        r"\bhoja de (?:formulas|referencia|apuntes)\b",
        r"\bexam format\b",
        rf"\bformat of the\b{_gap(15)}\b{_EXAMS}\b",
        r"\bformato (?:del|de) (?:examen|parcial|final|prueba)\b",
        rf"\bwhat\b{_gap(20)}\bon (?:the|our|my) {_EXAMS}\b",
        rf"\b(?:does|will|do|would)\s+(?:the|our|my)\s+{_EXAMS}\s+(?:exam\s+)?"
        r"(?:cover|include|contain)\b",
        rf"\bwhat\b{_gap(25)}\b{_EXAMS}\b{_gap(12)}\b(?:cover|covers|include|"
        r"includes|contain|contains)\b",
        rf"\bque (?:entra|cubre|incluye|cae|viene)\b{_gap(20)}\b{_EXAMS}\b",
        rf"\b{_EXAMS}\b{_gap(15)}\b(?:cubre|incluye|abarca)\b",
    ),
    "dropped scores": (
        rf"\b(?:drop|drops|dropped|dropping|discard(?:ed|s)?|exclude[sd]?|omitted|"
        rf"thrown out)\b{_gap(25)}\b(?:lowest|worst)\b",
        rf"\b(?:lowest|worst)\b{_gap(30)}\b(?:drop(?:ped|s)?|discard(?:ed)?|"
        r"excluded|omitted|thrown out|replaced|ignored|not counted)\b",
        r"\b(?:lowest|worst) (?:quiz|homework|exam|test|assignment|lab|score|"
        r"grade|mark)",
        r"\b(?:nota|calificacion|puntuacion|puntaje) mas baja\b",
        rf"\b(?:eliminan?|elimina|descartan?|descarta)\b{_gap(25)}"
        r"\b(?:mas baja|peor)\b",
    ),
    "collaboration": (
        r"\bacademic (?:integrity|honesty|dishonesty|misconduct)\b",
        r"\bplagiari\w*",
        r"\bcheat(?:ing)?\b",
        r"\bhonou?r (?:code|policy)\b",
        r"\bcollaborat\w*",
        rf"\b(?:can|could|may|allowed|permitted)\b{_gap(25)}\bwork(?:ing)? "
        r"(?:with|together)\b",
        r"\bintegridad academica\b",
        r"\bplagio\b",
        r"\bcopiar\b",
        r"\bcolabor\w*",
        r"\btrabajo (?:en|con) (?:grupo|equipo|pareja)\b",
        rf"\b(?:puedo|podemos|se puede|se permite)\b{_gap(20)}"
        r"\btrabajar (?:con|en)\b",
    ),
    "office hours": (
        rf"\b(?:when|what time|where|how)\b{_gap(30)}\boffice hours?\b",
        rf"\bdoes\b{_gap(30)}\boffice hours?\b",
        r"\boffice hours? (?:policy|schedule|times?|location)\b",
        rf"\b(?:cuando|a que hora|donde|cual|cuales)\b{_gap(30)}"
        r"\b(?:horas? de oficina|horarios? de (?:atencion|oficina|consulta)|"
        r"tutorias?)\b",
    ),
    "allowed materials": (
        r"\b(?:allowed|permitted) materials?\b",
        r"\bmaterials? (?:allowed|permitted)\b",
        rf"\b(?:bring|use|have)\b{_gap(25)}\b(?:calculators?|notes|laptops?|"
        rf"textbooks?|books?|formula sheets?)\b{_gap(25)}\b{_EXAMS}\b",
        rf"\b(?:notes?|calculators?|laptops?|textbooks?|books?|materials?)\b"
        rf"{_gap(15)}\b(?:allowed|permitted)\b",
        r"\bse permite\w*",
        r"\bpermitid[oa]s?\b",
        rf"\b(?:puedo|podemos|se puede|se pueden)\b{_gap(20)}\b(?:llevar|usar|traer)\b"
        rf"{_gap(25)}\b(?:calculadora|apuntes|libros?|laptop|computadora|notas)\b",
    ),
    "syllabus": (
        r"\b(?:syllabus|syllabi|silabo|course outline)\s+(?:say|says|state|states|"
        r"mention|mentions|specif\w+|cover|covers|include|includes|require|"
        r"requires)\b",
        r"\b(?:according to|as per|per|based on)\s+(?:the|my|our|this)\s+"
        r"(?:syllabus|silabo|course outline)\b",
        r"\bque (?:dice|indica|establece|menciona|dicen)\s+(?:el|la|mi)\s+"
        r"(?:silabo|syllabus|programa)\b",
        r"\b(?:segun|de acuerdo (?:con|al|a)|conforme)\s+(?:el|la|mi|su)\s+"
        r"(?:silabo|syllabus|programa)\b",
        r"\b(?:silabo|syllabus|programa del curso) (?:dice|indica|establece|"
        r"menciona|especifica|cubre|incluye)\b",
    ),
    "make-ups and regrades": (
        r"\b(?:make-?ups?|retakes?|resubmissions?|regrades?|regrading|re-grade)\b",
        r"\b(?:can|may) (?:i|we) (?:resubmit|retake|redo)\b",
        r"\b(?:examen|prueba|parcial) (?:de )?(?:recuperacion|reposicion|"
        r"suplementario|extraordinario)\b",
        r"\brecalificacion\b",
    ),
}

_COMPILED: Final[tuple[tuple[str, re.Pattern[str]], ...]] = tuple(
    (name, re.compile("|".join(f"(?:{p})" for p in patterns)))
    for name, patterns in _TOPICS.items()
)
_SPACES = re.compile(r"\s+")


def fold(message: str) -> str:
    """Lower-case ``message`` and strip accents, so ``Política`` is ``politica``.

    Typographic apostrophes become straight ones and runs of white space one
    space. Long input is cut to :data:`agent.guardrails.MAX_MESSAGE_CHARS`.
    """
    folded = unicodedata.normalize("NFKD", message[:MAX_MESSAGE_CHARS].lower())
    stripped = "".join(c for c in folded if not unicodedata.combining(c))
    return _SPACES.sub(
        " ", stripped.replace("\N{RIGHT SINGLE QUOTATION MARK}", "'")
    ).strip()


def policy_topics(message: str) -> list[str]:
    """Return the names of the policy topics ``message`` asks about, in order."""
    folded = fold(message)
    return [name for name, pattern in _COMPILED if pattern.search(folded)]


def is_policy_question(message: str) -> bool:
    """Report whether ``message`` asks what a course document says about a rule.

    Covers grading and weights, late work and extensions, attendance, exam
    format and coverage, dropped scores, collaboration and academic integrity,
    office hours, allowed materials, make-ups, and explicit "what does the
    syllabus say" questions, in English and Spanish.
    """
    folded = fold(message)
    return any(pattern.search(folded) for _, pattern in _COMPILED)


def has_saved_documents(ctx: ToolContext) -> bool:
    """Report whether the student's workspace has anything a search could read."""
    return bool(document_pieces(ctx.owner))


def search_for(ctx: ToolContext, message: str) -> ToolOutcome:
    """Run ``search_documents`` on the student's question, as the server.

    The call goes through :func:`agent.tools.run_tool`, so it validates, sets
    the turn's passages and flags untrusted text exactly as a model-made call.
    """
    query = _SPACES.sub(" ", message).strip()[:MAX_QUERY_CHARS]
    return run_tool(ctx, "search_documents", json.dumps({"query": query}))

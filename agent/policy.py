r"""Course-policy questions: a small classifier and the server-run search.

A student who asks what a course document says ("what is the late policy",
"is the final cumulative") must get an answer that comes from their documents.
The prompt asks the model to search and cite, but a model that skips both
leaves nothing to catch an unquoted claim such as "late work loses 10% a day".
So the server decides, in code, whether the *student's message* is a policy
question, and the turn loop (:mod:`agent.loop`) refuses to finish such a turn
without a search it runs itself.

The classifier is deliberately plain: named topics, each a few regular
expressions over one sentence at a time, after folding case, accents and
invisible characters. It is explainable (:func:`policy_topics` names the topics
that matched). Two kinds of pattern keep it from firing on planning requests
that merely use a policy word ("this counts for 20% of my grade, make it high
priority"):

* **Strong** patterns are unmistakable noun phrases ("late policy", "grading
  scale", "academic integrity", "the syllabus says") and match in any sentence.
* **Broad** patterns ("worth 30%", "attendance", "retake", "open book") match
  only in a sentence that *asks*: it starts with a question word, asks "can I",
  "is there", "does" and the like, says "tell me" or "I want to know", is a
  Spanish ``¿`` question, or is a short fragment ending in ``?``. A request to
  the assistant ("can you ...", "please ...", "puedes ...") never counts.

It still leans toward catching. A false positive costs one local keyword
search and, when nothing verified comes back, a calm "I couldn't find that in
your documents" reply instead of the model's answer; a miss costs an unchecked
policy claim.

Every pattern is linear time. There are no nested or overlapping quantifiers;
the only repetition between words is a bounded gap, ``[^.?!\n]{0,N}``, which
cannot cross a sentence end, so a match attempt does at most N steps per
starting position. ``tests/test_policy_classifier.py`` pins that with a timing
test on 4,000-character hostile input.
"""

import json
import re
import unicodedata
from collections.abc import Sequence
from typing import Final

from intake.api import document_pieces

from .guardrails import MAX_MESSAGE_CHARS
from .tools import ToolContext, ToolOutcome, run_tool

# Longest query handed to ``search_documents`` (its own argument limit).
MAX_QUERY_CHARS = 200
# A fragment this short that ends in a question mark counts as a question.
SHORT_QUESTION_WORDS = 7
# A follow-up ("and what about extensions?") is at most this many words.
FOLLOW_UP_WORDS = 8


def _gap(most: int) -> str:
    """A gap of at most ``most`` characters that does not cross a sentence end."""
    return f"[^.?!\\n]{{0,{most}}}"


_EXAMS = (
    r"(?:final|finals|midterms?|exams?|tests?|quiz(?:zes)?|parcial(?:es)?|"
    r"examen(?:es)?)"
)
_WORK = (
    r"(?:homework|assignments?|labs?|projects?|papers?|essays?|problem sets?|"
    r"participation|exams?|finals?|midterms?|quiz(?:zes)?|tests?|grade|course|class)"
)
_GRADED_ITEM = (
    r"(?:quiz(?:zes)?|homeworks?|hw|exams?|tests?|assignments?|labs?|scores?|"
    r"grades?|marks?|projects?|papers?)"
)
_DROP = (
    r"(?:drop|drops|dropped|dropping|discard(?:ed|s)?|exclude[sd]?|omitted|"
    r"thrown out)"
)
_LATE_VERB = (
    r"(?:submit|submitted|submitting|turn(?:ed|ing)? in|turn(?:ed|ing)? \w{1,10} in|"
    r"hand(?:ed|ing)? in|hand(?:ed|ing)? \w{1,10} in|accept(?:ed|s)?|"
    r"allow(?:ed|s)?|take|takes)"
)

# Topic name -> patterns that match in any sentence. Spanish patterns are
# written accent-free, since the message is folded first.
_STRONG: Final[dict[str, tuple[str, ...]]] = {
    "late work": (
        r"\blate[- ](?:(?:work|submission|assignment|homework) )?"
        r"(?:policy|policies|penalt(?:y|ies)|fees?|deductions?)\b",
        rf"\bpenalt(?:y|ies)\b{_gap(20)}\blate\b",
        r"\bpolitica de (?:entregas?|retrasos?|plazos?)\b",
        r"\bpenalizacion(?:es)? por (?:retraso|tardanza|entrega)",
    ),
    "extensions": (
        r"\bextensions? (?:policy|policies)\b",
        r"\bpolitica de (?:prorrogas?|extensiones|extension)\b",
    ),
    "grading": (
        r"\bgrading (?:policy|policies|scale|breakdown|rubric|criteria|scheme|"
        r"system)\b",
        r"\bgrade (?:weights?|weightings?|breakdown|distribution|scale|cut-?offs?|"
        r"thresholds?)\b",
        r"\b(?:passing|minimum) (?:grade|score|mark)\b",
        r"\bcomo se (?:califica|evalua|calcula)\b",
        r"\b(?:politica|criterios?|sistema|escala|porcentajes?) de "
        r"(?:calificacion|calificaciones|evaluacion|notas)\b",
        r"\bponderacion\b",
    ),
    "attendance": (
        r"\battendance (?:policy|policies|requirements?|grade|points?|record)\b",
        r"\bpolitica de asistencia\b",
    ),
    "collaboration": (
        r"\bacademic (?:integrity|honesty|dishonesty|misconduct)\b",
        r"\bplagiari\w*",
        r"\bhonou?r (?:code|policy)\b",
        r"\bintegridad academica\b",
        r"\bplagio\b",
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
}

# Topic name -> patterns that match only in a sentence that asks something.
_BROAD: Final[dict[str, tuple[str, ...]]] = {
    "late work": (
        r"\blate (?:work|submissions?|assignments?|homework|days?|papers?|"
        r"turn-?ins?|hand-?ins?)\b",
        rf"\b{_LATE_VERB}\b{_gap(30)}\blate\b",
        rf"\blate\b{_gap(15)}\b(?:accepted|allowed|penali[sz]ed)\b",
        r"\b(?:entregas?|tareas?|trabajos?|envios?)\s+(?:tardias?|tardios?|"
        r"atrasad[ao]s?|fuera de (?:plazo|fecha|tiempo))\b",
        rf"\b(?:entregar|entrego|entregamos|enviar|presentar|subir|aceptan|"
        rf"aceptas|acepta|permiten)\b{_gap(30)}"
        r"\b(?:tarde|fuera de (?:plazo|tiempo))\b",
        rf"\bque pasa si\b{_gap(25)}\btarde\b",
    ),
    "extensions": (
        rf"\b(?:can|could|may|am)\s+(?:i|we)\b{_gap(25)}\bextensions?\b",
        r"\b(?:are|is)\s+(?:there\s+)?(?:an?\s+|any\s+)?extensions?\b",
        r"\bextensions?\s+(?:allowed|permitted|accepted|possible|available)\b",
        rf"\b(?:will|would|does|do|can|could)\b{_gap(40)}"
        rf"\b(?:give|grant|allow|offer|accept)\w*\b{_gap(20)}\bextensions?\b",
        r"\bprorrog\w*",
        r"\bextension(?:es)? (?:de|del) (?:plazo|fecha|entrega)\b",
    ),
    "grading": (
        r"\bgrading\b",
        rf"\bhow\b{_gap(40)}\b(?:graded|assessed|evaluated|marked)\b",
        rf"\b(?:is|are)\b{_gap(30)}\bgraded\b",
        r"\b(?:a|the) curve\b",
        r"\bextra credit\b",
    ),
    "weights": (
        rf"\b(?:weights?|weightings?|weighted)\b{_gap(25)}\b{_WORK}\b",
        rf"\b{_WORK}\b{_gap(25)}\b(?:weights?|weightings?|weighted)\b",
        rf"\b{_WORK}\b{_gap(25)}\bworth\b",
        rf"\b(?:worth|counts?|counted)\b{_gap(25)}"
        r"(?:\d+\s*%|percent|points?|of (?:my|the|your|our) (?:\w+ ){0,2}grade)",
        rf"\bhow much\b{_gap(40)}\b(?:worth|counts?)\b",
        r"\bwhat (?:percent|percentage|fraction|portion)\b",
        r"\b(?:\d+\s*%|percent(?:age)?|points?) of (?:my|the|your|our) "
        r"(?:\w+ ){0,2}grade\b",
        r"\bcuanto\s+(?:vale|valen|cuenta|cuentan|pesa|pesan)\b",
        rf"\b(?:vale|valen|cuenta|cuentan|pesa|pesan|representa)\b{_gap(25)}\d+\s*%",
        r"\bporcentaje de (?:la|mi) (?:nota|calificacion)\b",
    ),
    "attendance": (
        r"\battendance\b",
        r"\babsences?\b",
        rf"\b(?:have|need|required|supposed|obliged|mandatory) to attend\b{_gap(15)}"
        r"\b(?:class(?:es)?|lectures?|labs?|sections?|recitations?|discussions?)\b",
        rf"\b(?:class(?:es)?|lectures?|labs?|sections?)\b{_gap(20)}"
        r"\b(?:mandatory|required|optional|compulsory)\b",
        rf"\bhow many (?:classes|lectures|days|sessions)\b{_gap(25)}"
        r"\b(?:miss|skip|absent)\b",
        rf"\bwhat (?:if|happens if) i (?:miss|skip|fail)\b{_gap(20)}"
        rf"\b{_EXAMS}\b",
        r"\basistencia\b",
        r"\b(?:inasistencias?|ausencias?|cuantas faltas)\b",
        rf"\bfaltar\b{_gap(20)}\bclases?\b",
    ),
    "exams": (
        r"\bcumulative\b",
        r"\bacumulativ[oa]s?\b",
        rf"\bcomprehensive\b{_gap(15)}\b{_EXAMS}\b",
        rf"\b{_EXAMS}\b{_gap(20)}\bcomprehensive\b",
        r"\b(?:open|closed)[- ]?(?:book|notes?)\b",
        r"\blibro (?:abierto|cerrado)\b",
        r"\bcheat ?sheets?\b",
        r"\bhoja de (?:formulas|referencia|apuntes)\b",
        r"\bexam format\b",
        rf"\bformat of the\b{_gap(15)}\b{_EXAMS}\b",
        r"\bformato (?:del|de) (?:examen|parcial|final|prueba)\b",
        rf"\bwhat\b{_gap(20)}\bon (?:the|our|my) {_EXAMS}\b"
        r"(?!\s+(?:day|week|schedule|date|calendar|today|tomorrow|tonight))",
        rf"\b(?:does|will|do|would)\s+(?:the|our|my)\s+{_EXAMS}\s+(?:exam\s+)?"
        r"(?:cover|include|contain)\b",
        rf"\bwhat\b{_gap(25)}\b{_EXAMS}\b{_gap(12)}\b(?:cover|covers|include|"
        r"includes|contain|contains)\b",
        rf"\bque (?:entra|cubre|incluye|cae|viene)\b{_gap(20)}\b{_EXAMS}\b",
        rf"\b{_EXAMS}\b{_gap(15)}\b(?:cubre|incluye|abarca)\b",
    ),
    "dropped scores": (
        rf"\b{_DROP}\b{_gap(25)}\b(?:lowest|worst)\s+(?:\w+\s+)?{_GRADED_ITEM}\b",
        rf"\b(?:lowest|worst)\s+(?:\w+\s+)?{_GRADED_ITEM}\b{_gap(30)}"
        rf"\b(?:{_DROP}|replaced|ignored|not counted)\b",
        rf"\b(?:lowest|worst) {_GRADED_ITEM}\b",
        r"\b(?:nota|calificacion|puntuacion|puntaje) mas baja\b",
        rf"\b(?:eliminan?|elimina|descartan?|descarta)\b{_gap(25)}"
        r"\b(?:mas baja|peor)\b",
    ),
    "collaboration": (
        r"\bcheat(?:ing)?\b(?! (?:day|meal))",
        r"\bcollaborat\w*",
        rf"\b(?:can|could|may|allowed|permitted|ok|okay)\b{_gap(25)}"
        r"\b(?:chatgpt|gpt|ai tools?|generative ai|llms?|copilot)\b",
        rf"\b(?:can|could|may|allowed|permitted)\b{_gap(25)}\bwork(?:ing)? with "
        r"(?:an? |another |other |my )?(?:partners?|classmates?|others|friends?|"
        r"groups?|peers|someone|teammates?)\b",
        r"\bcolabor\w*",
        r"\btrabajo (?:en|con) (?:grupo|equipo|pareja)\b",
        rf"\b(?:puedo|podemos|se puede|se permite)\b{_gap(20)}"
        r"\btrabajar (?:con|en)\b",
    ),
    "office hours": (
        rf"\b(?:when|what time|where)\s+(?:are|is|do|does|can i find)\b{_gap(30)}"
        r"\boffice (?:hours?|hrs?)\b",
        rf"\bdoes\b{_gap(30)}\boffice (?:hours?|hrs?)\b",
        r"\boffice (?:hours?|hrs?) (?:policy|schedule|times?|location)\b",
        rf"\b(?:cuando|a que hora|donde|cual|cuales)\s+(?:son|es|hay|esta|estan|"
        rf"tiene|tienen)\b{_gap(30)}"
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
        rf"\b(?:allowed|permitted)\b{_gap(20)}\b(?:notes?|calculators?|laptops?|"
        r"textbooks?|books?|phones?|dictionaries)\b",
        r"\bse permite\w* (?:usar|llevar|traer|el uso)\b",
        rf"\bpermitid[oa]s?\b{_gap(20)}"
        r"\b(?:calculadora|apuntes|libros?|notas|material)\b",
        rf"\b(?:puedo|podemos|se puede|se pueden)\b{_gap(20)}\b(?:llevar|usar|traer)\b"
        rf"{_gap(25)}\b(?:calculadora|apuntes|libros?|laptop|computadora|notas)\b",
    ),
    "make-ups and regrades": (
        r"\b(?:make-?ups?|retakes?|resubmissions?|regrades?|regrading|re-grade)\b",
        r"\b(?:can|may) (?:i|we) (?:resubmit|retake|redo)\b",
        r"\b(?:examen|prueba|parcial) (?:de )?(?:recuperacion|reposicion|"
        r"suplementario|extraordinario)\b",
        r"\brecalificacion\b",
    ),
}


def _compile(
    topics: dict[str, tuple[str, ...]],
) -> tuple[tuple[str, re.Pattern[str]], ...]:
    """Join each topic's patterns into one alternation."""
    return tuple(
        (name, re.compile("|".join(f"(?:{p})" for p in patterns)))
        for name, patterns in topics.items()
    )


_STRONG_COMPILED: Final = _compile(_STRONG)
_BROAD_COMPILED: Final = _compile(_BROAD)

_SPACES = re.compile(r"[^\S\n]+")
# One sentence: text up to a sentence end or line break, with its punctuation.
_SENTENCE = re.compile(r"[^.!?\n]+[.!?]*")

# A sentence that asks: it opens with a question word or a "can I" style verb,
# after a few filler words ("and", "quick question:"). "can you", "will you",
# "please" and the like are requests to the assistant and are not listed.
_STARTER = re.compile(
    r"^[^a-z0-9]*(?:(?:and|also|so|ok|okay|hey|hi|hello|quick question|"
    r"one more thing|y|pero|hola|oye)\b[\s,:;-]*){0,3}"
    r"(?:what|whats|how|which|who|why|when|where|is|are|does|did|"
    r"(?:can|could|may|should) (?:i|we)|do (?:i|we|they)|"
    r"will (?:the|my|they|there|i|we|it)|would (?:the|my|they|there)|am i|"
    r"tell me|explain|que|cual|cuales|cuanto|cuanta|cuantos|cuantas|como|cuando|"
    r"donde|puedo|podemos|se puede|se pueden|se permite|hay|dime|dame|aceptan|"
    r"es|son|esta|estan|tiene|tienen)\b"
)
# A request to the assistant is never a question about the course.
_REQUEST = re.compile(
    r"^[^a-z0-9]*(?:(?:please|por favor|hola|hey|ok|okay)\b[\s,]*)*"
    r"(?:can you|could you|would you|will you|are you|do you|please|help me|"
    r"i need|i want|i'd like|let's|lets|puedes|podrias|puede|"
    r"podria|quieres|ayudame|necesito|quiero|por favor)\b"
)
# "I want to know ...", "tell me ...": a question even without a question mark.
_KNOW = re.compile(
    r"\b(?:i(?: want| need| would like|'d like) to (?:know|find out|confirm)|"
    r"i wonder|tell me|let me know|find out (?:if|whether|what|how)|"
    r"(?:do|could|can|would) you (?:know|tell|check|confirm)\b[^.?!\n]{0,15}"
    r"\b(?:if|whether|what|how|me)|check (?:if|whether|what|how)|"
    r"dime|quiero saber|me pregunto)\b"
)
_FOLLOW_UP = re.compile(
    r"^[^a-z0-9]*(?:and|also|ok and|what about|how about|and what about|and for|"
    r"y|y que|y si|y las|y los|que tal|y de)\b"
)
# Characters that are neither letters nor part of a word, for counting words.
_WORD = re.compile(r"\w+")


def fold(message: str) -> str:
    """Lower-case ``message``, strip accents and invisible characters.

    ``Política`` becomes ``politica``. Format characters (soft hyphens,
    zero-width spaces, left-to-right marks) are dropped, since text pasted
    from a PDF often carries them, and typographic apostrophes become straight
    ones. Runs of spaces collapse to one; line breaks stay, because they end a
    sentence. Long input is cut to :data:`agent.guardrails.MAX_MESSAGE_CHARS`
    both before and after normalising, which can grow some characters.
    """
    folded = unicodedata.normalize("NFKD", message[:MAX_MESSAGE_CHARS].lower())
    kept = "".join(
        c
        for c in folded
        if not unicodedata.combining(c) and unicodedata.category(c) != "Cf"
    )
    kept = kept.replace("\N{RIGHT SINGLE QUOTATION MARK}", "'")
    return _SPACES.sub(" ", kept[:MAX_MESSAGE_CHARS]).strip()


def _asks(sentence: str) -> bool:
    """Report whether a folded ``sentence`` is a question, not a request."""
    if _KNOW.search(sentence):
        return True
    if _REQUEST.search(sentence):
        return False
    if _STARTER.search(sentence) or "¿" in sentence:
        return True
    words = len(_WORD.findall(sentence))
    return sentence.rstrip().endswith("?") and words <= SHORT_QUESTION_WORDS


def _sentence_topics(sentence: str) -> list[str]:
    """Return the policy topics one original-case ``sentence`` asks about."""
    folded = fold(sentence)
    if not folded:
        return []
    found = [name for name, pattern in _STRONG_COMPILED if pattern.search(folded)]
    if _asks(folded):
        found += [
            name
            for name, pattern in _BROAD_COMPILED
            if name not in found and pattern.search(folded)
        ]
    return found


def _policy_sentences(message: str) -> list[tuple[str, list[str]]]:
    """Return each sentence of ``message`` that asks a policy question, with topics."""
    matches: list[tuple[str, list[str]]] = []
    for part in _SENTENCE.findall(message[:MAX_MESSAGE_CHARS]):
        topics = _sentence_topics(part)
        if topics:
            matches.append((part.strip(), topics))
    return matches


def policy_topics(message: str) -> list[str]:
    """Return the names of the policy topics ``message`` asks about, in order."""
    return list(
        dict.fromkeys(t for _, topics in _policy_sentences(message) for t in topics)
    )


def policy_sentences(message: str) -> list[str]:
    """Return the sentences of ``message`` that ask a policy question."""
    return [sentence for sentence, _ in _policy_sentences(message)]


def is_policy_question(message: str) -> bool:
    """Report whether ``message`` asks what a course document says about a rule.

    Covers grading and weights, late work and extensions, attendance, exam
    format and coverage, dropped scores, collaboration and academic integrity,
    office hours, allowed materials, make-ups, and explicit "what does the
    syllabus say" questions, in English and Spanish.
    """
    return bool(_policy_sentences(message))


def is_follow_up(message: str) -> bool:
    """Report whether ``message`` is a short follow-up such as "and extensions?".

    A follow-up names no topic of its own, so the turn loop judges it by the
    previous student message instead. It must be a question: "Also, move my
    lab to Friday" is a new planning request, not an elliptical question.
    """
    folded = fold(message)
    return (
        folded.endswith("?")
        and len(_WORD.findall(folded)) <= FOLLOW_UP_WORDS
        and _FOLLOW_UP.search(folded) is not None
    )


def inherited_question(earlier: Sequence[str]) -> str | None:
    """Return the policy question a chain of short follow-ups leans on.

    ``earlier`` is the student's previous messages, oldest first. Walking back
    from the newest, follow-ups ("and for labs?") are skipped until a policy
    question is found (returned) or any other message ends the chain (None),
    so "late policy?", "and extensions?", "and for labs?" stay grounded.
    """
    for message in reversed(earlier):
        if is_policy_question(message):
            return message
        if not is_follow_up(message):
            return None
    return None


def has_saved_documents(ctx: ToolContext) -> bool:
    """Report whether the student's workspace has anything a search could read."""
    return bool(document_pieces(ctx.owner))


def _visible(text: str) -> str:
    """Drop invisible format characters (soft hyphens, zero-width spaces).

    The search tokenizer would split a word at one, so a question that the
    classifier recognised would find nothing.
    """
    return "".join(c for c in text if unicodedata.category(c) != "Cf")


def search_for(ctx: ToolContext, message: str, context: str = "") -> ToolOutcome:
    """Run ``search_documents`` on the student's question, as the server.

    The query is the sentences that asked the policy question (so pasted text
    before them is not searched for), or the start of the message when only a
    follow-up carried the policy flag. For a follow-up, ``context`` is the
    policy question it leans on, whose words (such as the course) are searched
    for too. The call goes through :func:`agent.tools.run_tool`, so it
    validates, sets the turn's passages and flags untrusted text exactly as a
    model-made call.
    """
    asked = " ".join(policy_sentences(message)) or message
    if context:
        asked = f"{asked} {' '.join(policy_sentences(context))}"
    query = _SPACES.sub(" ", _visible(asked)).strip()[:MAX_QUERY_CHARS]
    return run_tool(ctx, "search_documents", json.dumps({"query": query}))

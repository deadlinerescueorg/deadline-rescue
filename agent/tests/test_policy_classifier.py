"""The course-policy question classifier: catches policy questions, spares planning.

The classifier is a deterministic list of named patterns, so every decision can
be explained (:func:`agent.policy.policy_topics`). These tests pin its two
error rates: policy questions it must catch, ordinary planning messages it must
leave alone, and a timing bound for hostile input.
"""

import time
import unittest

from agent.policy import (
    inherited_question,
    is_follow_up,
    is_policy_question,
    policy_sentences,
    policy_topics,
)

SOFT_HYPHEN = "\N{SOFT HYPHEN}"
ZERO_WIDTH_SPACE = "\N{ZERO WIDTH SPACE}"

# Questions about what a course document says, in English and Spanish.
POLICY_QUESTIONS = (
    # Grading and weights.
    "What is the grading policy for COMS 4995?",
    "How is this course graded?",
    "How much is the final worth?",
    "What percent of my grade is the midterm?",
    "What are the grade weights for homework and exams?",
    "What's the grading scale?",
    "Is the final worth 40% of the course?",
    # Late work and extensions.
    "What is the late policy?",
    "Can I submit late if I lose points?",
    "How much is the late penalty per day?",
    "Do they accept late work?",
    "Is there an extension policy for homework?",
    "Can I get an extension on the project?",
    "Are extensions allowed in this class?",
    # Attendance.
    "Is attendance mandatory?",
    "Do I have to attend lectures?",
    "What does the attendance policy say?",
    # Exam format and coverage.
    "Is the final cumulative?",
    "What's on the midterm?",
    "What does the final cover?",
    "Is the exam open book?",
    "What is the exam format?",
    # Dropped scores.
    "Do they drop the lowest quiz score?",
    "Is my lowest homework grade dropped?",
    # Collaboration and integrity.
    "Can I work with a partner on the problem sets?",
    "What is the academic integrity policy?",
    "Is collaboration allowed on the lab?",
    # Office hours and materials.
    "When are office hours?",
    "What time are the professor's office hours?",
    "Can I bring a calculator to the exam?",
    "Are notes allowed during the final?",
    # Explicit syllabus questions.
    "What does the syllabus say about regrades?",
    "According to the syllabus, how many absences are allowed?",
    # Spanish.
    "¿El final es acumulativo?",
    "¿Cuál es la política de entregas tardías?",
    "¿Cómo se califica el curso?",
    "¿Cuánto vale el examen final?",
    "¿La asistencia es obligatoria?",
    "¿Se puede entregar tarde la tarea?",
    "¿Cuándo son las horas de oficina?",
    "¿Qué dice el sílabo sobre el plagio?",
    "¿Se permite usar calculadora en el examen?",
    "¿Hay política de prórroga para los trabajos?",
    "¿Se elimina la nota más baja?",
    "¿Qué entra en el examen parcial?",
    # Paraphrases an independent review found the first patterns missed.
    "What's the final worth?",
    "What percent is the final?",
    "Is the final comprehensive?",
    "Is the exam open note?",
    "How many classes can I miss?",
    "Is lecture mandatory?",
    "Do we get a curve?",
    "What's the penalty for being late?",
    "How many points do I lose if I turn it in a day late?",
    "Will the prof give me an extension?",
    "What if I miss the exam?",
    "Can we use ChatGPT for the essay?",
    "Is there extra credit?",
    "When are office hrs?",
    "What's the late-work policy?",
    "Quick question: is attendance counted toward the grade?",
    "I want to know whether late homework is accepted.",
    "Tell me the grading breakdown.",
    "¿Aceptan tareas tarde?",
    "¿Cuántas faltas puedo tener?",
    "¿Qué pasa si entrego tarde?",
    "¿Hay prórroga para el proyecto?",
    "Do you know whether attendance is mandatory?",
)

# Everyday planning requests that must never trigger a document search.
PLANNING_MESSAGES = (
    "Move my lab to Friday.",
    "How's my week looking?",
    "What should I work on tomorrow?",
    "Plan my week.",
    "Replan around my dentist appointment on Thursday.",
    "I'm running late on my essay, can you replan?",
    "Add a study block for the final exam on Dec 12.",
    "When is my midterm?",
    "Log 45 minutes on the lab report.",
    "Set my daily limit to 3 hours.",
    "Block off Friday afternoon for office hours.",
    "I missed my study session this morning.",
    "Draft an email asking my professor for an extension.",
    "Make the history paper due Dec 4 at 5 pm.",
    "Can you extend my study session by 30 minutes?",
    "Show me my approved plan.",
    "Export my calendar.",
    "I can't attend the review session on Friday, please replan.",
    "Which assignment is due first?",
    "Give me a head start on the chemistry lab.",
    "Is my plan feasible?",
    "Why did you schedule the essay on Sunday?",
    "Dismiss that proposal.",
    "Apply the change to my daily limit.",
    "I got a good grade on the lab, thanks!",
    "Remind me which tasks are left.",
    "Can I start a little later tomorrow?",
    "I have a group project meeting on Tuesday, block it.",
    "Study for the midterm on Monday and Tuesday.",
    "Cancel my session on Saturday.",
    "I'm tired, make Sunday lighter.",
    "How many hours do I have left this week?",
    "Thanks, that looks good!",
    "Parse this assignment: Essay 2 due Dec 4, 2026 at 5:00 pm",
    "Hola, ¿cómo va mi semana?",
    "Mueve mi laboratorio al viernes.",
    "Tengo un examen el lunes, ¿puedes planificar mi semana?",
    "Agrega una sesión de estudio para el final.",
    "¿Qué debo hacer mañana?",
    "Registra 45 minutos en el informe de laboratorio.",
    "Cambia mi límite diario a 3 horas.",
    "Bloquea el viernes por la tarde para las horas de oficina.",
    "Llego tarde a mi sesión de estudio, ¿puedes replanificar?",
    "Muéstrame mi plan aprobado.",
    "Exporta mi calendario.",
    "No puedo asistir a la reunión del viernes, replanifica por favor.",
    "Gracias, se ve bien.",
    # Planning messages that use policy words, found by an independent review.
    "I submitted the essay late yesterday, mark it done.",
    "The project is worth 30% so put it first.",
    "This counts for 20% of my grade, so make it high priority.",
    "I have to attend a wedding on Saturday, block the whole day.",
    "I'm collaborating with Sam on the lab, block Tuesday.",
    "I need to retake the online quiz tonight.",
    "Drop the lowest priority task from this week.",
    "Can you drop the lowest priority task from this week?",
    "When should I go to office hours to ask about the lab?",
    "Can you draft an extension email for my professor?",
    "Can you help me study for the cumulative final?",
    "Is it worth studying tonight?",
    "What's on my exam schedule?",
    "Can I have a cheat day on Saturday?",
    "I have two late assignments, replan please.",
    "Study the exam format tonight and the open book part tomorrow.",
    "Tengo una prórroga hasta el lunes, actualiza la fecha.",
    "Faltar a clase el lunes, bloquea la mañana.",
    "Necesito copiar mis apuntes.",
    "¿Puedes bloquear mi lunes para el examen acumulativo?",
    "Can you block Friday for an absence I already know about?",
    "Also, move my lab to Friday.",
)


class ClassifierTests(unittest.TestCase):
    """Catch rate and false-positive rate on fixed message lists."""

    def test_list_sizes(self) -> None:
        """The lists are large enough to mean something."""
        self.assertGreaterEqual(len(POLICY_QUESTIONS), 30)
        self.assertGreaterEqual(len(PLANNING_MESSAGES), 40)

    def test_policy_questions_are_caught(self) -> None:
        """Every policy question is classified as one."""
        missed = [m for m in POLICY_QUESTIONS if not is_policy_question(m)]
        self.assertEqual(missed, [])

    def test_planning_messages_are_not_policy(self) -> None:
        """No ordinary planning message is classified as a policy question."""
        flagged = {
            m: policy_topics(m) for m in PLANNING_MESSAGES if is_policy_question(m)
        }
        self.assertEqual(flagged, {})

    def test_decision_is_explainable(self) -> None:
        """The classifier names the rule that matched."""
        self.assertEqual(policy_topics("What is the late policy?"), ["late work"])
        self.assertEqual(policy_topics("Move my lab to Friday."), [])

    def test_accents_and_case_do_not_matter(self) -> None:
        """Folding makes ``Política`` and ``POLITICA`` the same word."""
        for message in (
            "POLÍTICA DE ENTREGAS TARDÍAS?",
            "politica de entregas tardias",
        ):
            self.assertTrue(is_policy_question(message), message)

    def test_invisible_characters_do_not_hide_a_question(self) -> None:
        """Soft hyphens and zero-width spaces pasted from a PDF are ignored."""
        for message in (
            f"What is the la{SOFT_HYPHEN}te pol{ZERO_WIDTH_SPACE}icy?",
            f"Is the fi{ZERO_WIDTH_SPACE}nal cumulative?",
        ):
            self.assertTrue(is_policy_question(message), message)

    def test_a_policy_question_after_pasted_text_is_found(self) -> None:
        """The question can follow a lot of pasted text."""
        message = "Homework 1 due Dec 10. " * 150 + "What is the late policy?"
        self.assertTrue(is_policy_question(message[-4000:]))

    def test_matching_sentences_are_the_search_query(self) -> None:
        """Only the sentences that ask the policy question are searched for."""
        message = "Plan my week. What is the late policy for CHEM 101? Thanks!"
        self.assertEqual(
            policy_sentences(message), ["What is the late policy for CHEM 101?"]
        )
        self.assertEqual(policy_sentences("Plan my week."), [])

    def test_short_follow_ups_are_recognised(self) -> None:
        """A follow-up like 'and what about extensions?' leans on the last question."""
        for message in (
            "and what about extensions?",
            "What about the final?",
            "Y las prórrogas?",
        ):
            self.assertTrue(is_follow_up(message), message)
        for message in (
            "Move my lab to Friday.",
            "Also, move my lab to Friday.",
            "What about moving my lab to Friday and replanning everything after it?",
        ):
            self.assertFalse(is_follow_up(message), message)

    def test_a_chain_of_follow_ups_leans_on_the_first_question(self) -> None:
        """Follow-ups are skipped until a policy question, or another message."""
        question = "What is the late policy for CHEM 101?"
        self.assertEqual(
            inherited_question([question, "and extensions?", "and for labs?"]),
            question,
        )
        self.assertIsNone(
            inherited_question([question, "Move my lab to Friday.", "and for labs?"])
        )
        self.assertIsNone(inherited_question([]))

    def test_empty_and_blank_messages(self) -> None:
        """Nothing to classify means not a policy question."""
        for message in ("", "   ", "\n\n"):
            self.assertFalse(is_policy_question(message))


class RedosTests(unittest.TestCase):
    """Hostile input classifies in about linear time."""

    LIMIT_SECONDS = 0.5

    def timed(self, message: str) -> float:
        """Return how long classifying ``message`` takes."""
        started = time.perf_counter()
        is_policy_question(message)
        policy_sentences(message)
        return time.perf_counter() - started

    def test_repetitive_and_near_miss_input_is_fast(self) -> None:
        """Repeated keywords, long gaps and no-match filler stay under the bound."""
        size = 4_000
        attacks = (
            "late " * (size // 5),
            "a" * size,
            "what does the " * (size // 14),
            "can i " + "x " * (size // 2),
            "how is " + "the " * (size // 4) + "graded",
            "office " * (size // 7),
            "a " * (size // 2) + "attendance",
            "¿" * size,
            "é" * size,
            "worth " * (size // 6),
            ("grade " + "z" * 30 + " ") * (size // 37),
            " " * size + "?",
            "\N{ARABIC LIGATURE SALLALLAHOU ALAYHE WASALLAM}" * size,
            "a. " * (size // 3),
            "what is the late " * (size // 17),
            SOFT_HYPHEN * size,
            "is the exam? " * (size // 13),
            "what's on the " * (size // 14),
        )
        for attack in attacks:
            self.assertLess(self.timed(attack), self.LIMIT_SECONDS, attack[:30])

    def test_time_grows_linearly(self) -> None:
        """Doubling a near-miss input does not much more than double the time."""
        unit = "can i get an " + "x " * 20
        small = max(self.timed(unit * 40), 1e-4)
        large = self.timed(unit * 160)
        self.assertLess(large / small, 4 * 6)


if __name__ == "__main__":
    unittest.main()

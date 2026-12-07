"""Spanish support in chat: language choice, fixed messages, scripted turns."""

import string
import unittest
from typing import Any

from agent import messages
from agent.guardrails import SYSTEM_PROMPT
from agent.llm import ModelErrorKind
from agent.messages import LANGUAGE_HEADER, choose_language, text
from agent.sources import UNVERIFIED_QUOTE, neutralise_quotes
from agent.tests.test_agent_api import WINDOW, AgentHarness, assignment, call, say
from agent.tests.test_agent_sources import POLICY


class ChooseLanguageTests(unittest.TestCase):
    """Explicit setting, heuristic, and the English default."""

    def test_explicit_setting_wins(self) -> None:
        """A language tag overrides what the message looks like."""
        self.assertEqual(choose_language("When is it due?", "es-MX"), "es")
        self.assertEqual(choose_language("¿Cuándo es la entrega?", "en-US"), "en")
        self.assertEqual(choose_language("hello", "fr"), "en")

    def test_auto_or_empty_falls_back_to_the_message(self) -> None:
        """No usable setting means the heuristic decides."""
        spanish = "¿Cuál es la política de entregas tardías?"
        self.assertEqual(choose_language(spanish, "auto"), "es")
        self.assertEqual(choose_language(spanish, ""), "es")
        self.assertEqual(choose_language(spanish, None), "es")

    def test_clear_spanish_is_detected(self) -> None:
        """Stopwords, accents and inverted marks all count."""
        for message in (
            "Necesito terminar la tarea de química para el viernes",
            "Hola, ¿puedes ayudarme con mi plan?",
            "¡Gracias!",
            "Tengo un examen mañana y no he estudiado",
        ):
            self.assertEqual(choose_language(message), "es", message)

    def test_english_short_and_mixed_default_to_english(self) -> None:
        """Unsure means English."""
        for message in (
            "",
            "ok",
            "hola",
            "Plan it",
            "What is the late policy?",
            "Can you help with my tarea de química?",
            "I finished the lab report today",
        ):
            self.assertEqual(choose_language(message), "en", message)


class CatalogTests(unittest.TestCase):
    """Both languages cover the same messages, and Spanish is Spanish."""

    def test_catalogs_have_the_same_keys_and_fields(self) -> None:
        """A missing key or placeholder would crash a student's turn."""
        self.assertEqual(messages._EN.keys(), messages._ES.keys())
        for key in messages._EN:
            self.assertEqual(
                sorted(_fields(messages._EN[key])),
                sorted(_fields(messages._ES[key])),
                key,
            )

    def test_each_fixed_message_in_spanish(self) -> None:
        """Every server-written message differs from English and has no English tail."""
        for key in messages._EN.keys() - {"model_failure"}:  # pure placeholders
            self.assertNotEqual(messages._EN[key], messages._ES[key], key)
        self.assertTrue(
            text("es", "not_found_core").startswith("No encontré eso en los documentos")
        )
        self.assertIn("Mientras tanto", text("es", "not_found_tail"))
        self.assertEqual(
            text("es", "no_changes"), "No cambié tu plan ni tus registros."
        )
        self.assertIn("Esto tardó", text("es", "timed_out", changes="x"))
        self.assertIn("una cosa a la vez", text("es", "step_limit", changes="x"))
        self.assertIn("espacio de trabajo", text("es", "memory_blocked"))
        self.assertEqual(
            messages.proposal_status("es", "applied"), "Esa propuesta ya está aplicada."
        )
        self.assertEqual(
            messages.proposal_status("en", "applied"),
            "That proposal is already applied.",
        )

    def test_model_failures_in_spanish(self) -> None:
        """Each provider-neutral failure kind has a Spanish message."""
        for kind in ModelErrorKind:
            if kind is ModelErrorKind.REJECTED:
                self.assertEqual(messages.model_error("es", kind.value, "raw"), "raw")
                continue
            self.assertNotEqual(messages.model_error("es", kind.value, "raw"), "raw")
            self.assertEqual(messages.model_error("en", kind.value, "raw"), "raw")

    def test_byok_errors_in_spanish(self) -> None:
        """The key header errors are translated; unknown text is left alone."""
        for english in messages._BYOK_ES:
            self.assertNotEqual(messages.byok_error("es", english), english)
            self.assertEqual(messages.byok_error("en", english), english)
        self.assertEqual(messages.byok_error("es", "other"), "other")

    def test_unverified_quote_marker_in_spanish(self) -> None:
        """A removed quote is explained in the student's language."""
        out = neutralise_quotes(
            'Dice "Las tareas tardías no pierden nada, nunca."', [], "es"
        )
        self.assertEqual(out, f"Dice {text('es', 'unverified_quote')}")
        self.assertNotEqual(out, f"Dice {UNVERIFIED_QUOTE}")

    def test_prompt_has_the_reply_language_rule(self) -> None:
        """The model is told to answer in the student's language, quotes verbatim."""
        self.assertIn("same language the student writes in", SYSTEM_PROMPT)
        self.assertIn("exactly as written", SYSTEM_PROMPT)


def _fields(template: str) -> list[str]:
    """List the ``{placeholders}`` of a catalog entry."""
    return [f for _, f, _, _ in string.Formatter().parse(template) if f]


class SpanishTurnTests(AgentHarness):
    """Scripted chat turns in Spanish, end to end."""

    def chat_es(self, message: str, **headers: str) -> dict[str, Any]:
        """Send a Spanish message, optionally with the language header."""
        response = self.client.post(
            "/api/agent/chat", data={"message": message, **WINDOW}, headers=headers
        )
        self.assertEqual(response.status_code, 200, response.text)
        result: dict[str, Any] = response.json()
        return result

    def test_not_found_reply_is_spanish(self) -> None:
        """No grounded passage: the fixed reply is Spanish and the guess dropped."""
        self.confirm(assignment(excerpt=POLICY))
        self.script(
            call("search_documents", {"query": "estacionamiento"}),
            say("El estacionamiento es gratis."),
        )
        result = self.chat_es("¿Dónde puedo estacionarme en el campus?")
        self.assertEqual(
            result["reply"],
            text("es", "not_found_core") + text("es", "not_found_tail"),
        )

    def test_not_found_with_changes_uses_spanish_summary(self) -> None:
        """The "meanwhile" summary and its items are Spanish."""
        self.confirm(assignment(excerpt=POLICY))
        self.script(
            call("search_documents", {"query": "estacionamiento"}),
            call("generate_plan"),
            say("El estacionamiento es gratis."),
        )
        result = self.chat_es("¿Dónde puedo estacionarme? Y arma mi plan, por favor")
        self.assertTrue(result["reply"].startswith(text("es", "not_found_core")))
        self.assertIn("Mientras tanto, esto quedó listo", result["reply"])
        self.assertIn("un nuevo horario preparado", result["reply"])
        self.assertNotIn("drafted", result["reply"])

    def test_removed_quote_is_spanish(self) -> None:
        """An invented quotation is replaced by the Spanish marker.

        The message is not a policy question: a policy question with nothing
        verified gets the whole not-found reply instead (see
        ``test_agent_policy_guard``).
        """
        self.confirm(assignment(excerpt=POLICY))
        self.script(say('El plan dice "Las entregas tardías son gratis para siempre."'))
        result = self.chat_es("Cuéntame cómo va mi semana, por favor")
        self.assertIn(text("es", "unverified_quote"), result["reply"])
        self.assertNotIn("gratis para siempre", result["reply"])

    def test_explicit_header_selects_spanish_for_a_plain_message(self) -> None:
        """The UI's language header applies even to a message with no signal."""
        self.confirm(assignment(excerpt=POLICY))
        self.script(call("search_documents", {"query": "parking"}), say("Free."))
        result = self.chat_es("parking?", **{LANGUAGE_HEADER: "es-419"})
        self.assertIn("No encontré eso", result["reply"])

    def test_english_turn_is_unchanged(self) -> None:
        """English stays English."""
        self.confirm(assignment(excerpt=POLICY))
        self.script(call("search_documents", {"query": "parking"}), say("Free."))
        result = self.chat("Where do I park?")
        self.assertIn("I couldn't find that", result["reply"])

    def test_stale_proposal_message_is_spanish(self) -> None:
        """An unknown proposal is reported in the header's language."""
        response = self.client.post(
            "/api/agent/proposals/nope/dismiss",
            json={},
            headers={LANGUAGE_HEADER: "es"},
        )
        self.assertEqual(response.status_code, 404, response.text)
        self.assertEqual(response.json()["detail"], text("es", "proposal_unavailable"))

    def test_missing_key_error_is_spanish(self) -> None:
        """A BYOK error is localized from the header alone."""
        response = self.client.post(
            "/api/agent/key/test", headers={LANGUAGE_HEADER: "es"}
        )
        self.assertEqual(response.status_code, 400, response.text)
        self.assertIn("Agrega tu propia clave", response.json()["detail"])


if __name__ == "__main__":
    unittest.main()

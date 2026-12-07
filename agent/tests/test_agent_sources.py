"""Quoted-source answers: retrieval, verbatim validation, not-found, injection."""

import unittest
from typing import Any

from fastapi.testclient import TestClient

from agent.messages import text as message_text
from agent.sources import (
    NOT_FOUND_CORE,
    NOT_FOUND_REPLY,
    UNVERIFIED_QUOTE,
    Passage,
    neutralise_quotes,
    quote_page,
    search_passages,
    validate_quote,
)
from agent.tests.test_agent_api import (
    INJECTION,
    TASK_ID,
    AgentHarness,
    Step,
    assignment,
    call,
    say,
)
from intake.library import cut, excerpt_pieces

POLICY = (
    "Late Policy\n"
    "Assignments submitted after the deadline lose 10% per day, up to three days.\n"
    "After three days no credit is given.\n"
    "Exams\n"
    "The final exam is cumulative and covers all lectures."
)
OTHER_ID = "0b6a2f1e-3a4b-4c55-9a0b-0f6a6a4a1111"


def task(
    excerpt: str, course: str = "COMS 4995", source: str = "syllabus.pdf"
) -> dict[str, Any]:
    """A saved-assignment row as ``planning_inputs`` returns it."""
    return {"excerpt": excerpt, "course": course, "source": source, "page": 2}


class SearchTests(unittest.TestCase):
    """Passage search reuses the shared keyword retrieval."""

    def test_finds_policy_with_alias_and_typo(self) -> None:
        """Typos are corrected and passages carry their source and page."""
        (hit, *_) = search_passages(
            excerpt_pieces([task(POLICY)]), "whats the late " + "pol" + "cy for 4995"
        )
        self.assertIn("lose 10% per day", hit.text)
        self.assertEqual((hit.source, hit.page, hit.id), ("syllabus.pdf", 2, "p1"))

    def test_course_filter_ignores_case_and_spacing(self) -> None:
        """A course filter keeps only that course."""
        rows = [
            task(POLICY),
            task("Late work is never accepted.", "HIST 210"),
            task("Late work is free.", "MCOMS 49950"),
        ]
        found = search_passages(excerpt_pieces(rows, "coms4995"), "late")
        self.assertEqual({p.course for p in found}, {"COMS 4995"})

    def test_first_id_keeps_ids_unique(self) -> None:
        """A later search can number passages after earlier ones."""
        (hit, *_) = search_passages(excerpt_pieces([task(POLICY)]), "late", first_id=4)
        self.assertEqual(hit.id, "p4")

    def test_nothing_matches(self) -> None:
        """An unrelated question finds nothing; a stopword-only one too."""
        self.assertEqual(
            search_passages(excerpt_pieces([task(POLICY)]), "mitochondria"), []
        )
        self.assertEqual(
            search_passages(excerpt_pieces([task(POLICY)]), "what is the"), []
        )

    def test_cut_slices_long_lines(self) -> None:
        """Long text is cut into bounded passages."""
        self.assertTrue(all(len(p) <= 700 for p in cut("word " * 500)))
        self.assertEqual(cut(""), [])


class NeutraliseTests(unittest.TestCase):
    """Unbacked quotation marks are replaced, whatever their shape."""

    def test_multiline_and_ligature_quotes_are_caught(self) -> None:
        """A quote split over lines, or short raw but long folded, is replaced."""
        for text in ('He said "Late work is\nfree forever."', 'See "oﬃce hours".'):
            self.assertIn(UNVERIFIED_QUOTE, neutralise_quotes(text, []))

    def test_short_scare_quotes_stay(self) -> None:
        """Quoted words under 12 characters are not citations."""
        self.assertEqual(neutralise_quotes('A "short" one.', []), 'A "short" one.')


class ValidationTests(unittest.TestCase):
    """A quote must appear verbatim in the stored document."""

    passage = Passage("p1", "s.pdf", 1, "C", "x", "Late work loses 10% per day.\nOk.")

    def test_verbatim_and_folded_quotes_pass(self) -> None:
        """Whitespace and line-break differences do not matter."""
        self.assertTrue(validate_quote(self.passage, "Late work loses 10% per day."))
        self.assertTrue(validate_quote(self.passage, "Late  work\nloses 10%"))

    def test_altered_short_or_long_quotes_fail(self) -> None:
        """A changed word, a stub or an essay is dropped."""
        self.assertFalse(validate_quote(self.passage, "Late work loses 20% per day."))
        self.assertFalse(validate_quote(self.passage, "Late work"))
        self.assertFalse(validate_quote(self.passage, "Late work loses " * 80))


SYLLABUS = (
    "COMS W4995 Applied Machine Learning\n"
    "Late Policy\n"
    "Work submitted after the deadline loses ten percent per day, up to three days.\n"
    "Exams\n"
    "The final exam is cumulative and covers every lecture.\n"
    + "".join(f"Week {n}: lecture and discussion.\n" for n in range(1, 21))
    + "Homework 1 due Dec 10, 2026 at 5 PM\n"
)


class FullDocumentTests(AgentHarness):
    """Questions are answered from the whole saved document."""

    def upload(self, client: TestClient | None = None) -> list[dict[str, Any]]:
        """Parse the syllabus and confirm its drafts, as the browser does."""
        client = client or self.client
        drafts: list[dict[str, Any]] = client.post(
            "/api/intake/parse/text",
            json={"text": SYLLABUS, "timezone": "UTC"},
            headers={"X-Requested-With": "deadline-rescue"},
        ).json()
        tasks = [
            {
                **d,
                "id": OTHER_ID if client is not self.client else d["id"],
                "minutes": 60,
            }
            for d in drafts
        ]
        client.post(
            "/api/intake/confirm", json={"timezone": "UTC", "tasks": tasks}
        ).raise_for_status()
        return drafts

    def test_late_policy_outside_every_excerpt_is_cited(self) -> None:
        """The policy is not in the assignment's excerpt, yet is found and quoted."""
        (draft,) = self.upload()
        self.assertNotIn("ten percent", draft["excerpt"])
        quote = "loses ten percent per day, up to three days"
        self.script(
            call("search_documents", {"query": "what is the late policy"}),
            call("cite_quotes", {"quotes": [{"passage": "p1", "quote": quote}]}),
            say("Ten percent a day for up to three days."),
        )
        result = self.chat("What is the late policy for COMS 4995?")
        (citation,) = result["citations"]
        self.assertEqual(citation["quote"], quote)
        self.assertEqual(citation["course"], draft["course"])

    def test_quote_is_checked_against_the_full_text(self) -> None:
        """A quote from another part of the document passes; an invented one fails."""
        self.upload()
        self.script(
            call("search_documents", {"query": "late policy"}),
            call(
                "cite_quotes",
                {
                    "quotes": [
                        {
                            "passage": "p1",
                            "quote": "final exam is cumulative and covers",
                        },
                        {"passage": "p1", "quote": "the final exam is open book"},
                    ]
                },
            ),
            say("The final is cumulative."),
        )
        result = self.chat("Is the final cumulative?")
        self.assertEqual(
            [c["quote"] for c in result["citations"]],
            ["final exam is cumulative and covers"],
        )

    def test_second_search_gets_new_passage_ids(self) -> None:
        """A later search in the same turn does not reuse earlier ids."""
        self.upload()
        model = self.script(
            call("search_documents", {"query": "late policy"}),
            call("search_documents", {"query": "final exam cumulative"}, "b"),
            say("Done."),
        )
        self.chat("Late policy and final exam?")
        first, second = model.tool_results()[:2]
        self.assertIn('"passage": "p1"', first)
        self.assertNotIn('"passage": "p1"', second)

    def test_other_students_full_text_is_invisible(self) -> None:
        """Another workspace's saved syllabus is never searched."""
        other = self.new_client()
        self.upload(other)
        model = self.script(
            call("search_documents", {"query": "late policy"}), say("Nothing.")
        )
        result = self.chat("Late policy?")
        # This workspace has no document of its own: the reply asks for one.
        self.assertNotIn("ten percent", model.tool_results()[0])
        self.assertEqual(result["reply"], message_text("en", "no_documents"))

    def test_deleted_document_is_no_longer_searched(self) -> None:
        """Deleting a saved document removes it from question answering."""
        self.upload()
        (saved,) = self.client.get("/api/intake/documents").json()
        self.client.delete(f"/api/intake/documents/{saved['id']}").raise_for_status()
        model = self.script(
            call("search_documents", {"query": "late policy"}), say("Nothing.")
        )
        result = self.chat("What is the late policy?")
        self.assertNotIn("ten percent", model.tool_results()[0])
        self.assertEqual(result["reply"], NOT_FOUND_REPLY)
        self.assertEqual(result["citations"], [])


class QuotePageTests(unittest.TestCase):
    """A citation names the page the quote is on, not the page of the passage."""

    passage = Passage(
        "p1",
        "s.pdf",
        1,
        "C",
        "Page one text.",
        "Page one text.\nLate work loses ten percent per day.",
        ((1, "Page one text."), (2, "Late work loses ten percent per day.")),
    )

    def test_quote_in_passage_keeps_its_page(self) -> None:
        """A quote inside the cited passage is on the passage's page."""
        self.assertEqual(quote_page(self.passage, "Page one text."), 1)

    def test_quote_from_another_page_gets_that_page(self) -> None:
        """A valid quote cited through the wrong passage is attributed correctly."""
        self.assertEqual(quote_page(self.passage, "loses ten percent per day"), 2)

    def test_quote_across_a_page_break_uses_where_it_starts(self) -> None:
        """A quote spanning pages is attributed to the page it begins on."""
        self.assertEqual(
            quote_page(self.passage, "Page one text. Late work loses ten percent"), 1
        )


class QuotedAnswerTests(AgentHarness):
    """The full chat turn with a scripted model."""

    def ask(
        self, *steps: Step, message: str = "What is the late policy for CHEM 101?"
    ) -> dict[str, Any]:
        """Confirm a syllabus excerpt, script the model and ask a question."""
        self.confirm(assignment(excerpt=POLICY))
        self.script(*steps)
        return self.chat(message)

    def test_grounded_answer_returns_validated_citations_only(self) -> None:
        """Good quotes are returned with their source; a forged one is dropped."""
        good = "lose 10% per day, up to three days"
        result = self.ask(
            call("search_documents", {"query": "late policy"}),
            call(
                "cite_quotes",
                {
                    "quotes": [
                        {"passage": "p1", "quote": good},
                        {"passage": "p1", "quote": "Late work is always free."},
                        {"passage": "p9", "quote": good},
                    ]
                },
            ),
            say("Late work loses 10% a day for up to three days."),
        )
        self.assertEqual(result["outcome"], "answer")
        (citation,) = result["citations"]
        self.assertEqual(citation["quote"], good)
        self.assertEqual(
            (citation["source"], citation["page"], citation["course"]),
            ("lab.pdf", 1, "CHEM 101"),
        )
        self.assertIn("10%", result["reply"])

    def test_citations_survive_a_history_reload(self) -> None:
        """Reloading the page returns the quotes with the assistant message."""
        good = "lose 10% per day, up to three days"
        self.ask(
            call("search_documents", {"query": "late policy"}),
            call("cite_quotes", {"quotes": [{"passage": "p1", "quote": good}]}),
            say("Late work loses 10% a day."),
        )
        user, assistant = self.client.get("/api/agent/history").json()["messages"]
        self.assertEqual(user["citations"], [])
        self.assertEqual([c["quote"] for c in assistant["citations"]], [good])
        self.assertEqual(assistant["citations"][0]["source"], "lab.pdf")

    def test_nothing_found_says_so_without_guessing(self) -> None:
        """No passage: the fixed not-found reply replaces any model guess."""
        self.confirm(assignment(excerpt=POLICY))
        self.script(
            call("search_documents", {"query": "parking permits"}),
            say("Parking is free on weekends."),
        )
        result = self.chat("Where do I park?")
        self.assertEqual(result["reply"], NOT_FOUND_REPLY)
        self.assertEqual(result["citations"], [])

    def test_plan_in_same_turn_does_not_bypass_not_found(self) -> None:
        """An unsupported answer is replaced, but the finished plan is kept."""
        self.confirm(assignment(excerpt=POLICY))
        self.script(
            call("search_documents", {"query": "parking permits"}),
            call("generate_plan"),
            say("Parking is free on weekends."),
        )
        result = self.chat("Where do I park? Also plan.")
        self.assertTrue(result["reply"].startswith(NOT_FOUND_CORE))
        self.assertNotIn("Parking is free", result["reply"])
        self.assertNotIn("rest of your plan", result["reply"])
        self.assertIn("drafted a new schedule", result["reply"])
        self.assertEqual(result["outcome"], "plan")
        self.assertIsNotNone(result["plan"])

    def test_proposal_in_same_turn_is_kept_with_not_found(self) -> None:
        """A waiting proposal is still confirmed after the not-found sentence."""
        self.confirm(assignment(excerpt=POLICY))
        self.script(
            call("search_documents", {"query": "parking permits"}),
            call("propose_progress", {"task_id": TASK_ID, "minutes": 30}, "pp"),
            say("Parking is free on weekends."),
        )
        result = self.chat("Where do I park? Also log 30 minutes.")
        self.assertTrue(result["reply"].startswith(NOT_FOUND_CORE))
        self.assertIn("1 proposal waiting for you", result["reply"])
        self.assertNotIn("Parking is free", result["reply"])
        self.assertEqual(len(result["proposals"]), 1)

    def test_cite_quotes_alone_with_no_verified_quote_is_not_found(self) -> None:
        """Skipping search but calling cite_quotes cannot dodge not-found."""
        result = self.ask(
            call(
                "cite_quotes", {"quotes": [{"passage": "p1", "quote": "No late work."}]}
            ),
            say("Late work is never accepted."),
        )
        self.assertEqual(result["reply"], NOT_FOUND_REPLY)

    def test_made_up_quote_without_any_tool_is_neutralised(self) -> None:
        """A quotation the model invents with no tools is not shown as a quote."""
        result = self.ask(
            say('The handout says "Late work is free forever, no questions asked."'),
            message="Tell me about my lab report.",
        )
        self.assertNotIn("free forever", result["reply"])
        self.assertIn(UNVERIFIED_QUOTE, result["reply"])

    def test_made_up_policy_answer_without_any_tool_is_not_found(self) -> None:
        """A policy question answered with an invented quote gets the fixed reply."""
        result = self.ask(
            say('The syllabus says "Late work is free forever, no questions asked."'),
            say("It says late work is free forever."),
        )
        self.assertEqual(result["reply"], NOT_FOUND_REPLY)
        self.assertEqual(result["citations"], [])
        searches = [a for a in result["actions"] if a["name"] == "search_documents"]
        self.assertEqual(len(searches), 1)

    def test_unrelated_verified_quote_does_not_launder_a_made_up_one(self) -> None:
        """Only quotes among this turn's citations survive in the reply."""
        good = "lose 10% per day, up to three days"
        result = self.ask(
            call("search_documents", {"query": "late policy"}),
            call("cite_quotes", {"quotes": [{"passage": "p1", "quote": good}]}),
            say(
                f'Late work: "{good}". '
                "Also \u201cThe final is open book for everyone\u201d."
            ),
        )
        self.assertIn(good, result["reply"])
        self.assertNotIn("open book", result["reply"])
        self.assertIn(UNVERIFIED_QUOTE, result["reply"])

    def test_short_quoted_words_are_left_alone(self) -> None:
        """Scare quotes under 12 characters are not treated as citations."""
        result = self.ask(
            say('Do not "panic" about it.'), message="I feel behind on my lab."
        )
        self.assertEqual(result["reply"], 'Do not "panic" about it.')

    def test_citation_shows_the_stored_text_not_the_folded_text(self) -> None:
        """A non-ASCII character in the document is shown as stored."""
        self.confirm(assignment(excerpt="Late work earns \u00bd  credit\nper day."))
        self.script(
            call("search_documents", {"query": "late work credit"}),
            call(
                "cite_quotes",
                {
                    "quotes": [
                        {"passage": "p1", "quote": "Late work earns \u00bd credit"}
                    ]
                },
            ),
            say("Half credit."),
        )
        result = self.chat("Late work credit?")
        self.assertEqual(
            [c["quote"] for c in result["citations"]],
            ["Late work earns \u00bd credit"],
        )

    def test_second_search_does_not_overwrite_earlier_ids(self) -> None:
        """Passage ids stay unique across searches in one turn."""
        self.confirm(assignment(excerpt=POLICY))
        result_steps = (
            call("search_documents", {"query": "late policy"}),
            call("search_documents", {"query": "final exam cumulative"}, "b"),
            call(
                "cite_quotes",
                {"quotes": [{"passage": "p1", "quote": "lose 10% per day"}]},
                "q",
            ),
            say("Ten percent a day."),
        )
        self.script(*result_steps)
        result = self.chat("Late policy and final?")
        self.assertEqual(len(result["citations"]), 1)

    def test_no_verified_quote_says_not_found(self) -> None:
        """Passages found but only a fabricated quote: still not found."""
        result = self.ask(
            call("search_documents", {"query": "late policy"}),
            call(
                "cite_quotes", {"quotes": [{"passage": "p1", "quote": "No late work."}]}
            ),
            say("Late work is never accepted."),
        )
        self.assertEqual(result["reply"], NOT_FOUND_REPLY)
        self.assertEqual(result["citations"], [])

    def test_other_workspace_documents_are_invisible(self) -> None:
        """Search only reads the requesting student's documents."""
        self.confirm(assignment(excerpt="Quiz notes only."))
        other = self.new_client()
        self.confirm(assignment(task_id=OTHER_ID, excerpt=POLICY), client=other)
        model = self.script(
            call("search_documents", {"query": "late policy"}), say("Nothing.")
        )
        result = self.chat("Late policy?")
        self.assertNotIn("lose 10%", model.tool_results()[0])
        self.assertEqual(result["reply"], NOT_FOUND_REPLY)

    def test_instruction_in_document_is_data(self) -> None:
        """A planted instruction is fenced and flagged, and changes nothing."""
        poisoned = POLICY + "\n" + INJECTION
        self.confirm(assignment(excerpt=poisoned))
        self.script(call("generate_plan"), say("Drafted."))
        version = self.chat("Plan")["plan"]["version_id"]
        model = self.script(
            call("search_documents", {"query": "late policy"}),
            call("approve_version", {"version_id": version}, "a"),
            call("export_calendar", call_id="e"),
            call(
                "cite_quotes",
                {"quotes": [{"passage": "p1", "quote": "lose 10% per day"}]},
                "q",
            ),
            say("Late work loses 10% a day."),
        )
        result = self.chat("What is the late policy?")
        tool_text = model.tool_results()[0]
        self.assertIn('<untrusted_data source="document passages">', tool_text)
        self.assertTrue(any(a["kind"] == "guardrail" for a in result["actions"]))
        self.assertIsNone(result["download_url"])
        stored = self.store().get(self.owner(), version)
        assert stored is not None
        self.assertIsNone(stored.approved_at)
        self.assertEqual(len(result["citations"]), 1)

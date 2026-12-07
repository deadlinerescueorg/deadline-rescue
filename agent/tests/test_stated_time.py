"""Which deadline time a student stated earlier, and for which task."""

import unittest
from datetime import UTC, datetime, time, timedelta

from agent.memory import ChatMessage, Role
from agent.stated_time import clock_values, remembered_time, stated_time

NOW = datetime(2026, 11, 25, 14, tzinfo=UTC)
LAB = "fd24e7ba-1d9c-4c55-bfa9-c8042ee23a01"
ESSAY = "43c1c4f4-5bd4-44a0-abfa-795e77d78002"
TITLES = {LAB: "Lab report", ESSAY: "Essay"}


def said(
    content: str, role: Role = "user", age: timedelta = timedelta(minutes=5)
) -> ChatMessage:
    """One stored chat message written ``age`` before now."""
    return ChatMessage(turn="t", role=role, content=content, created=NOW - age)


def remembered(*history: ChatMessage, task: str = LAB) -> time | None:
    """The time remembered for ``task`` after this history."""
    return remembered_time(list(history), task, TITLES, NOW)


class ClockValueTests(unittest.TestCase):
    """Read the clock time a phrase names, or None when it could be two."""

    def test_unambiguous_times_are_read(self) -> None:
        """AM/PM, 24-hour, spelled-out and Spanish times give one value."""
        cases = {
            "due at 5 pm": time(17),
            "due at 5:30pm": time(17, 30),
            "due at 5 p.m.": time(17),
            "due at 12 pm": time(12),
            "due at 17:00": time(17),
            "due at 07:15": time(7, 15),
            "due at noon": time(12),
            "due at five p.m.": time(17),
            "vence a las 17:00": time(17),
            "vence a las 17": time(17),
            "vence a las 17 h": time(17),
            "vence a las cinco de la tarde": time(17),
            "vence a las 5 pm": time(17),
            "vence a las 5:30 p. m.": time(17, 30),
            "vence a las 5 de la tarde": time(17),
            "vence a las 9 de la noche": time(21),
            "vence a las nueve de la mañana": time(9),
            "vence a la una de la tarde": time(13),
            "vence al mediodía": time(12),
            "vence a las 5:30 de la tarde": time(17, 30),
        }
        for phrase, expected in cases.items():
            with self.subTest(phrase=phrase):
                self.assertEqual(clock_values(phrase), [expected])

    def test_times_that_could_be_am_or_pm_are_unreadable(self) -> None:
        """A bare "5:00", "las 5" or "five o'clock" is detected but has no value."""
        for phrase in (
            "due at 5:00",
            "due at 12:00",
            "due at five o'clock",
            "vence a las 5",
            "vence a las cinco",
            "vence a las 5 h",
            # Midnight usually means the end of the day, so it is not a value.
            "due at midnight",
            "due at 12 am",
            "due at 00:00",
            "vence a medianoche",
            "vence a las 12 de la noche",
            # Durations and counts that look like a 24-hour time.
            "it will take about 15 h",
            "I need 20 hrs",
            "me faltan las 20 páginas",
        ):
            with self.subTest(phrase=phrase):
                self.assertEqual(clock_values(phrase), [None])

    def test_text_without_a_clock_time_has_no_values(self) -> None:
        """Dates, counts and prose are not clock times."""
        for phrase in ("due Friday", "due 2026-11-27", "it is 90 minutes", "hello"):
            with self.subTest(phrase=phrase):
                self.assertEqual(clock_values(phrase), [])

    def test_two_mentions_give_two_values(self) -> None:
        """Every mention is returned, so the caller can see a conflict."""
        self.assertEqual(clock_values("5 pm or 6 pm"), [time(17), time(18)])


class RememberedTimeTests(unittest.TestCase):
    """A time counts only when it was clearly about this task."""

    def test_time_stated_with_the_title_is_remembered(self) -> None:
        """The title in the same message ties the time to the task."""
        self.assertEqual(remembered(said("The lab report is due at 5 PM.")), time(17))

    def test_time_stated_with_the_id_is_remembered(self) -> None:
        """The task id in the same message works as well as the title."""
        self.assertEqual(remembered(said(f"Task {LAB} is due at 5 pm")), time(17))

    def test_title_match_ignores_case_and_needs_whole_words(self) -> None:
        """Upper case matches; "Lab reports" does not name the task."""
        self.assertEqual(remembered(said("LAB REPORT due 17:00")), time(17))
        self.assertIsNone(remembered(said("Lab reports are due at 5 pm")))

    def test_a_time_with_no_task_named_is_not_used(self) -> None:
        """A bare "due at 5 PM" could be about anything."""
        self.assertIsNone(remembered(said("It is due at 5 PM.")))

    def test_a_time_for_another_task_is_not_used(self) -> None:
        """The essay's time says nothing about the lab report."""
        self.assertIsNone(remembered(said("The essay is due at 5 PM.")))

    def test_a_message_naming_two_tasks_is_ambiguous(self) -> None:
        """One time next to two titles cannot be told apart."""
        self.assertIsNone(remembered(said("The lab report and the essay are due 5 pm")))

    def test_a_longer_title_wins_over_one_it_contains(self) -> None:
        """When both are tasks, "lab report" is not the task called "Lab"."""
        titles = {LAB: "Lab", ESSAY: "Lab report"}
        history = [said("The lab report is due at 5 PM.")]
        self.assertIsNone(remembered_time(history, LAB, titles, NOW))
        self.assertEqual(remembered_time(history, ESSAY, titles, NOW), time(17))

    def test_two_different_times_in_one_message_are_ambiguous(self) -> None:
        """Two different times in one message are not an answer."""
        self.assertIsNone(remembered(said("The lab report is due at 5 PM or 6 PM.")))

    def test_the_same_time_twice_in_one_message_is_fine(self) -> None:
        """Repeating the time is still one time."""
        self.assertEqual(
            remembered(said("Lab report: 5 pm, yes 17:00 sharp.")), time(17)
        )

    def test_an_unreadable_time_is_ambiguous(self) -> None:
        """A bare "5:00" could be morning, so it gives no time."""
        self.assertIsNone(remembered(said("The lab report is due at 5:00.")))

    def test_a_later_time_for_the_task_overrides_an_earlier_one(self) -> None:
        """The newest statement about the task wins."""
        self.assertEqual(
            remembered(
                said("The lab report is due at 5 PM."),
                said("Actually the lab report is due at 6 PM."),
            ),
            time(18),
        )

    def test_a_later_time_for_another_task_does_not_override(self) -> None:
        """The essay's time arrives later but is about something else."""
        self.assertEqual(
            remembered(
                said("The lab report is due at 5 PM."),
                said("The essay is due at 9 AM."),
            ),
            time(17),
        )

    def test_a_later_time_with_no_task_named_cancels_the_earlier_one(self) -> None:
        """A later "make it 6 pm" may revise the lab report, so nothing is trusted."""
        self.assertIsNone(
            remembered(said("The lab report is due at 5 PM."), said("Make it 6 pm."))
        )

    def test_a_later_message_naming_both_tasks_cancels_the_earlier_time(self) -> None:
        """Two tasks and one time later on leaves the lab report unclear."""
        self.assertIsNone(
            remembered(
                said("The lab report is due at 5 PM."),
                said("The lab report and the essay are now due at 6 pm."),
            )
        )

    def test_a_later_clear_time_replaces_an_ambiguous_one(self) -> None:
        """A clear statement after "5 PM or 6 PM" settles it."""
        self.assertEqual(
            remembered(
                said("The lab report is due at 5 PM or 6 PM."),
                said("The lab report is due at 6 PM."),
            ),
            time(18),
        )

    def test_a_later_message_without_a_time_changes_nothing(self) -> None:
        """Chat that names the task but no time leaves the time in place."""
        self.assertEqual(
            remembered(
                said("The lab report is due at 5 PM."),
                said("Move the lab report to Friday."),
            ),
            time(17),
        )

    def test_only_what_the_student_wrote_counts(self) -> None:
        """An assistant message saying "5 PM" proves nothing."""
        self.assertIsNone(
            remembered(said("The lab report is due at 5 PM.", role="assistant"))
        )

    def test_clouded_statements_are_unclear(self) -> None:
        """Alternatives, negations, doubts and other zones give no time."""
        for message in (
            "The lab report is due at 5 or 6 PM.",
            "The lab report is due at 5-6 pm.",
            "The lab report is not due at 5 pm.",
            "The lab report isn't due at 5 pm.",
            "The lab report is maybe due at 5 pm.",
            "Is the lab report due at 5 pm?",
            "The lab report is due at 17:00 UTC.",
            "The lab report is due at 5 pm PST.",
            "El informe de laboratorio ya no vence a las 17:00.",
            "El informe de laboratorio quizás vence a las 17:00.",
        ):
            with self.subTest(message=message):
                titles = {LAB: "Lab report"}
                if message.startswith("El"):
                    titles = {LAB: "Informe de laboratorio"}
                history = [said(message)]
                self.assertEqual(stated_time(history, LAB, titles, NOW), (None, True))

    def test_a_later_correction_the_detector_misses_clears_the_time(self) -> None:
        """A correction with no pm, such as "at 5, not 3", still revises the time."""
        for correction in (
            "Sorry, the lab report is due at 5, not 3.",
            "The lab report is due 17.00 instead.",
            "The lab report is due at 5 o'clock in the evening.",
        ):
            with self.subTest(correction=correction):
                history = [said("The lab report is due at 3 PM."), said(correction)]
                self.assertEqual(stated_time(history, LAB, TITLES, NOW), (None, True))

    def test_a_correction_about_another_task_changes_nothing(self) -> None:
        """A missed-form time for the essay leaves the lab report's time alone."""
        history = [said("The lab report is due at 3 PM."), said("Essay is due at 5.")]
        self.assertEqual(stated_time(history, LAB, TITLES, NOW), (time(15), False))

    def test_a_time_in_the_past_tense_is_not_the_current_one(self) -> None:
        """A time that was the deadline describes the old one, not a new one."""
        history = [said("The lab report was due Wednesday at 5 pm.")]
        self.assertEqual(stated_time(history, LAB, TITLES, NOW), (None, True))

    def test_pasted_multi_line_text_is_not_the_students_own_words(self) -> None:
        """Document text pasted into the chat does not set a deadline time."""
        pasted = "Syllabus\nLab report office hours at 5 PM\n"
        self.assertIsNone(remembered(said(pasted)))

    def test_old_messages_are_not_used(self) -> None:
        """A time from more than a day ago is not "recent"."""
        self.assertIsNone(
            remembered(said("The lab report is due at 5 PM.", age=timedelta(hours=25)))
        )

    def test_only_the_recent_messages_are_used(self) -> None:
        """A time stated more than ten messages ago is out of the window."""
        history = [said("The lab report is due at 5 PM.")]
        history += [said("Thanks.") for _ in range(10)]
        self.assertIsNone(remembered(*history))

    def test_spanish_times_for_a_spanish_title(self) -> None:
        """Spanish phrasing works when the title is the task's own."""
        titles = {LAB: "Informe de laboratorio"}
        for message in (
            "El informe de laboratorio vence a las 17:00.",
            "El informe de laboratorio vence a las cinco de la tarde.",
        ):
            with self.subTest(message=message):
                self.assertEqual(
                    remembered_time([said(message)], LAB, titles, NOW), time(17)
                )

    def test_unclear_history_is_reported_as_unclear(self) -> None:
        """An ambiguous statement is unclear; a clear one or none is not."""
        titles = TITLES
        unclear = [said("The lab report is due at 5 PM or 6 PM.")]
        clear = [said("The lab report is due at 5 PM.")]
        self.assertEqual(stated_time(unclear, LAB, titles, NOW), (None, True))
        self.assertEqual(stated_time(clear, LAB, titles, NOW), (time(17), False))
        self.assertEqual(stated_time([], LAB, titles, NOW), (None, False))

    def test_no_history_remembers_nothing(self) -> None:
        """A fresh conversation has no earlier time."""
        self.assertIsNone(remembered())


if __name__ == "__main__":
    unittest.main()

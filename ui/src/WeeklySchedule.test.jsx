// @vitest-environment jsdom
/**
 * Component tests for the week calendar: grouping by local day, merging
 * back-to-back blocks, busy times and deadlines, changed blocks, clock
 * changes, and the one-day agenda used on phones.
 */
import {
  cleanup,
  fireEvent,
  render,
  screen,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { readFileSync } from "node:fs";
import { afterEach, describe, expect, it } from "vitest";
import { checkInKey } from "./plan.js";
import WeeklySchedule from "./WeeklySchedule.jsx";

const css = readFileSync("src/WeeklySchedule.css", "utf8");

const tasks = [
  {
    id: "lab",
    title: "Lab report",
    course: "CHEM 101",
    due: "2026-11-27T22:00:00Z",
  },
  { id: "essay", title: "Essay outline", course: "HIST 225" },
];
const timeZone = "America/New_York";
const startDate = "2026-11-25";

function block(task_id, start, end) {
  return { task_id, start, end };
}

/** The list item for one local day, found by its heading. */
function day(name) {
  return within(screen.getByRole("heading", { name }).closest("li"));
}

afterEach(cleanup);

describe("WeeklySchedule", () => {
  it("shows seven local dates and navigates the 14-day planning window", async () => {
    render(
      <WeeklySchedule
        startDate={startDate}
        timeZone={timeZone}
        tasks={tasks}
        sessions={[
          block("essay", "2026-12-02T15:00:00Z", "2026-12-02T15:30:00Z"),
          block("lab", "2026-11-26T02:00:00Z", "2026-11-26T02:30:00Z"),
        ]}
      />,
    );

    expect(screen.getAllByRole("heading", { level: 4 })).toHaveLength(7);
    // 02:00 UTC on the 26th is 9 PM on the 25th in New York.
    expect(day("Wed, Nov 25").getByText("Lab report")).toBeTruthy();
    expect(day("Wed, Nov 25").getByText("9:00–9:30 PM")).toBeTruthy();
    expect(screen.getByText("Times in Eastern Time.")).toBeTruthy();
    expect(screen.queryByText("Essay outline")).toBeNull();

    const previous = screen.getByRole("button", { name: "Previous week" });
    const next = screen.getByRole("button", { name: "Next week" });
    expect(previous.disabled).toBe(true);
    await userEvent.click(next);
    expect(next.disabled).toBe(true);
    expect(screen.getByRole("heading", { name: "Wed, Dec 2" })).toBeTruthy();
    expect(screen.getByText("Essay outline")).toBeTruthy();
    expect(screen.queryByText("Lab report")).toBeNull();
    await userEvent.click(previous);
    expect(screen.getByText("Lab report")).toBeTruthy();
  });

  it("merges back-to-back blocks of one assignment into one block", () => {
    render(
      <WeeklySchedule
        startDate={startDate}
        timeZone={timeZone}
        tasks={tasks}
        sessions={[
          block("lab", "2026-11-25T19:00:00Z", "2026-11-25T19:30:00Z"),
          block("lab", "2026-11-25T19:30:00Z", "2026-11-25T20:00:00Z"),
          block("essay", "2026-11-25T20:00:00Z", "2026-11-25T20:30:00Z"),
        ]}
      />,
    );

    const wednesday = day("Wed, Nov 25");
    expect(wednesday.getAllByText("Lab report")).toHaveLength(1);
    expect(wednesday.getByText("2:00–3:00 PM")).toBeTruthy();
    expect(wednesday.getByText("Essay outline")).toBeTruthy();
  });

  it("excludes an early check-in from the remaining week projection", async () => {
    const checked = block(
      "lab",
      "2026-11-25T19:00:00Z",
      "2026-11-25T19:30:00Z",
    );
    const upcoming = block(
      "lab",
      "2026-11-26T19:00:00Z",
      "2026-11-26T19:30:00Z",
    );
    render(
      <WeeklySchedule
        startDate={startDate}
        timeZone={timeZone}
        tasks={tasks}
        sessions={[checked, upcoming]}
        playheadTasks={[{ ...tasks[0], minutes: 60 }]}
        checkIns={[
          { ...checked, start: "2026-11-25T19:00:00+00:00", outcome: "done" },
        ]}
        now={new Date("2026-11-25T18:50:00Z")}
      />,
    );
    const slider = screen.getByRole("slider");
    await userEvent.click(slider);
    expect(screen.getByText(/0 assignments projected complete/)).toBeTruthy();
    expect(
      day("Wed, Nov 25")
        .getByText("Lab report")
        .closest(".projection-complete"),
    ).toBeNull();
    fireEvent.change(slider, { target: { value: "1" } });
    expect(screen.getByText(/30 min of study planned/)).toBeTruthy();
    expect(screen.getByText(/0 assignments projected complete/)).toBeTruthy();
    expect(
      day("Thu, Nov 26")
        .getByText("Lab report")
        .closest(".projection-complete"),
    ).toBeTruthy();
  });

  it("shows a short title on the block and keeps the full title readable", () => {
    render(
      <WeeklySchedule
        startDate={startDate}
        timeZone={timeZone}
        tasks={[{ id: "lab", title: "Lab Report 4 (indexing benchmark)." }]}
        sessions={[
          block("lab", "2026-11-25T19:00:00Z", "2026-11-25T20:00:00Z"),
        ]}
      />,
    );

    const wednesday = day("Wed, Nov 25");
    expect(wednesday.getByText("Lab Report 4")).toBeTruthy();
    expect(
      wednesday.getByText("Lab Report 4 (indexing benchmark)."),
    ).toBeTruthy();
  });

  it("draws busy times and deadlines on their days", () => {
    render(
      <WeeklySchedule
        startDate={startDate}
        timeZone={timeZone}
        tasks={tasks}
        sessions={[]}
        busy={[
          {
            source: "classes.ics",
            start: "2026-11-26T15:00:00Z",
            end: "2026-11-26T16:15:00Z",
          },
        ]}
      />,
    );

    expect(day("Thu, Nov 26").getByText("Busy 10:00–11:15 AM")).toBeTruthy();
    expect(day("Fri, Nov 27").getByText(/Lab report/).textContent).toBe(
      "Lab report due 5:00 PM",
    );
  });

  it("marks the matching moved block and shows where it was before", () => {
    const current = block(
      "lab",
      "2026-11-25T15:30:00Z",
      "2026-11-25T16:00:00Z",
    );
    const previous = block(
      "lab",
      "2026-11-25T14:30:00Z",
      "2026-11-25T15:00:00Z",
    );
    const unchanged = block(
      "lab",
      "2026-11-25T17:00:00Z",
      "2026-11-25T17:30:00Z",
    );
    render(
      <WeeklySchedule
        startDate={startDate}
        timeZone={timeZone}
        tasks={tasks}
        sessions={[unchanged, current]}
        changes={{
          moved: [
            {
              previous,
              current: { ...current, start: "2026-11-25T10:30:00-05:00" },
            },
          ],
        }}
      />,
    );

    const cards = screen
      .getAllByText("Lab report")
      .map((title) => title.closest("li"));
    expect(cards).toHaveLength(2);
    expect(cards[0].className).toContain("moved");
    expect(within(cards[0]).getByText(/Moved from/).textContent).toBe(
      "Moved from Wed, Nov 25, 9:30 AM",
    );
    expect(within(cards[1]).queryByText(/Moved from/)).toBeNull();
  });

  it("marks added blocks and lists added and removed blocks in words", () => {
    const kept = block("lab", "2026-11-25T15:00:00Z", "2026-11-25T15:30:00Z");
    const added = block(
      "essay",
      "2026-11-26T15:00:00Z",
      "2026-11-26T15:30:00Z",
    );
    const removed = block(
      "lab",
      "2026-11-27T15:00:00Z",
      "2026-11-27T15:30:00Z",
    );
    render(
      <WeeklySchedule
        startDate={startDate}
        timeZone={timeZone}
        tasks={tasks}
        sessions={[kept, added]}
        changes={{ moved: [], added: [added], removed: [removed] }}
      />,
    );

    const calendar = screen.getByRole("region", { name: "Week calendar" });
    const newCard = within(calendar).getByText("Essay outline").closest("li");
    expect(newCard.className).toContain("added");
    expect(within(newCard).getByText("New")).toBeTruthy();
    const summary = screen
      .getByText("What changed from the previous version")
      .closest("details");
    const rows = within(summary)
      .getAllByRole("listitem")
      .map((li) => li.textContent);
    expect(rows).toEqual([
      "Removed: Lab report, Fri, Nov 27, 10:00 AM",
      "Added: Essay outline, Thu, Nov 26, 10:00 AM",
    ]);
  });

  it("replays moved blocks across weeks and opens the explanation from the agenda", async () => {
    const previous = block(
      "lab",
      "2026-11-25T15:00:00Z",
      "2026-11-25T15:30:00Z",
    );
    const current = block(
      "lab",
      "2026-11-26T17:00:00Z",
      "2026-11-26T17:30:00Z",
    );
    const next = block("essay", "2026-12-02T16:00:00Z", "2026-12-02T16:30:00Z");
    const other = {
      previous: block("essay", "2026-11-27T15:00:00Z", "2026-11-27T15:30:00Z"),
      current: next,
    };
    const first = { previous, current };
    render(
      <WeeklySchedule
        startDate={startDate}
        timeZone={timeZone}
        tasks={tasks}
        sessions={[current, next]}
        changes={{ moved: [first, other] }}
        replayMoves={[
          { ...first, reason: "The old time now overlaps busy time." },
          { ...other, reason: "Other changes needed that time." },
        ]}
        compact
      />,
    );

    await userEvent.click(screen.getByRole("button", { name: "Replay moves" }));
    const replay = within(screen.getByRole("region", { name: "Move replay" }));
    expect(
      replay.getByText("The old time now overlaps busy time."),
    ).toBeTruthy();
    expect(replay.getByText("10:00–10:30 AM")).toBeTruthy();
    expect(replay.getByText("12:00–12:30 PM")).toBeTruthy();
    await userEvent.click(replay.getByRole("button", { name: "Next move" }));
    expect(replay.getByText("Other changes needed that time.")).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Wed, Dec 2" })).toBeTruthy();

    await userEvent.click(replay.getByRole("button", { name: "Close replay" }));
    expect(screen.queryByRole("region", { name: "Move replay" })).toBeNull();
    await userEvent.click(
      screen.getByRole("button", { name: "Inspect move for Essay outline" }),
    );
    expect(screen.getByText("Other changes needed that time.")).toBeTruthy();
  });

  it("keeps Move and Pin above the replay overlay on a moved session", () => {
    const previous = block(
      "lab",
      "2026-11-25T15:00:00Z",
      "2026-11-25T15:30:00Z",
    );
    const current = block(
      "lab",
      "2026-11-26T17:00:00Z",
      "2026-11-26T17:30:00Z",
    );
    render(
      <WeeklySchedule
        startDate={startDate}
        timeZone={timeZone}
        tasks={tasks}
        sessions={[current]}
        changes={{ moved: [{ previous, current }] }}
        requestMove={() => {}}
        onMoveSaved={() => {}}
        now={new Date("2026-11-24T12:00:00Z")}
      />,
    );

    const card = screen.getByText("Lab report").closest("li");
    expect(card.classList.contains("moved")).toBe(true);
    const move = within(card).getByRole("button", {
      name: /^Move session for Lab report/,
    });
    const replay = within(card).getByRole("button", {
      name: "Inspect move for Lab report",
    });
    // The overlay is absolutely positioned, so it only stays behind the
    // other buttons when the stylesheet lifts them (`.moved .block-move`).
    expect(
      move.compareDocumentPosition(replay) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
    expect(css).toMatch(/\.moved \.block-move[^{]*\{[^}]*z-index:\s*1/);
    expect(css).toMatch(/\.moved \.block-pin[^{]*\{[^}]*z-index:\s*1/);
  });

  it("names the zone on both slots of a replayed move across a clock change", async () => {
    const previous = block(
      "lab",
      "2026-11-01T05:00:00Z",
      "2026-11-01T05:30:00Z",
    );
    const current = block(
      "lab",
      "2026-11-01T06:00:00Z",
      "2026-11-01T06:30:00Z",
    );
    render(
      <WeeklySchedule
        startDate="2026-11-01"
        timeZone={timeZone}
        tasks={tasks}
        sessions={[current]}
        changes={{ moved: [{ previous, current }] }}
      />,
    );

    await userEvent.click(screen.getByRole("button", { name: "Replay moves" }));
    const replay = within(screen.getByRole("region", { name: "Move replay" }));
    expect(replay.getByText("1:00–1:30 AM EDT")).toBeTruthy();
    expect(replay.getByText("1:00–1:30 AM EST")).toBeTruthy();
  });

  it("tolerates missing sessions and tasks", () => {
    render(
      <WeeklySchedule
        startDate={startDate}
        timeZone={timeZone}
        tasks={undefined}
        sessions={undefined}
      />,
    );
    expect(screen.getByText("No study sessions this week.")).toBeTruthy();
    expect(
      screen.queryByText("What changed from the previous version"),
    ).toBeNull();
  });

  it("distinguishes both copies of a repeated local time", () => {
    render(
      <WeeklySchedule
        startDate="2026-11-01"
        timeZone={timeZone}
        tasks={tasks}
        sessions={[
          block("lab", "2026-11-01T05:00:00Z", "2026-11-01T05:30:00Z"),
          block("lab", "2026-11-01T06:00:00Z", "2026-11-01T06:30:00Z"),
        ]}
      />,
    );

    const sunday = day("Sun, Nov 1");
    expect(sunday.getByText("1:00–1:30 AM EDT")).toBeTruthy();
    expect(sunday.getByText("1:00–1:30 AM EST")).toBeTruthy();
  });

  it("keeps a block that ends at midnight on the day it starts", () => {
    render(
      <WeeklySchedule
        startDate={startDate}
        timeZone={timeZone}
        tasks={tasks}
        sessions={[
          block("lab", "2026-11-26T04:30:00Z", "2026-11-26T05:00:00Z"),
        ]}
      />,
    );

    const wednesday = day("Wed, Nov 25");
    expect(wednesday.getByText("Lab report")).toBeTruthy();
    expect(wednesday.getByText("11:30 PM–12:00 AM")).toBeTruthy();
  });

  it("shows a message for an empty week", () => {
    render(
      <WeeklySchedule
        startDate={startDate}
        timeZone={timeZone}
        tasks={[]}
        sessions={[]}
      />,
    );

    expect(screen.getByRole("status").textContent).toBe(
      "No study sessions this week.",
    );
  });

  it("shows one day at a time in the compact agenda", async () => {
    render(
      <WeeklySchedule
        startDate={startDate}
        timeZone={timeZone}
        tasks={tasks}
        compact
        sessions={[
          block("lab", "2026-11-26T15:00:00Z", "2026-11-26T16:00:00Z"),
          block("essay", "2026-11-27T15:00:00Z", "2026-11-27T15:30:00Z"),
        ]}
      />,
    );

    // Opens on the first day with study time.
    expect(screen.getByRole("heading", { name: "Thu, Nov 26" })).toBeTruthy();
    expect(screen.getByText("Lab report")).toBeTruthy();
    expect(screen.getByText("CHEM 101")).toBeTruthy();
    expect(screen.queryByText("Essay outline")).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Next day" }));
    expect(screen.getByRole("heading", { name: "Fri, Nov 27" })).toBeTruthy();
    expect(screen.getByText("Essay outline")).toBeTruthy();
    expect(screen.getByText("Lab report due")).toBeTruthy();
    const days = screen.getByRole("group", { name: "Choose a day" });
    await userEvent.click(within(days).getAllByRole("button")[0]);
    expect(screen.getByText("Nothing planned. A free day.")).toBeTruthy();
  });

  it("gently marks a finished session that is waiting for a check-in", () => {
    const waiting = block(
      "lab",
      "2026-11-25T15:00:00Z",
      "2026-11-25T16:00:00Z",
    );
    const ahead = block("lab", "2026-11-26T15:00:00Z", "2026-11-26T16:00:00Z");
    render(
      <WeeklySchedule
        startDate={startDate}
        timeZone={timeZone}
        tasks={tasks}
        sessions={[waiting, ahead]}
        awaiting={new Set([checkInKey("lab", waiting.start)])}
        compact={false}
      />,
    );
    const prompts = screen.getAllByText("How did it go?");
    expect(prompts).toHaveLength(1);
    expect(prompts[0].closest("a").getAttribute("href")).toBe(
      "#session-checkins",
    );
  });
});

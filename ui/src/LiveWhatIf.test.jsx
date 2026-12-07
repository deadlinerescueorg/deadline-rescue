// @vitest-environment jsdom
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import LiveWhatIf from "./LiveWhatIf.jsx";
import { CONSTRAINTS } from "./StudyLimits.jsx";
import { WHAT_IF } from "./WhatIfPreview.jsx";

const limits = {
  revision: 4,
  daily_max_minutes: 240,
  study_start: "09:00",
  study_end: "21:00",
  blocked: [
    {
      start: "2099-11-25T15:00:00Z",
      end: "2099-11-25T16:00:00Z",
      label: "Class",
    },
    {
      start: "2099-11-27T22:00:00Z",
      end: "2099-11-28T04:00:00Z",
      label: "Already busy",
    },
  ],
};
const props = {
  startDate: "2099-11-25",
  timeZone: "America/New_York",
  tasks: [{ id: "lab", title: "Lab report" }],
};
const response = (data, status = 200) =>
  new Response(JSON.stringify(data), {
    status,
    headers: { "Content-Type": "application/json" },
  });

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

it("queues only the latest edits and saves the exact proposal that was previewed", async () => {
  const proposed = [];
  const writes = [];
  const keptDraft = { version_id: "kept-preview" };
  let finishFirst;
  const fetch = vi.fn((url, options) => {
    if (url === `${WHAT_IF}/apply-limits`) {
      writes.push(JSON.parse(options.body));
      return Promise.resolve(response(keptDraft));
    }
    if (url === CONSTRAINTS) return Promise.resolve(response(limits));
    if (url !== WHAT_IF) throw Error("Unexpected request");
    proposed.push(JSON.parse(options.body));
    if (proposed.length === 1)
      return new Promise((resolve) => {
        finishFirst = resolve;
      });
    return Promise.resolve(
      response({
        status: "triage",
        preview_revision: "preview-inputs",
        baseline_version_id: "original",
        summary: "The lab would be short by 30 minutes.",
        sessions: [
          {
            task_id: "lab",
            start: "2099-11-25T18:00:00Z",
            end: "2099-11-25T19:00:00Z",
          },
        ],
      }),
    );
  });
  vi.stubGlobal("fetch", fetch);
  const onSaved = vi.fn();
  const user = userEvent.setup();
  render(
    <LiveWhatIf
      {...props}
      run={async (_section, task) => task()}
      onSaved={onSaved}
    />,
  );

  expect(fetch).not.toHaveBeenCalled();
  await user.click(screen.getByRole("button", { name: "Try a change" }));
  const slider = await screen.findByRole("slider", {
    name: "Daily study limit",
  });
  expect(screen.queryByRole("option", { name: /Nov 27/ })).toBeNull();
  fireEvent.change(slider, { target: { value: "180" } });
  await waitFor(() => expect(proposed).toHaveLength(1));
  fireEvent.change(slider, { target: { value: "120" } });
  await user.selectOptions(
    screen.getByLabelText("Block an evening"),
    "2099-11-26",
  );
  expect(proposed).toHaveLength(1);
  expect(writes).toEqual([]);

  finishFirst(response({ status: "fits", summary: "Older preview" }));
  const preview = await screen.findByRole("region", {
    name: "Preview schedule",
  });
  expect(screen.queryByText("Older preview")).toBeNull();
  expect(within(preview).getByText("Lab report")).toBeTruthy();
  expect(
    within(preview).getByText("The lab would be short by 30 minutes."),
  ).toBeTruthy();
  expect(proposed).toHaveLength(2);
  expect(proposed[1]).toEqual({
    start_date: props.startDate,
    timezone: props.timeZone,
    limits: {
      ...limits,
      daily_max_minutes: 120,
      blocked: [
        ...limits.blocked,
        {
          start: "2099-11-26T18:00:00-05:00",
          end: "2099-11-26T22:00:00-05:00",
          label: "Evening off",
        },
      ],
    },
  });

  await user.click(
    within(preview).getByRole("button", { name: "Keep preview as draft" }),
  );
  expect(writes).toEqual([
    {
      ...proposed[1],
      baseline_version_id: "original",
      preview_revision: "preview-inputs",
      status: "triage",
      sessions: [
        {
          task_id: "lab",
          start: "2099-11-25T18:00:00Z",
          end: "2099-11-25T19:00:00Z",
        },
      ],
    },
  ]);
  expect(onSaved).toHaveBeenCalledExactlyOnceWith("triage", keptDraft);
});

it("compares the shown draft and links both ends of a move across weeks", async () => {
  const slot = (start, end) => ({ task_id: "lab", start, end });
  const before = slot("2099-11-25T18:00:00Z", "2099-11-25T18:30:00Z");
  const after = slot("2099-12-02T19:00:00Z", "2099-12-02T19:30:00Z");
  const fetch = vi.fn((url) =>
    Promise.resolve(
      response(
        url === CONSTRAINTS
          ? limits
          : {
              status: "fits",
              has_baseline: true,
              baseline_sessions: [before],
              sessions: [after],
              changes: { moved: [{ previous: before, current: after }] },
              summary: "The lab moves to next week.",
            },
      ),
    ),
  );
  vi.stubGlobal("fetch", fetch);
  const user = userEvent.setup();
  render(
    <LiveWhatIf
      {...props}
      baselineVersion="visible-draft"
      tasks={[
        {
          ...props.tasks[0],
          minutes: 30,
          due: "2099-12-03T15:00:00Z",
        },
      ]}
    />,
  );
  await user.click(screen.getByRole("button", { name: "Try a change" }));
  fireEvent.change(await screen.findByRole("slider"), {
    target: { value: "180" },
  });

  const compare = within(
    await screen.findByRole("region", { name: "Compare plans" }),
  );
  expect(
    JSON.parse(fetch.mock.calls.find(([url]) => url === WHAT_IF)[1].body),
  ).toHaveProperty("baseline_version_id", "visible-draft");
  expect(compare.getByRole("heading", { name: "Current plan" })).toBeTruthy();
  expect(compare.getByRole("heading", { name: "Preview plan" })).toBeTruthy();
  await user.click(compare.getByRole("button", { name: /Lab report.*Moved/ }));
  expect(compare.getByText(/Nov 25, 2099/)).toBeTruthy();
  expect(compare.getByText(/Dec 2, 2099/)).toBeTruthy();
  expect(
    compare.getByRole("heading", { name: "Tighter deadlines" }),
  ).toBeTruthy();

  await user.click(compare.getByRole("button", { name: "Next week" }));
  const moved = compare.getByRole("button", { name: /Lab report.*Moved/ });
  expect(moved.getAttribute("aria-pressed")).toBe("true");
  await user.click(
    compare.getByRole("button", { name: "Preview plan", exact: true }),
  );
  expect(compare.queryByRole("heading", { name: "Current plan" })).toBeNull();
  expect(compare.getByRole("heading", { name: "Preview plan" })).toBeTruthy();
});

/** Open the panel with a saved limit and return the user and fetch spy. */
async function openWith(saved, preview, extraProps = {}) {
  const proposed = [];
  const fetch = vi.fn((url, options) => {
    if (url === CONSTRAINTS)
      return Promise.resolve(response({ ...limits, ...saved }));
    if (url !== WHAT_IF) throw Error("Unexpected request");
    proposed.push(JSON.parse(options.body));
    return Promise.resolve(response(preview));
  });
  vi.stubGlobal("fetch", fetch);
  const user = userEvent.setup();
  const view = render(
    <LiveWhatIf
      {...props}
      {...extraProps}
      run={async (_section, task) => task()}
      onSaved={vi.fn()}
    />,
  );
  await user.click(screen.getByRole("button", { name: "Try a change" }));
  const slider = await screen.findByRole("slider", {
    name: "Daily study limit",
  });
  return { user, view, slider, proposed };
}

it("puts the unlimited step on the slider's 30-minute grid", async () => {
  const { slider } = await openWith({ daily_max_minutes: 735 }, {});
  const max = Number(slider.max);
  expect(max % 30).toBe(0);
  expect(max).toBeGreaterThan(735);
});

it("previews again after a check-in changes the saved work", async () => {
  const { slider, proposed, view } = await openWith(
    {},
    { status: "fits", summary: "Fits", sessions: [] },
  );
  fireEvent.change(slider, { target: { value: "180" } });
  await waitFor(() => expect(proposed).toHaveLength(1));
  await screen.findByRole("region", { name: "Preview schedule" });

  view.rerender(
    <LiveWhatIf
      {...props}
      tasks={[{ ...props.tasks[0], minutes: 30 }]}
      run={async (_section, task) => task()}
      onSaved={vi.fn()}
    />,
  );
  await waitFor(() => expect(proposed).toHaveLength(2));
});

it("groups half-hour moves into one replay step", async () => {
  const at = (hour, half) => `2099-11-25T${hour}:${half}:00Z`;
  const move = (from, to) => ({
    previous: { task_id: "lab", start: from[0], end: from[1] },
    current: { task_id: "lab", start: to[0], end: to[1] },
  });
  const { user } = await openWith(
    {},
    {
      status: "fits",
      summary: "Fits",
      sessions: [],
      changes: {
        moved: [
          move([at(15, "00"), at(15, "30")], [at(17, "00"), at(17, "30")]),
          move([at(15, "30"), at(16, "00")], [at(17, "30"), at(18, "00")]),
        ],
      },
    },
  );
  fireEvent.change(screen.getByRole("slider", { name: "Daily study limit" }), {
    target: { value: "180" },
  });
  await user.click(await screen.findByRole("button", { name: "Replay moves" }));
  // Two adjacent half-hour moves are one step, so no "1 of 2" counter.
  const caption = document.querySelector(".move-replay__caption");
  expect(caption.textContent).toBe("Lab report");
  expect(caption.querySelector("span")).toBeNull();
});

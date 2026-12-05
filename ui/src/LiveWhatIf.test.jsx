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
  let finishFirst;
  const fetch = vi.fn((url, options) => {
    if (url === CONSTRAINTS && options.method === "PUT") {
      writes.push(JSON.parse(options.body));
      return Promise.resolve(response({ ...writes[0], revision: 5 }));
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
    within(preview).getByRole("button", { name: "Apply changes" }),
  );
  expect(writes).toEqual([proposed[1].limits]);
  expect(onSaved).toHaveBeenCalledExactlyOnceWith("triage");
});

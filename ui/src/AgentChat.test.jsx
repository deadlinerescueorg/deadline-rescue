// @vitest-environment jsdom
/** Component tests for the planning assistant panel. */
import {
  cleanup,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import AgentChat from "./AgentChat.jsx";
import { requestLanguage } from "./i18n/language.js";

const START = "2026-11-25";
const ZONE = "America/New_York";
const HISTORY = "/api/agent/history";
const CSRF = { "X-Requested-With": "deadline-rescue" };
const EMPTY_HISTORY = {
  messages: [],
  actions: [],
  proposals: [],
};
const PLAN = {
  start_date: START,
  timezone: ZONE,
  version_id: "draft-a",
  excluded_task_ids: [],
  result: { status: "feasible", sessions: [] },
};
const PROPOSAL = {
  id: "p1",
  turn: "t1",
  kind: "set_constraints",
  summary: "Change limits: block Thu Nov 26 18:00–Thu Nov 26 22:00",
  payload: {},
  status: "pending",
  created: "2026-11-25T14:00:00Z",
};
const APPLIED_LOG = {
  turn: "t1",
  kind: "proposal",
  name: "set_constraints",
  status: "applied",
  summary: "Student applied: Change limits",
  created: "x",
};

function reply(status, body) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function turn(overrides) {
  return {
    turn: "t1",
    outcome: "answer",
    reply: "Okay.",
    blocked_step: null,
    plan: null,
    explanation: null,
    proposals: [],
    candidates: [],
    download_url: null,
    actions: [],
    ...overrides,
  };
}

/**
 * Serve GET history from ``histories`` (the last one repeats) and every other
 * request from ``responses`` in order.
 */
function stub(histories, ...responses) {
  const queue = Array.isArray(histories) ? [...histories] : [histories];
  const fetchMock = vi.fn((path, options) => {
    if (path === HISTORY && !options?.method) {
      const next = queue.length > 1 ? queue.shift() : queue[0];
      return Promise.resolve(
        next instanceof Response ? next.clone() : reply(200, next),
      );
    }
    const response = responses.shift();
    if (!response) throw Error(`Unexpected request ${path}`);
    return Promise.resolve(response);
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

/** Requests other than history reads, in order. */
const writes = (fetchMock) =>
  fetchMock.mock.calls.filter(
    ([path, options]) => path !== HISTORY || options?.method,
  );

function renderChat(props = {}) {
  const handlers = {
    onPlan: vi.fn(),
    onCandidates: vi.fn(),
    onWorkspaceChange: vi.fn().mockResolvedValue(undefined),
    onBusy: vi.fn(),
  };
  render(
    <AgentChat
      startDate={START}
      timeZone={ZONE}
      disabled={false}
      {...handlers}
      {...props}
    />,
  );
  return handlers;
}

const transcript = () => screen.getByRole("list", { name: "Conversation" });

async function sendMessage(text) {
  const box = await screen.findByRole("textbox", { name: "Message" });
  await waitFor(() => expect(box.disabled).toBe(false));
  await userEvent.type(box, text);
  await userEvent.click(screen.getByRole("button", { name: "Send" }));
}

/** Every chat test starts with a saved key; the assistant needs one. */
beforeEach(() => {
  sessionStorage.setItem(
    "deadline-rescue:model-key",
    JSON.stringify({
      provider: "gemini",
      model: "gemini-3-flash-preview",
      key: "SENTINEL-ui-key-0000",
    }),
  );
});

afterEach(() => {
  cleanup();
  sessionStorage.clear();
  localStorage.clear();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("AgentChat", () => {
  it("stays hidden when the server has no agent", async () => {
    const fetchMock = stub(reply(404, { detail: "Not Found" }));
    renderChat();
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
    await waitFor(() =>
      expect(
        screen.queryByRole("heading", { name: "Planning assistant" }),
      ).toBeNull(),
    );
  });

  it("restores the conversation and log", async () => {
    stub({
      messages: [
        { turn: "t", role: "user", content: "Plan my week", created: "x" },
        { turn: "t", role: "assistant", content: "Drafted.", created: "x" },
      ],
      actions: [
        {
          turn: "t",
          kind: "guardrail",
          name: "untrusted_data",
          status: "flagged",
          summary: "lab.pdf contains instruction-like text.",
          created: "x",
        },
      ],
      proposals: [PROPOSAL],
    });
    renderChat();
    expect(await within(transcript()).findByText("Drafted.")).toBeTruthy();
    expect(screen.getByText("Action log (1)")).toBeTruthy();
    // Flagged entries open the log and use readable names.
    expect(screen.getByText("Action log (1)").closest("details").open).toBe(
      true,
    );
    expect(screen.getByText(/Document instructions ignored/)).toBeTruthy();
    expect(screen.getByText(PROPOSAL.summary)).toBeTruthy();
    // Restored history is not announced again.
    expect(document.querySelector("[aria-live]").textContent).toBe("");
  });

  it("shows saved quotes again after a reload", async () => {
    stub({
      messages: [
        { turn: "t", role: "user", content: "Late policy?", created: "x" },
        {
          turn: "t",
          role: "assistant",
          content: "Ten percent a day.",
          created: "x",
          citations: [
            {
              quote: "lose 10% per day, up to three days",
              source: "syllabus.pdf",
              page: 2,
              course: "COMS 4995",
            },
            { quote: 5, source: "bad" },
          ],
        },
      ],
      actions: [],
      proposals: [],
    });
    renderChat();
    const quote = await within(transcript()).findByText(
      "lose 10% per day, up to three days",
    );
    expect(quote.tagName).toBe("BLOCKQUOTE");
    expect(within(transcript()).getAllByRole("figure")).toHaveLength(1);
  });

  it("drops malformed history entries instead of crashing", async () => {
    stub({
      messages: [
        null,
        { role: "assistant", content: { nested: true } },
        { role: "system", content: "hidden" },
        { role: "user", content: "kept" },
      ],
      actions: "not a list",
      proposals: [{ id: 3 }],
    });
    renderChat();
    expect(await within(transcript()).findByText("kept")).toBeTruthy();
    expect(within(transcript()).getAllByRole("listitem")).toHaveLength(1);
    expect(screen.getByText("Action log (0)")).toBeTruthy();
    expect(screen.queryByRole("list", { name: "Proposed changes" })).toBeNull();
  });

  it("reports history failures but stays usable", async () => {
    stub(reply(500, { detail: "Database busy." }));
    renderChat();
    expect((await screen.findByRole("alert")).textContent).toBe(
      "Could not load the conversation. Database busy.",
    );
    expect(screen.getByRole("textbox", { name: "Message" })).toBeTruthy();
  });

  it("sends the message with the planning window and shows the plan", async () => {
    const fetchMock = stub(
      EMPTY_HISTORY,
      reply(
        200,
        turn({
          outcome: "plan",
          reply: "Your draft is ready.",
          plan: PLAN,
          explanation:
            "Lab: moved because its old time now overlaps busy time.",
          actions: [
            {
              turn: "t1",
              kind: "tool",
              name: "replan",
              status: "ok",
              summary: "replan: Replanned",
              created: "x",
            },
          ],
        }),
      ),
    );
    const handlers = renderChat();
    await sendMessage("I lost this morning");
    expect(
      await within(transcript()).findByText("Your draft is ready."),
    ).toBeTruthy();
    expect(document.querySelector("[aria-live]").textContent).toBe(
      "Your draft is ready.",
    );
    expect(screen.getByText(/overlaps busy time/)).toBeTruthy();
    const [path, options] = writes(fetchMock)[0];
    expect(path).toBe("/api/agent/chat");
    expect(options.body.get("message")).toBe("I lost this morning");
    expect(options.body.get("start_date")).toBe(START);
    expect(options.body.get("timezone")).toBe(ZONE);
    expect(options.body.get("file")).toBeNull();
    expect(options.method).toBe("POST");
    expect(options.headers).toEqual({
      ...CSRF,
      "X-Model-Provider": "gemini",
      "X-Model-Name": "gemini-3-flash-preview",
      "X-Model-Key": "SENTINEL-ui-key-0000",
      "X-Chat-Language": requestLanguage(),
    });
    expect(handlers.onPlan).toHaveBeenCalledWith(PLAN);
    expect(handlers.onWorkspaceChange).not.toHaveBeenCalled();
    expect(handlers.onBusy.mock.calls).toEqual([[true], [false]]);
    const box = screen.getByRole("textbox", { name: "Message" });
    expect(box.value).toBe("");
    expect(document.activeElement).toBe(box);
    expect(screen.getByText("Action log (1)")).toBeTruthy();
  });

  it("shows verified quotes with their source under an answer", async () => {
    stub(
      EMPTY_HISTORY,
      reply(
        200,
        turn({
          reply: "Late work loses 10% a day.",
          citations: [
            {
              quote: "lose 10% per day, up to three days",
              source: "syllabus.pdf",
              page: 2,
              course: "COMS 4995",
            },
            { quote: 5, source: "bad" },
          ],
        }),
      ),
    );
    renderChat();
    await sendMessage("late policy?");
    const quote = await within(transcript()).findByText(
      "lose 10% per day, up to three days",
    );
    expect(quote.tagName).toBe("BLOCKQUOTE");
    expect(
      within(transcript()).getByText("syllabus.pdf · page 2 · COMS 4995"),
    ).toBeTruthy();
    expect(within(transcript()).getAllByRole("figure")).toHaveLength(1);
  });

  it("sends with Ctrl+Enter and ignores a second send while working", async () => {
    let finish;
    const fetchMock = stub(EMPTY_HISTORY, new Promise((r) => (finish = r)));
    renderChat();
    const box = await screen.findByRole("textbox", { name: "Message" });
    await waitFor(() => expect(box.disabled).toBe(false));
    await userEvent.type(box, "Plan{Control>}{Enter}{/Control}");
    await screen.findByText("Assistant is working…");
    expect(box.readOnly).toBe(true);
    await userEvent.type(box, "{Control>}{Enter}{/Control}");
    expect(writes(fetchMock)).toHaveLength(1);
    finish(reply(200, turn({ reply: "Done." })));
    expect(await within(transcript()).findByText("Done.")).toBeTruthy();
  });

  it("labels clarifications and blockers, and downloads approved calendars", async () => {
    const calendar = "BEGIN:VCALENDAR\r\nEND:VCALENDAR\r\n";
    const createObjectURL = vi.fn(() => "blob:calendar");
    vi.stubGlobal("URL", { createObjectURL, revokeObjectURL: vi.fn() });
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    const fetchMock = stub(
      EMPTY_HISTORY,
      reply(200, turn({ outcome: "clarification", reply: "Dec 3 or Dec 4?" })),
      reply(
        200,
        turn({
          reply: "Here is your calendar.",
          download_url: "/api/scheduling/versions/v1/calendar.ics",
        }),
      ),
      new Response(calendar, {
        status: 200,
        headers: { "Content-Type": "text/calendar" },
      }),
      reply(
        200,
        turn({
          outcome: "blocker",
          reply: "The model did not answer in time.",
        }),
      ),
    );
    renderChat();
    await sendMessage("Add my essay");
    expect(await screen.findByText("Needs your answer")).toBeTruthy();
    await sendMessage("Export it");
    await userEvent.click(
      await screen.findByRole("button", { name: "Download your calendar" }),
    );
    await waitFor(() => expect(createObjectURL).toHaveBeenCalled());
    expect(writes(fetchMock)[2][0]).toBe(
      "/api/scheduling/versions/v1/calendar.ics",
    );
    await sendMessage("Again");
    expect(await screen.findByText("Couldn’t finish")).toBeTruthy();
  });

  it("stages parsed candidates and refreshes after a calendar import", async () => {
    const candidate = { id: "c1", title: "Essay 2", due: "2026-12-04T17:00" };
    const fetchMock = stub(
      EMPTY_HISTORY,
      reply(
        200,
        turn({
          candidates: [candidate],
          plan: PLAN,
          actions: [
            {
              turn: "t1",
              kind: "tool",
              name: "import_calendar_attachment",
              status: "ok",
              summary: "Imported 3",
              created: "x",
            },
          ],
        }),
      ),
    );
    const handlers = renderChat();
    const input = await screen.findByLabelText(/Attach a PDF or .ics/);
    const file = new File(["BEGIN:VCALENDAR"], "classes.ics", {
      type: "text/calendar",
    });
    await userEvent.upload(input, file);
    await sendMessage("Here are my classes");
    await waitFor(() => expect(handlers.onPlan).toHaveBeenCalled());
    expect(writes(fetchMock)[0][1].body.get("file").name).toBe("classes.ics");
    expect(input.value).toBe("");
    expect(handlers.onCandidates).toHaveBeenCalledWith([candidate]);
    expect(handlers.onWorkspaceChange.mock.invocationCallOrder[0]).toBeLessThan(
      handlers.onPlan.mock.invocationCallOrder[0],
    );
  });

  it("applies a proposal, reloads the server log and shows the new draft", async () => {
    const fetchMock = stub(
      [
        { ...EMPTY_HISTORY, proposals: [PROPOSAL] },
        { ...EMPTY_HISTORY, actions: [APPLIED_LOG] },
      ],
      reply(200, {
        proposal: { ...PROPOSAL, status: "applied" },
        plan: { ...PLAN, version_id: "draft-b", result: { status: "optimal" } },
        explanation: "Lab: moved because its old time now overlaps busy time.",
        plan_error: null,
      }),
    );
    const handlers = renderChat();
    await userEvent.click(await screen.findByRole("button", { name: "Apply" }));
    expect(
      await within(transcript()).findByText(
        `Applied: ${PROPOSAL.summary}. The plan is ready.`,
      ),
    ).toBeTruthy();
    const [path, options] = writes(fetchMock)[0];
    expect(path).toBe("/api/agent/proposals/p1/apply");
    expect(JSON.parse(options.body)).toEqual({
      start_date: START,
      timezone: ZONE,
    });
    expect(options.headers).toEqual({
      "Content-Type": "application/json",
      "X-Chat-Language": requestLanguage(),
      ...CSRF,
    });
    expect(handlers.onWorkspaceChange).toHaveBeenCalledTimes(1);
    expect(handlers.onPlan).toHaveBeenCalledWith(
      expect.objectContaining({ version_id: "draft-b" }),
    );
    expect(screen.queryByRole("list", { name: "Proposed changes" })).toBeNull();
    expect(screen.getByText(/Student applied: Change limits/)).toBeTruthy();
    expect(document.activeElement).toBe(
      screen.getByRole("textbox", { name: "Message" }),
    );
  });

  it("drops proposals that a newer turn superseded", async () => {
    const newer = { ...PROPOSAL, id: "p2", summary: "Change the estimate" };
    stub(
      [
        { ...EMPTY_HISTORY, proposals: [PROPOSAL] },
        { ...EMPTY_HISTORY, proposals: [newer] },
      ],
      reply(
        200,
        turn({
          reply: "Apply the new estimate.",
          proposals: [newer],
          actions: [
            {
              turn: "t2",
              kind: "proposal",
              name: "set_constraints",
              status: "dismissed",
              summary: "Superseded by a newer proposal",
              created: "x",
            },
          ],
        }),
      ),
    );
    renderChat();
    await screen.findByText(PROPOSAL.summary);
    await sendMessage("Actually, change the estimate instead");
    await waitFor(() =>
      expect(screen.queryByText(PROPOSAL.summary)).toBeNull(),
    );
    expect(screen.getAllByRole("button", { name: "Apply" })).toHaveLength(1);
    expect(screen.getByText("Change the estimate")).toBeTruthy();
  });

  it("keeps a turn's results when the proposal reload fails", async () => {
    const candidates = [{ id: "c1", title: "Essay" }];
    stub(
      [
        { ...EMPTY_HISTORY, proposals: [PROPOSAL] },
        reply(500, { detail: "Database is busy." }),
      ],
      reply(
        200,
        turn({
          outcome: "plan",
          reply: "Here is a new draft.",
          plan: PLAN,
          candidates,
          actions: [
            {
              turn: "t2",
              kind: "proposal",
              name: "set_constraints",
              status: "dismissed",
              summary: "Superseded by a newer proposal",
              created: "x",
            },
          ],
        }),
      ),
    );
    const handlers = renderChat();
    await screen.findByText(PROPOSAL.summary);
    await sendMessage("Make me a new plan");
    expect((await screen.findByRole("alert")).textContent).toBe(
      "The proposal list could not refresh. Reload the page to see which proposals are still pending.",
    );
    expect(within(transcript()).getByText("Here is a new draft.")).toBeTruthy();
    expect(handlers.onCandidates).toHaveBeenCalledWith(candidates);
    expect(handlers.onPlan).toHaveBeenCalledWith(PLAN);
  });

  it("drops a proposal that was already settled elsewhere", async () => {
    stub(
      [{ ...EMPTY_HISTORY, proposals: [PROPOSAL] }, EMPTY_HISTORY],
      reply(409, { detail: "That proposal is already applied." }),
    );
    renderChat();
    await userEvent.click(await screen.findByRole("button", { name: "Apply" }));
    expect((await screen.findByRole("alert")).textContent).toBe(
      "That proposal is already applied.",
    );
    expect(screen.queryByRole("button", { name: "Apply" })).toBeNull();
  });

  it("explains plainly when a proposal went stale after another was applied", async () => {
    const stale =
      "This task changed since you looked. Ask the assistant for a fresh suggestion.";
    stub(
      [{ ...EMPTY_HISTORY, proposals: [PROPOSAL] }, EMPTY_HISTORY],
      reply(409, { detail: stale }),
    );
    renderChat();
    await userEvent.click(await screen.findByRole("button", { name: "Apply" }));
    expect((await screen.findByRole("alert")).textContent).toBe(stale);
    expect(screen.queryByRole("button", { name: "Apply" })).toBeNull();
  });

  it("says when a change was saved but the page could not reload", async () => {
    stub(
      [{ ...EMPTY_HISTORY, proposals: [PROPOSAL] }, EMPTY_HISTORY],
      reply(200, {
        proposal: { ...PROPOSAL, status: "applied" },
        plan: PLAN,
        explanation: null,
        plan_error: null,
      }),
    );
    const handlers = renderChat({
      onWorkspaceChange: vi.fn().mockRejectedValue(Error("offline")),
    });
    await userEvent.click(await screen.findByRole("button", { name: "Apply" }));
    expect((await screen.findByRole("alert")).textContent).toMatch(
      /change was saved, but the page could not reload/,
    );
    expect(handlers.onPlan).not.toHaveBeenCalled();
  });

  it("explains when an applied change could not be replanned", async () => {
    stub(
      [{ ...EMPTY_HISTORY, proposals: [PROPOSAL] }, EMPTY_HISTORY],
      reply(200, {
        proposal: { ...PROPOSAL, status: "applied" },
        plan: null,
        explanation: null,
        plan_error: "Reimport these calendars: classes.ics",
      }),
    );
    const handlers = renderChat();
    await userEvent.click(await screen.findByRole("button", { name: "Apply" }));
    expect(
      await within(transcript()).findByText(
        /The plan was not updated: Reimport these calendars: classes.ics\./,
      ),
    ).toBeTruthy();
    expect(handlers.onPlan).not.toHaveBeenCalled();
  });

  it("dismisses proposals without touching the workspace", async () => {
    const dismissed = { ...APPLIED_LOG, status: "dismissed" };
    const fetchMock = stub(
      [
        { ...EMPTY_HISTORY, proposals: [PROPOSAL] },
        { ...EMPTY_HISTORY, actions: [dismissed] },
      ],
      reply(200, { ...PROPOSAL, status: "dismissed" }),
    );
    const handlers = renderChat();
    await userEvent.click(
      await screen.findByRole("button", { name: "Dismiss" }),
    );
    await waitFor(() =>
      expect(screen.queryByRole("button", { name: "Apply" })).toBeNull(),
    );
    expect(writes(fetchMock)[0][0]).toBe("/api/agent/proposals/p1/dismiss");
    expect(writes(fetchMock)[0][1].headers).toMatchObject(CSRF);
    expect(handlers.onWorkspaceChange).not.toHaveBeenCalled();
    expect(screen.getByText("Action log (1)")).toBeTruthy();
  });

  it("shows the student's message at once and confirms it after the reply", async () => {
    let finish;
    stub(EMPTY_HISTORY, new Promise((r) => (finish = r)));
    renderChat();
    await sendMessage("Plan my week");

    const sending = await within(transcript()).findByText("Plan my week");
    expect(sending.closest("li").className).toContain("pending");
    expect(within(transcript()).getByText(/Sending/)).toBeTruthy();
    expect(screen.getByRole("textbox", { name: "Message" }).value).toBe("");

    finish(reply(200, turn({ reply: "Done." })));
    expect(await within(transcript()).findByText("Done.")).toBeTruthy();
    const sent = within(transcript()).getByText("Plan my week").closest("li");
    expect(sent.className).not.toContain("pending");
    expect(within(transcript()).queryByText(/Sending/)).toBeNull();
  });

  it("takes a failed message back out of the transcript", async () => {
    stub(
      EMPTY_HISTORY,
      reply(429, { detail: "Too many messages. Wait a minute." }),
    );
    renderChat();
    await sendMessage("Plan");
    expect((await screen.findByRole("alert")).textContent).toBe(
      "Too many messages. Wait a minute.",
    );
    expect(within(transcript()).queryByText("Plan")).toBeNull();
    expect(screen.getByRole("textbox", { name: "Message" }).value).toBe("Plan");
  });

  it("only offers downloads for same-origin API paths", async () => {
    stub(
      EMPTY_HISTORY,
      reply(
        200,
        turn({
          reply: "Here you go.",
          download_url: "https://evil.example/calendar.ics",
        }),
      ),
    );
    renderChat();
    await sendMessage("Export");
    expect(await within(transcript()).findByText("Here you go.")).toBeTruthy();
    expect(
      screen.queryByRole("button", { name: "Download your calendar" }),
    ).toBeNull();
  });

  it("explains the send shortcut", async () => {
    stub(EMPTY_HISTORY);
    renderChat();
    const box = await screen.findByRole("textbox", { name: "Message" });
    expect(box.getAttribute("aria-describedby")).toBeTruthy();
    expect(
      document.getElementById(box.getAttribute("aria-describedby")).textContent,
    ).toMatch(/Ctrl\+Enter/);
  });

  it("scrolls the transcript, not the page, and only for new messages", async () => {
    const scrollTop = vi.fn();
    vi.spyOn(Element.prototype, "scrollTop", "set").mockImplementation(
      scrollTop,
    );
    vi.spyOn(Element.prototype, "scrollHeight", "get").mockReturnValue(640);
    const scrollTo = vi.fn();
    vi.stubGlobal("scrollTo", scrollTo);
    const scrollIntoView = vi.fn();
    Element.prototype.scrollIntoView = scrollIntoView;
    try {
      stub(EMPTY_HISTORY, reply(200, turn({ reply: "Done." })));
      renderChat();
      await screen.findByRole("textbox", { name: "Message" });
      // Nothing scrolls on mount with an empty conversation.
      expect(scrollTop).not.toHaveBeenCalled();

      await sendMessage("Plan");
      await within(transcript()).findByText("Done.");
      expect(scrollTop).toHaveBeenCalledWith(640);
      expect(scrollTop.mock.contexts.every((el) => el === transcript())).toBe(
        true,
      );
      expect(scrollTo).not.toHaveBeenCalled();
      expect(scrollIntoView).not.toHaveBeenCalled();
    } finally {
      delete Element.prototype.scrollIntoView;
    }
  });

  it("shows request failures and keeps the draft message", async () => {
    stub(
      EMPTY_HISTORY,
      reply(422, { detail: "Choose a supported time zone." }),
    );
    renderChat();
    await sendMessage("Plan");
    expect((await screen.findByRole("alert")).textContent).toBe(
      "Choose a supported time zone.",
    );
    expect(screen.getByRole("textbox", { name: "Message" }).value).toBe("Plan");
  });

  it("clears the conversation after confirmation", async () => {
    const confirm = vi.spyOn(window, "confirm");
    const fetchMock = stub(
      {
        ...EMPTY_HISTORY,
        messages: [{ turn: "t", role: "user", content: "hello", created: "x" }],
      },
      new Response(null, { status: 204 }),
    );
    renderChat();
    const clear = await screen.findByRole("button", {
      name: "Clear conversation",
    });
    confirm.mockReturnValueOnce(false);
    await userEvent.click(clear);
    expect(writes(fetchMock)).toHaveLength(0);
    confirm.mockReturnValueOnce(true);
    await userEvent.click(clear);
    await waitFor(() => expect(screen.queryByText("hello")).toBeNull());
    expect(writes(fetchMock)[0]).toEqual([
      HISTORY,
      {
        method: "DELETE",
        headers: { ...CSRF, "X-Chat-Language": requestLanguage() },
      },
    ]);
  });

  it("reports a failed clear with the server's reason", async () => {
    vi.spyOn(window, "confirm").mockReturnValue(true);
    stub(
      {
        ...EMPTY_HISTORY,
        messages: [{ turn: "t", role: "user", content: "hello", created: "x" }],
      },
      reply(500, { detail: "Database is locked." }),
    );
    renderChat();
    await userEvent.click(
      await screen.findByRole("button", { name: "Clear conversation" }),
    );
    expect((await screen.findByRole("alert")).textContent).toBe(
      "Database is locked.",
    );
    expect(screen.getByText("hello")).toBeTruthy();
  });

  it("renders replies as Markdown without raw HTML, images or unsafe links", async () => {
    stub({
      ...EMPTY_HISTORY,
      messages: [
        {
          role: "assistant",
          content:
            "**Thu** is busy.\n\n| Day | Focus |\n| --- | --- |\n| Wed | Essay |\n\n" +
            '<script>alert(1)</script> <img src="x" onerror="alert(2)">\n\n' +
            "![pixel](https://tracker.example/p.gif) " +
            "[bad](javascript:alert(3)) [docs](https://example.com/help)",
        },
      ],
    });
    renderChat();
    const list = await screen.findByRole("list", { name: "Conversation" });
    const message = await within(list).findByText("Thu");
    expect(message.tagName).toBe("STRONG");
    expect(within(list).getByRole("table")).toBeTruthy();
    expect(within(list).getByRole("cell", { name: "Essay" })).toBeTruthy();
    expect(list.querySelector("script, img")).toBeNull();
    expect(within(list).getByText("bad").closest("a")).toBeNull();
    const link = within(list).getByRole("link", { name: "docs" });
    expect(link.getAttribute("href")).toBe("https://example.com/help");
    expect(link.getAttribute("rel")).toBe("noopener noreferrer");
  });

  it("shows a rest or exam proposal as the server wrote it, with named log entries", async () => {
    const rest = {
      ...PROPOSAL,
      id: "p-rest",
      kind: "set_rest",
      summary:
        "Make Sunday a day off. Your plan will move Sunday's 2 sessions.",
    };
    const exam = {
      ...PROPOSAL,
      id: "p-exam",
      kind: "set_task_kind",
      summary:
        "Mark Lab report as an exam, so its review is spread over several days.",
    };
    const entry = (name, kind, summary) => ({
      turn: "t1",
      kind,
      name,
      status: kind === "proposal" ? "pending" : "ok",
      summary,
      created: "x",
    });
    stub({
      ...EMPTY_HISTORY,
      proposals: [rest, exam],
      actions: [
        entry("propose_rest_update", "tool", "Proposal created."),
        entry("propose_task_kind", "tool", "Proposal created."),
        entry("set_rest", "proposal", "Student applied."),
        entry("set_task_kind", "proposal", "Student applied."),
      ],
    });
    renderChat();
    const cards = await screen.findByRole("list", { name: "Proposed changes" });
    expect(within(cards).getByText(rest.summary)).toBeTruthy();
    expect(within(cards).getByText(exam.summary)).toBeTruthy();
    expect(
      within(cards).getAllByRole("button", { name: "Apply" }),
    ).toHaveLength(2);
    const log = screen.getByText("Action log (4)").closest("details");
    for (const label of [
      "Proposed a rest change",
      "Proposed marking an exam",
      "Rest change",
      "Exam marking",
    ]) {
      expect(log.textContent).toContain(label);
    }
  });

  it("groups repeated model failures without naming the model", async () => {
    const failure = {
      turn: "t",
      kind: "model",
      name: "nvidia/some-model:free",
      status: "error",
      summary: "The model did not answer in time.",
      created: "x",
    };
    stub({ ...EMPTY_HISTORY, actions: [failure, failure, failure] });
    renderChat();
    const log = (await screen.findByText("Action log (3)")).closest("details");
    // Errors no longer force the log open; only flagged documents do.
    expect(log.open).toBe(false);
    const rows = within(log).getAllByRole("listitem");
    expect(rows).toHaveLength(1);
    expect(rows[0].textContent).toBe(
      "Failed: Assistant. The model did not answer in time. (×3)",
    );
    expect(log.textContent).not.toContain("nvidia");
  });

  it("offers starters in an empty conversation and takes a prefilled question", async () => {
    stub(EMPTY_HISTORY);
    const { rerender } = render(
      <AgentChat
        startDate={START}
        timeZone={ZONE}
        disabled={false}
        onPlan={vi.fn()}
        onCandidates={vi.fn()}
        onWorkspaceChange={vi.fn()}
      />,
    );
    const box = await screen.findByRole("textbox", { name: "Message" });
    await userEvent.click(
      await screen.findByRole("button", {
        name: "I lost Thursday evening to a club event.",
      }),
    );
    expect(box.value).toBe("I lost Thursday evening to a club event.");
    rerender(
      <AgentChat
        startDate={START}
        timeZone={ZONE}
        disabled={false}
        onPlan={vi.fn()}
        onCandidates={vi.fn()}
        onWorkspaceChange={vi.fn()}
        prefill={{ text: "What should I change?", nonce: 1 }}
      />,
    );
    expect(box.value).toBe("What should I change?");
    expect(document.activeElement).toBe(box);
  });
});

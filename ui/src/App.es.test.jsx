// @vitest-environment jsdom
/** Spanish tests for the app shell: headline, steps, tabs and Settings. */
import {
  act,
  cleanup,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "./App.jsx";
import { saveLanguagePreference } from "./i18n/language.js";

const LOAD_WAIT = { timeout: 3000 };

/** Build a JSON `Response` like the API would send. */
function reply(status, body) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

/** An empty workspace; every other route is "not found", like a bare server. */
function stubEmptyWorkspace() {
  vi.stubGlobal("fetch", (path) =>
    Promise.resolve(
      String(path).endsWith("/workspace")
        ? reply(200, { tasks: [], busy: [] })
        : reply(404, { detail: "Not Found" }),
    ),
  );
}

beforeEach(() => saveLanguagePreference("es"));
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  sessionStorage.clear();
  localStorage.clear();
  saveLanguagePreference("auto");
});

describe("App in Spanish", () => {
  it("greets a new student in Spanish with no English left over", async () => {
    stubEmptyWorkspace();
    render(<App />);
    expect(
      await screen.findByRole(
        "heading",
        { level: 1, name: "Vamos a armar tu plan." },
        LOAD_WAIT,
      ),
    ).toBeTruthy();
    expect(screen.getByRole("button", { name: "Ajustes" })).toBeTruthy();
    const steps = screen.getByRole("list", { name: "Pasos" });
    expect(within(steps).getByText("Agregar tareas")).toBeTruthy();
    expect(within(steps).getByText("Revisar detalles")).toBeTruthy();
    expect(within(steps).getByText("Tu plan")).toBeTruthy();
    expect(screen.getByRole("navigation", { name: "Secciones" })).toBeTruthy();
    expect(screen.getByText("Buscar tareas")).toBeTruthy();
    expect(screen.queryByText("Let’s get you a plan.")).toBeNull();
    expect(screen.queryByRole("button", { name: "Settings" })).toBeNull();
  });

  it("shows the Spanish settings wrappers", async () => {
    stubEmptyWorkspace();
    render(<App />);
    await waitFor(
      () =>
        expect(screen.getByRole("button", { name: "Ajustes" })).toBeTruthy(),
      LOAD_WAIT,
    );
    await userEvent.click(screen.getByRole("button", { name: "Ajustes" }));
    // The "Ir a" list repeats each section name as a link, so ask for the
    // heading itself.
    expect(
      await screen.findByRole("heading", { name: "Historial de planes" }),
    ).toBeTruthy();
    expect(screen.getByText("Aún no hay planes.")).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Apariencia" })).toBeTruthy();
    expect(screen.queryByText("Plan history")).toBeNull();
  });

  it("keeps the newest language's notes when the switch lands during the first load", async () => {
    let release;
    const held = new Promise((resolve) => (release = resolve));
    const notes = {
      es: "Se omite el informe.",
      en: "The lab report is skipped.",
    };
    const asked = [];
    vi.stubGlobal("fetch", async (path, options) => {
      const url = String(path);
      if (url.endsWith("/workspace"))
        return reply(200, { tasks: [], busy: [] });
      if (url.endsWith("/versions/latest-approved")) {
        const lang = options.headers["X-Chat-Language"];
        asked.push(lang);
        // Only the very first answer is slow, like a busy server.
        if (asked.length === 1) await held;
        return reply(200, {
          plan: {
            version_id: "tri-1",
            approved_at: "2026-11-25T15:00:00Z",
            start_date: "2030-01-07",
            timezone: "America/New_York",
            sessions: [],
            titles: { lab: "Informe" },
            shortfalls: [
              {
                task_id: "lab",
                importance: "normal",
                remaining_minutes: 60,
                planned_minutes: 0,
                missing_blocks: 2,
              },
            ],
            explanation: notes[lang],
          },
        });
      }
      return reply(404, { detail: "Not Found" });
    });
    render(<App />);
    await waitFor(() => expect(asked).toEqual(["es"]), LOAD_WAIT);
    act(() => saveLanguagePreference("en"));
    release();
    expect(await screen.findByText(notes.en, {}, LOAD_WAIT)).toBeTruthy();
    expect(screen.queryByText(notes.es)).toBeNull();
  });

  it("does not keep notes asked for in another language after a switch and back", async () => {
    let releaseWorkspace;
    const held = new Promise((resolve) => (releaseWorkspace = resolve));
    let releasePlan;
    const heldPlan = new Promise((resolve) => (releasePlan = resolve));
    const notes = {
      es: "Se omite el informe.",
      en: "The lab report is skipped.",
    };
    const asked = [];
    let workspaceCalls = 0;
    vi.stubGlobal("fetch", async (path, options) => {
      const url = String(path);
      if (url.endsWith("/workspace")) {
        workspaceCalls += 1;
        if (workspaceCalls === 1) await held;
        return reply(200, { tasks: [], busy: [] });
      }
      if (url.endsWith("/versions/latest-approved")) {
        const lang = options.headers["X-Chat-Language"];
        asked.push(lang);
        if (asked.length === 1) await heldPlan;
        return reply(200, {
          plan: {
            version_id: "tri-1",
            approved_at: "2026-11-25T15:00:00Z",
            start_date: "2030-01-07",
            timezone: "America/New_York",
            sessions: [],
            titles: { lab: "Informe" },
            shortfalls: [
              {
                task_id: "lab",
                importance: "normal",
                remaining_minutes: 60,
                planned_minutes: 0,
                missing_blocks: 2,
              },
            ],
            explanation: notes[lang],
          },
        });
      }
      return reply(404, { detail: "Not Found" });
    });
    render(<App />);
    // Switch to English while the workspace is in flight, so the approval is
    // asked for in English, then back to Spanish before it answers.
    act(() => saveLanguagePreference("en"));
    releaseWorkspace();
    await waitFor(() => expect(asked).toEqual(["en"]), LOAD_WAIT);
    act(() => saveLanguagePreference("es"));
    releasePlan();
    expect(await screen.findByText(notes.es, {}, LOAD_WAIT)).toBeTruthy();
    expect(screen.queryByText(notes.en)).toBeNull();
  });

  it("saves one language at a time, newest last, and again after a delete", async () => {
    const calls = [];
    let running = 0;
    let overlapped = false;
    let releaseFirst;
    const first = new Promise((resolve) => (releaseFirst = resolve));
    vi.stubGlobal("fetch", async (path, options) => {
      const url = String(path);
      if (url.endsWith("/api/scheduling/language")) {
        running += 1;
        overlapped ||= running > 1;
        calls.push(JSON.parse(options.body).language);
        if (calls.length === 1) await first;
        running -= 1;
        return reply(200, { language: "es" });
      }
      if (
        url.endsWith("/api/intake/workspace") &&
        options?.method === "DELETE"
      ) {
        return new Response(null, { status: 204 });
      }
      if (url.endsWith("/workspace"))
        return reply(200, { tasks: [], busy: [] });
      return reply(404, { detail: "Not Found" });
    });
    render(<App />);
    await waitFor(() => expect(calls).toEqual(["es"]), LOAD_WAIT);
    // The first save is still in flight while the student switches twice.
    act(() => saveLanguagePreference("en"));
    act(() => saveLanguagePreference("es"));
    act(() => saveLanguagePreference("en"));
    releaseFirst();
    await waitFor(() => expect(calls).toEqual(["es", "en"]), LOAD_WAIT);
    expect(overlapped).toBe(false);
    // Deleting everything starts a new workspace, which needs it saved again.
    await userEvent.click(screen.getByRole("button", { name: "Settings" }));
    await userEvent.click(
      await screen.findByRole("button", { name: "Delete all my data" }),
    );
    await userEvent.click(
      await screen.findByRole("button", { name: "Delete everything" }),
    );
    await waitFor(() => expect(calls).toEqual(["es", "en", "en"]), LOAD_WAIT);
  });

  it("tells the server the language so the calendar feed matches it", async () => {
    const saved = [];
    vi.stubGlobal("fetch", (path, options) => {
      const url = String(path);
      if (url.endsWith("/api/scheduling/language")) {
        saved.push([options.method, JSON.parse(options.body).language]);
        return Promise.resolve(reply(200, { language: "es" }));
      }
      if (url.endsWith("/workspace")) {
        return Promise.resolve(reply(200, { tasks: [], busy: [] }));
      }
      return Promise.resolve(reply(404, { detail: "Not Found" }));
    });
    render(<App />);
    await userEvent.click(
      await screen.findByRole("button", { name: "Ajustes" }, LOAD_WAIT),
    );
    await waitFor(() => expect(saved).toEqual([["PUT", "es"]]), LOAD_WAIT);
    await userEvent.click(
      await screen.findByRole("radio", { name: "English" }),
    );
    await waitFor(() => expect(saved.at(-1)).toEqual(["PUT", "en"]), LOAD_WAIT);
    expect(saved).toHaveLength(2);
  });

  it("asks the server for its notes again, in the new language, on a switch", async () => {
    const paceHeaders = [];
    vi.stubGlobal("fetch", (path, options) => {
      const url = String(path);
      if (url.endsWith("/workspace")) {
        return Promise.resolve(reply(200, { tasks: [], busy: [] }));
      }
      if (url.endsWith("/api/scheduling/pace")) {
        paceHeaders.push(options.headers["X-Chat-Language"]);
        return Promise.resolve(reply(200, { suggestions: [] }));
      }
      return Promise.resolve(reply(404, { detail: "Not Found" }));
    });
    render(<App />);
    await userEvent.click(
      await screen.findByRole("button", { name: "Ajustes" }, LOAD_WAIT),
    );
    const before = paceHeaders.length;
    await userEvent.click(
      await screen.findByRole("radio", { name: "English" }),
    );
    await waitFor(() => expect(paceHeaders.at(-1)).toBe("en"), LOAD_WAIT);
    expect(paceHeaders.length).toBeGreaterThan(before);
    expect(new Set(paceHeaders.slice(0, before))).toEqual(new Set(["es"]));
    expect(screen.getByRole("button", { name: "Settings" })).toBeTruthy();
  });
});

// @vitest-environment jsdom
/**
 * The planning assistant, its quotes and its settings in Spanish, and the
 * language header on every chat request (an explicit choice overrides the
 * browser's language).
 */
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
import AssistantSettings from "./AssistantSettings.jsx";
import Citations from "./Citations.jsx";
import { saveLanguagePreference } from "./i18n/language.js";

const HISTORY = "/api/agent/history";
const PROPOSAL = {
  id: "p1",
  turn: "t1",
  kind: "set_constraints",
  summary: "Cambiar límites: bloquear el jueves por la tarde",
  payload: {},
  status: "pending",
  created: "2026-11-25T14:00:00Z",
};

const reply = (body, status = 200) =>
  new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });

/** Route requests by path; every call is recorded on the returned mock. */
function serve(history) {
  const mock = vi.fn((path, options = {}) => {
    if (path === HISTORY && !options.method)
      return Promise.resolve(reply(history));
    if (path === "/api/agent/chat")
      return Promise.resolve(
        reply({
          turn: "t2",
          outcome: "answer",
          reply: "Listo.",
          actions: [],
          proposals: [],
          candidates: [],
        }),
      );
    if (path.endsWith("/apply"))
      return Promise.resolve(
        reply({ proposal: PROPOSAL, plan: null, explanation: null }),
      );
    if (path.endsWith("/dismiss"))
      return Promise.resolve(reply({ id: "p1", status: "dismissed" }));
    throw Error(`Unexpected request ${path}`);
  });
  vi.stubGlobal("fetch", mock);
  return mock;
}

function renderChat() {
  render(
    <AgentChat
      startDate="2026-11-25"
      timeZone="America/New_York"
      disabled={false}
      onPlan={() => {}}
      onCandidates={() => {}}
      onWorkspaceChange={vi.fn().mockResolvedValue(undefined)}
    />,
  );
}

/** The `X-Chat-Language` header of the last request whose path `matches`. */
const languageOf = (mock, matches) => {
  const call = mock.mock.calls.findLast(([path]) => matches(path));
  return call[1].headers["X-Chat-Language"];
};

beforeEach(() => {
  sessionStorage.setItem(
    "deadline-rescue:model-key",
    JSON.stringify({
      provider: "gemini",
      model: "gemini-3-flash-preview",
      key: "SENTINEL-ui-key-0000",
    }),
  );
  saveLanguagePreference("es");
});
afterEach(() => {
  cleanup();
  sessionStorage.clear();
  localStorage.clear();
  saveLanguagePreference("auto");
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("AgentChat in Spanish", () => {
  it("shows Spanish chrome, starters and log names", async () => {
    serve({
      messages: [
        { turn: "t", role: "user", content: "Hola", created: "x" },
        { turn: "t", role: "assistant", content: "Hola.", created: "x" },
      ],
      actions: [
        {
          turn: "t",
          kind: "guardrail",
          name: "untrusted_data",
          status: "flagged",
          summary: "lab.pdf tiene texto de instrucciones.",
          created: "x",
        },
      ],
      proposals: [PROPOSAL],
    });
    renderChat();
    expect(
      await screen.findByRole("heading", {
        name: "Asistente de planificación",
      }),
    ).toBeTruthy();
    const list = screen.getByRole("list", { name: "Conversación" });
    expect(await within(list).findByText("Tú")).toBeTruthy();
    expect(within(list).getAllByText("Asistente").length).toBeGreaterThan(0);
    expect(screen.getByText("Registro de acciones (1)")).toBeTruthy();
    expect(
      screen.getByText(/Se ignoraron instrucciones del documento/),
    ).toBeTruthy();
    expect(screen.getByText("Marcado")).toBeTruthy();
    expect(
      screen.getByRole("list", { name: "Cambios propuestos" }),
    ).toBeTruthy();
    expect(screen.getByRole("button", { name: "Aplicar" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Descartar" })).toBeTruthy();
    expect(
      screen.getByRole("button", { name: "Borrar la conversación" }),
    ).toBeTruthy();
    expect(screen.getByRole("textbox", { name: "Mensaje" })).toBeTruthy();
    expect(screen.getByText("Adjuntar un PDF o .ics")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Enviar" })).toBeTruthy();
    expect(screen.queryByText("Planning assistant")).toBeNull();
    expect(screen.queryByText("Send")).toBeNull();
  });

  it("shows rest and exam proposals and their log names in Spanish", async () => {
    const summary =
      "Convierte el domingo en un día libre. Tu plan moverá las 2 sesiones del domingo.";
    const entry = (name, kind) => ({
      turn: "t",
      kind,
      name,
      status: "ok",
      summary: "Listo.",
      created: "x",
    });
    serve({
      messages: [],
      actions: [
        entry("propose_rest_update", "tool"),
        entry("propose_task_kind", "tool"),
        entry("set_rest", "proposal"),
        entry("set_task_kind", "proposal"),
      ],
      proposals: [{ ...PROPOSAL, kind: "set_rest", summary }],
    });
    renderChat();
    const cards = await screen.findByRole("list", {
      name: "Cambios propuestos",
    });
    expect(within(cards).getByText(summary)).toBeTruthy();
    const log = screen.getByText("Registro de acciones (4)").closest("details");
    for (const label of [
      "Propuso un cambio de descanso",
      "Propuso marcar un examen",
      "Cambio de descanso",
      "Marca de examen",
    ]) {
      expect(log.textContent).toContain(label);
    }
  });

  it("offers Spanish starters that fill the message box", async () => {
    serve({ messages: [], actions: [], proposals: [] });
    renderChat();
    const starter = await screen.findByRole("button", {
      name: "Planifica mi semana según lo que vence.",
    });
    await userEvent.click(starter);
    expect(screen.getByRole("textbox", { name: "Mensaje" }).value).toBe(
      "Planifica mi semana según lo que vence.",
    );
  });

  it("asks for a key in Spanish when none is saved", async () => {
    sessionStorage.clear();
    serve({ messages: [], actions: [], proposals: [] });
    renderChat();
    expect(
      await screen.findByRole("button", { name: "Agregar una clave" }),
    ).toBeTruthy();
    expect(screen.getByText(/Todo lo demás en la página/)).toBeTruthy();
  });

  it("sends chat, apply and dismiss requests with X-Chat-Language: es", async () => {
    const mock = serve({
      messages: [],
      actions: [],
      proposals: [PROPOSAL, { ...PROPOSAL, id: "p2" }],
    });
    renderChat();
    const box = await screen.findByRole("textbox", { name: "Mensaje" });
    await waitFor(() => expect(box.disabled).toBe(false));
    await userEvent.type(box, "Perdí la tarde");
    await userEvent.click(screen.getByRole("button", { name: "Enviar" }));
    await within(screen.getByRole("list", { name: "Conversación" })).findByText(
      "Listo.",
    );
    expect(languageOf(mock, (p) => p === "/api/agent/chat")).toBe("es");
    await userEvent.click(
      screen.getAllByRole("button", { name: "Aplicar" })[0],
    );
    await waitFor(() =>
      expect(languageOf(mock, (p) => p.endsWith("/apply"))).toBe("es"),
    );
    await userEvent.click(
      (await screen.findAllByRole("button", { name: "Descartar" }))[0],
    );
    await waitFor(() =>
      expect(languageOf(mock, (p) => p.endsWith("/dismiss"))).toBe("es"),
    );
    // The applied note is built by the interface, so it is Spanish too.
    expect(
      (await screen.findAllByText(/^Aplicado: Cambiar límites/)).length,
    ).toBeGreaterThan(0);
  });

  it("lets an explicit English choice override a Spanish browser", async () => {
    vi.spyOn(navigator, "languages", "get").mockReturnValue(["es-MX"]);
    saveLanguagePreference("en");
    const mock = serve({ messages: [], actions: [], proposals: [PROPOSAL] });
    renderChat();
    const box = await screen.findByRole("textbox", { name: "Message" });
    await waitFor(() => expect(box.disabled).toBe(false));
    await userEvent.type(box, "I lost the afternoon");
    await userEvent.click(screen.getByRole("button", { name: "Send" }));
    await within(screen.getByRole("list", { name: "Conversation" })).findByText(
      "Listo.",
    );
    expect(languageOf(mock, (p) => p === "/api/agent/chat")).toBe("en");
    await userEvent.click(screen.getByRole("button", { name: "Apply" }));
    await waitFor(() =>
      expect(languageOf(mock, (p) => p.endsWith("/apply"))).toBe("en"),
    );
  });

  it("confirms clearing in Spanish", async () => {
    serve({
      messages: [{ turn: "t", role: "user", content: "Hola", created: "x" }],
      actions: [],
      proposals: [],
    });
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
    renderChat();
    await userEvent.click(
      await screen.findByRole("button", { name: "Borrar la conversación" }),
    );
    expect(confirm).toHaveBeenCalledWith(
      expect.stringMatching(/^¿Borrar la conversación\?/),
    );
  });
});

describe("Citations in Spanish", () => {
  it("labels the quotes and the page in Spanish", () => {
    render(
      <Citations
        citations={[
          { quote: "Diez por ciento al día.", source: "programa.pdf", page: 3 },
        ]}
      />,
    );
    expect(
      screen.getByRole("region", { name: "De tus documentos" }),
    ).toBeTruthy();
    expect(screen.getByText("programa.pdf · página 3")).toBeTruthy();
  });
});

describe("AssistantSettings in Spanish", () => {
  it("shows Spanish labels and messages", async () => {
    render(<AssistantSettings />);
    expect(screen.getByRole("heading", { name: "Asistente" })).toBeTruthy();
    expect(screen.getByLabelText("Proveedor")).toBeTruthy();
    expect(screen.getByLabelText("Clave")).toBeTruthy();
    expect(screen.getByLabelText("Modelo")).toBeTruthy();
    expect(
      screen.getByRole("link", { name: "Obtener una clave de Gemini" }),
    ).toBeTruthy();
    expect(screen.getByRole("button", { name: "Mostrar" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Probar clave" })).toBeTruthy();
    await userEvent.type(screen.getByLabelText("Clave"), "SENTINEL-es-key");
    await userEvent.click(screen.getByRole("button", { name: "Guardar" }));
    expect(
      await screen.findByText(
        "Guardada para esta pestaña. Se borra al cerrarla.",
      ),
    ).toBeTruthy();
    await userEvent.click(
      screen.getByRole("button", { name: "Olvidar clave" }),
    );
    expect(
      await screen.findByText("Se quitó tu clave de este navegador."),
    ).toBeTruthy();
    expect(screen.queryByText("Assistant")).toBeNull();
  });
});

// @vitest-environment jsdom
/**
 * Tests for the Settings drawer's "Jump to" list: it is built from the
 * panel's own sections, follows sections that appear later and a change of
 * language, and a click moves focus to that section's heading.
 */
import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { afterEach, describe, expect, it } from "vitest";
import LanguageSettings from "./LanguageSettings.jsx";
import SettingsDrawer from "./SettingsDrawer.jsx";

afterEach(() => {
  cleanup();
  localStorage.clear();
  document.documentElement.removeAttribute("lang");
});

/** A settings card with a heading, as the real panels have. */
function Card({ id, title }) {
  return (
    <section aria-labelledby={id} className="panel">
      <h2 id={id}>{title}</h2>
      <p>{title} details</p>
    </section>
  );
}

/** A drawer whose second card only appears once "Load more" is pressed. */
function Harness() {
  const [more, setMore] = useState(false);
  return (
    <SettingsDrawer open onClose={() => {}}>
      <Card id="a" title="Alpha" />
      {more && <Card id="b" title="Beta" />}
      <button type="button" onClick={() => setMore(true)}>
        Load more
      </button>
    </SettingsDrawer>
  );
}

describe("SettingsDrawer jump list", () => {
  it("is hidden while there is only one section", () => {
    render(
      <SettingsDrawer open onClose={() => {}}>
        <Card id="a" title="Alpha" />
      </SettingsDrawer>,
    );
    expect(screen.queryByRole("navigation")).toBeNull();
  });

  it("lists every section, including ones that load later", async () => {
    const user = userEvent.setup();
    render(
      <SettingsDrawer open onClose={() => {}}>
        <Card id="a" title="Alpha" />
        <Card id="b" title="Beta" />
      </SettingsDrawer>,
    );
    const nav = await screen.findByRole("navigation", {
      name: "Jump to a section",
    });
    expect(
      within(nav)
        .getAllByRole("link")
        .map((a) => a.textContent),
    ).toEqual(["Alpha", "Beta"]);
    cleanup();

    render(<Harness />);
    expect(screen.queryByRole("navigation")).toBeNull();
    await user.click(screen.getByRole("button", { name: "Load more" }));
    const later = await screen.findByRole("navigation", {
      name: "Jump to a section",
    });
    expect(within(later).getAllByRole("link")).toHaveLength(2);
  });

  it("moves focus to the chosen section's heading without changing the URL", async () => {
    const user = userEvent.setup();
    render(
      <SettingsDrawer open onClose={() => {}}>
        <Card id="a" title="Alpha" />
        <Card id="b" title="Beta" />
      </SettingsDrawer>,
    );
    const before = window.location.href;
    const nav = await screen.findByRole("navigation");
    await user.click(within(nav).getByRole("link", { name: "Beta" }));
    expect(document.activeElement).toBe(
      screen.getByRole("heading", { name: "Beta" }),
    );
    expect(window.location.href).toBe(before);
  });

  it("follows a change of language", async () => {
    const user = userEvent.setup();
    render(
      <SettingsDrawer open onClose={() => {}}>
        <LanguageSettings />
        <Card id="b" title="Beta" />
      </SettingsDrawer>,
    );
    expect(await screen.findByRole("link", { name: "Language" })).toBeTruthy();
    await user.click(screen.getByRole("radio", { name: "Español" }));
    expect(await screen.findByRole("link", { name: "Idioma" })).toBeTruthy();
    expect(
      screen.getByRole("navigation", { name: "Ir a una sección" }),
    ).toBeTruthy();
  });
});

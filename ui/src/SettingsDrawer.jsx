/**
 * Settings: the things a student sets once and rarely touches, kept off the
 * main page so the plan stays the focus.
 *
 * A modal panel that slides in from the right. While open, the rest of the
 * page is `inert` (the parent passes that), focus moves to the panel
 * heading, Tab stays inside, and Escape, the Close button or a click on the
 * backdrop closes it and returns focus to the button that opened it.
 *
 * The panel is long, so a short "Jump to" list sits under the title. It is
 * built from the panel's own sections (each `<section aria-labelledby>` and
 * its heading), so a section added later shows up without touching this file,
 * and it follows the interface language.
 */
import { useEffect, useId, useRef, useState } from "react";
import { useI18n } from "./i18n/index.js";

/**
 * @param {object} props
 * @param {boolean} props.open
 * @param {() => void} props.onClose
 * @param {import("react").ReactNode} props.children Settings panels.
 */
export default function SettingsDrawer({ open, onClose, children }) {
  const { t } = useI18n();
  const titleId = useId();
  const panel = useRef(null);
  const heading = useRef(null);
  const sections = useSections(open, panel);

  useEffect(() => {
    if (!open) return;
    heading.current?.focus();
    const listener = (event) => onKeyDown(event, panel.current, onClose);
    document.addEventListener("keydown", listener);
    return () => document.removeEventListener("keydown", listener);
  }, [open, onClose]);

  if (!open) return null;

  return (
    <>
      {/* Clicking outside closes; keyboard users have Escape and Close. */}
      <button
        type="button"
        className="drawer-backdrop"
        aria-label={t("settings.closeLabel")}
        tabIndex={-1}
        onClick={onClose}
      />
      <div
        ref={panel}
        className="drawer"
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
      >
        <div className="panel-head">
          <h2 id={titleId} ref={heading} tabIndex={-1}>
            {t("settings.title")}
          </h2>
          <button type="button" className="secondary" onClick={onClose}>
            {t("settings.close")}
          </button>
        </div>
        {sections.length > 1 && (
          <nav aria-label={t("settings.jumpLabel")} className="jump-to">
            <span className="hint" aria-hidden="true">
              {t("settings.jump")}
            </span>
            <ul>
              {sections.map((item) => (
                <li key={item.id}>
                  <a href={`#${item.id}`} onClick={(e) => jump(e, item.id)}>
                    {item.label}
                  </a>
                </li>
              ))}
            </ul>
          </nav>
        )}
        {children}
      </div>
    </>
  );
}

/**
 * The panel's sections as `{id, label}` (the heading's id and text), kept up
 * to date while the panel is open: some sections arrive after the data loads
 * and their headings change with the language.
 *
 * @param {boolean} open
 * @param {{current: HTMLElement | null}} panel
 * @returns {{id: string, label: string}[]}
 */
function useSections(open, panel) {
  const [sections, setSections] = useState([]);
  useEffect(() => {
    const root = panel.current;
    if (!open || !root) return;
    const read = () => {
      const found = [
        ...root.querySelectorAll(":scope > section[aria-labelledby]"),
      ]
        .map((section) => {
          const id = section.getAttribute("aria-labelledby");
          const label = document.getElementById(id)?.textContent?.trim();
          return id && label ? { id, label } : null;
        })
        .filter(Boolean);
      // Keep the old array when nothing changed, so typing does not re-render.
      setSections((old) =>
        JSON.stringify(old) === JSON.stringify(found) ? old : found,
      );
    };
    read();
    const observer = new MutationObserver(read);
    observer.observe(root, {
      childList: true,
      subtree: true,
      characterData: true,
    });
    return () => observer.disconnect();
  }, [open, panel]);
  return sections;
}

/** Scroll to a section and move focus to its heading (no URL change). */
function jump(event, headingId) {
  event.preventDefault();
  const heading = document.getElementById(headingId);
  if (!heading) return;
  heading.closest("section")?.scrollIntoView?.({ block: "start" });
  heading.setAttribute("tabindex", "-1");
  heading.focus({ preventScroll: true });
}

/** Keep Tab inside the panel and close on Escape. */
function onKeyDown(event, panel, onClose) {
  if (event.key === "Escape") {
    event.stopPropagation();
    onClose();
    return;
  }
  if (event.key !== "Tab") return;
  const focusable = [
    ...panel.querySelectorAll(
      "button, [href], input, select, textarea, summary, [tabindex]:not([tabindex='-1'])",
    ),
  ].filter((el) => !el.disabled && el.offsetParent !== null);
  if (!focusable.length) return;
  const first = focusable[0];
  const last = focusable.at(-1);
  if (event.shiftKey && document.activeElement === first) {
    event.preventDefault();
    last.focus();
  } else if (!event.shiftKey && document.activeElement === last) {
    event.preventDefault();
    first.focus();
  }
}

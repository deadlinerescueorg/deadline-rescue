/**
 * Settings → Appearance: a light/dark mode and a colour palette.
 *
 * Both are native radio groups (radios in a fieldset with a legend), so they are
 * labelled and keyboard-operable for free: Tab reaches the group and the
 * arrow keys move the choice. A choice applies at once and is remembered on
 * this device; see theme.js for how it is stored and applied.
 */
import { useId, useState } from "react";
import { useI18n } from "./i18n/index.js";
import { applyTheme, MODES, PALETTES, readTheme, saveTheme } from "./theme.js";

export default function AppearanceSettings() {
  const { t } = useI18n();
  const titleId = useId();
  const name = useId();
  const [theme, setTheme] = useState(readTheme);

  /** Apply, remember and show one changed field of the theme. */
  function choose(field, value) {
    const next = { ...theme, [field]: value };
    applyTheme(next);
    saveTheme(next);
    setTheme(next);
  }

  return (
    <section aria-labelledby={titleId} className="panel appearance">
      <h2 id={titleId}>{t("appearance.title")}</h2>
      <p className="hint">{t("appearance.hint")}</p>
      <fieldset>
        <legend>{t("appearance.mode")}</legend>
        <div className="segmented">
          {MODES.map((mode) => (
            <label key={mode.id}>
              <input
                type="radio"
                name={`${name}-mode`}
                value={mode.id}
                checked={theme.mode === mode.id}
                onChange={() => choose("mode", mode.id)}
              />
              <span>{mode.label}</span>
            </label>
          ))}
        </div>
      </fieldset>
      <fieldset>
        <legend>{t("appearance.colour")}</legend>
        <div className="swatches">
          {PALETTES.map((palette) => (
            <label key={palette.id}>
              <input
                type="radio"
                name={`${name}-palette`}
                value={palette.id}
                checked={theme.palette === palette.id}
                onChange={() => choose("palette", palette.id)}
              />
              {/* The swatch carries its palette's own tokens (style.css). */}
              <span
                className="swatch"
                data-palette={palette.id}
                aria-hidden="true"
              />
              {palette.label}
            </label>
          ))}
        </div>
      </fieldset>
    </section>
  );
}

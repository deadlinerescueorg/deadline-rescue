/**
 * "Study limits": the workspace's hard planning constraints.
 *
 * Edits `GET/PUT /api/scheduling/constraints`:
 * `{daily_max_minutes: int|null, blocked: [{start, end, label}], revision}`
 * where `revision` counts saves. The PUT sends back the revision it loaded; a
 * 409 means another tab saved first, so the editor reloads the latest limits
 * and asks the student to review them instead of overwriting. The daily limit
 * is a multiple of 30 minutes (0..1440) and blocked periods are aware ISO
 * datetimes. Servers that also return `study_start`/`study_end`
 * ("HH:MM" or null) get study-hour inputs; otherwise those keys are never
 * sent, because the model forbids unknown fields.
 *
 * Blocked periods are stored as aware ISO strings and shown in the planning
 * time zone, so changing the zone re-displays the same instants instead of
 * silently shifting them. The panel hides itself when the server has no
 * constraints route (404/405).
 *
 * The same record carries the rest rules (`rest`), edited by the Rest
 * section rendered just after this one (see RestSettings). Both save against
 * one shared revision held here, so saving one never looks like "another tab
 * changed it" to the other. This form's PUT leaves `rest` out, which keeps
 * the saved rest rules as they are. `restFocus` opens Rest directly.
 */
import { useEffect, useId, useState } from "react";
import { isMissingRoute, json, requestJson } from "./api.js";
import { useI18n } from "./i18n/index.js";
import RestSettings from "./RestSettings.jsx";
import SectionStatus from "./SectionStatus.jsx";
import WhatIfPreview from "./WhatIfPreview.jsx";
import { durationShort, zoneName } from "./plan.js";
import { isoToZonedLocal, newId, zonedToIso } from "./time.js";

export const CONSTRAINTS = "/api/scheduling/constraints";
export const MAX_BLOCKED = 50;
const STEP = 30;

/** Slider range for the daily limit, in minutes (1 to 12 hours). */
const SLIDER_MIN = 60;
const SLIDER_MAX = 12 * 60;
/** Where the slider starts when the student turns a limit on. */
const DEFAULT_DAILY = 4 * 60;

/** Convert the server's constraints into editable form state. */
function toForm(data) {
  const daily = data?.daily_max_minutes;
  return {
    daily: Number.isInteger(daily) ? String(daily) : "",
    blocked: (Array.isArray(data?.blocked) ? data.blocked : []).map((b) => ({
      key: newId(),
      start: typeof b?.start === "string" ? b.start : null,
      end: typeof b?.end === "string" ? b.end : null,
      label: typeof b?.label === "string" ? b.label : "",
    })),
    studyHours: Boolean(data && ("study_start" in data || "study_end" in data)),
    studyStart: data?.study_start ?? "",
    studyEnd: data?.study_end ?? "",
  };
}

/** Build the PUT body from form state; `revision` is the one last loaded. */
function toBody(form, revision) {
  const body = {
    daily_max_minutes: form.daily === "" ? null : Number(form.daily),
    blocked: form.blocked.map(({ start, end, label }) => ({
      start,
      end,
      label: label.trim(),
    })),
  };
  if (form.studyHours) {
    body.study_start = form.studyStart || null;
    body.study_end = form.studyEnd || null;
  }
  if (Number.isInteger(revision)) body.revision = revision;
  return body;
}

/**
 * @param {object} props
 * @param {string} props.timeZone Planning zone for blocked-period inputs.
 * @param {boolean} props.disabled Lock the editor (page busy).
 * @param {(section: string, task: () => Promise<string>, focus?: (error: Error|null) => (HTMLElement|null)) => Promise<void>} props.run
 *   Run an action with page locking and per-section feedback.
 * @param {() => Promise<void>} props.onSaved Called after a successful save.
 * @param {object} props.feedback Latest action feedback (see SectionStatus).
 * @param {string} [props.startDate] First planning day, for "what if" previews.
 * @param {() => boolean} [props.onReplan] After a previewed save, asks the page
 *   to replan; returns whether it will (there is a plan to update).
 */
export default function StudyLimits({
  timeZone,
  disabled,
  run,
  onSaved,
  feedback,
  restFocus = 0,
  startDate,
  onReplan,
}) {
  const { t } = useI18n();
  const titleId = useId();
  const dailyId = useId();
  const [state, setState] = useState("loading");
  const [loadError, setLoadError] = useState("");
  const [attempt, setAttempt] = useState(0);
  const [form, setForm] = useState(() => toForm(null));
  // Revision of the limits the form was loaded from (undefined: server has none).
  // The Rest section saves against the same revision, so it lives here.
  const [revision, setRevision] = useState(undefined);
  // Saved rest rules, or null when the server has none to edit.
  const [rest, setRest] = useState(null);
  // Bumped when the rest rules are reloaded from elsewhere, to reset that form.
  const [restLoads, setRestLoads] = useState(0);

  /** Take in a whole limits record, as loaded after another tab saved. */
  function reload(latest) {
    setForm(toForm(latest));
    setRevision(latest?.revision);
    setRest(latest?.rest ?? null);
    setRestLoads((n) => n + 1);
  }

  useEffect(() => {
    let active = true;
    requestJson(CONSTRAINTS).then(
      (data) => {
        if (!active) return;
        setForm(toForm(data));
        setRevision(data?.revision);
        setRest(data?.rest ?? null);
        setState("ready");
      },
      (e) => {
        if (!active) return;
        if (isMissingRoute(e)) return setState("missing");
        setLoadError(e.message);
        setState("failed");
      },
    );
    return () => {
      active = false;
    };
  }, [attempt]);

  if (state === "missing") return null;

  const update = (changes) => setForm((f) => ({ ...f, ...changes }));
  const updateBlocked = (key, changes) =>
    setForm((f) => ({
      ...f,
      blocked: f.blocked.map((b) => (b.key === key ? { ...b, ...changes } : b)),
    }));
  const fieldId = (b, field) => `limits-${b.key}-${field}`;

  /** Save the limits; after a previewed save, replan through the usual path. */
  function save({ replan = false } = {}) {
    const body = toBody(form, revision);
    return run(
      "limits",
      async () => {
        let saved;
        try {
          saved = await requestJson(CONSTRAINTS, json(body, "PUT"));
        } catch (e) {
          if (e?.status !== 409) throw e;
          // Another tab saved first: show its limits rather than overwrite.
          reload(await requestJson(CONSTRAINTS));
          // Shown after the save lost a race; the editor is reloaded.
          throw new Error(t("studyLimits.changedElsewhere"), { cause: e });
        }
        setForm(toForm(saved ?? body));
        setRevision(saved?.revision);
        await onSaved();
        if (replan && onReplan?.()) {
          return t("studyLimits.savedReplan");
        }
        return t("studyLimits.saved");
      },
      (error) => {
        const problem = error?.fields?.[0]?.loc ?? [];
        const index = problem.indexOf("blocked");
        if (index >= 0 && typeof problem[index + 1] === "number") {
          const b = form.blocked[problem[index + 1]];
          const field = problem[index + 2] === "end" ? "end" : "start";
          if (b) return document.getElementById(fieldId(b, field));
        }
        if (problem.includes("daily_max_minutes"))
          return document.getElementById(dailyId);
        return document.getElementById(titleId);
      },
    );
  }

  const daily = form.daily === "" ? null : Number(form.daily);
  // Keep an unusual saved value (say 30 minutes) reachable on the slider.
  const sliderMin = Math.min(SLIDER_MIN, daily ?? SLIDER_MIN);
  const sliderMax = Math.max(SLIDER_MAX, daily ?? SLIDER_MAX);
  const perDay =
    daily === null
      ? ""
      : t("studyLimits.perDay", { time: durationShort(daily) });
  const limitsPanel = (
    <section aria-labelledby={titleId} className="panel">
      <h2 id={titleId} tabIndex={-1}>
        {t("studyLimits.title")}
      </h2>
      <p className="hint">
        {t("studyLimits.hint", { zone: zoneName(timeZone) })}
      </p>
      {state === "loading" && <p>{t("studyLimits.loading")}</p>}
      {state === "failed" && (
        <p className="error" role="alert">
          {t("studyLimits.loadFailed", { error: loadError })}{" "}
          <button
            type="button"
            className="link"
            onClick={() => {
              setState("loading");
              setAttempt((n) => n + 1);
            }}
          >
            {t("studyLimits.tryAgain")}
          </button>
        </p>
      )}
      {state === "ready" && (
        <form
          onSubmit={(e) => {
            e.preventDefault();
            save();
          }}
        >
          <fieldset disabled={disabled}>
            <legend className="visually-hidden">
              {t("studyLimits.title")}
            </legend>
            <label className="check">
              <input
                type="checkbox"
                checked={daily !== null}
                onChange={(e) =>
                  update({
                    daily: e.target.checked ? String(DEFAULT_DAILY) : "",
                  })
                }
              />
              {t("studyLimits.limitDaily")}
            </label>
            {daily !== null && (
              <div className="slider-row">
                <label htmlFor={dailyId} className="visually-hidden">
                  {t("studyLimits.mostPerDay")}
                </label>
                <input
                  id={dailyId}
                  type="range"
                  min={sliderMin}
                  max={sliderMax}
                  step={STEP}
                  value={daily}
                  aria-valuetext={perDay}
                  onChange={(e) => update({ daily: e.target.value })}
                />
                <output htmlFor={dailyId}>{perDay}</output>
              </div>
            )}
            {form.studyHours && (
              <div className="fields">
                <label>
                  {t("studyLimits.hoursStart")}
                  <input
                    type="time"
                    step={1800}
                    value={form.studyStart}
                    onChange={(e) => update({ studyStart: e.target.value })}
                  />
                </label>
                <label>
                  {t("studyLimits.hoursEnd")}
                  <input
                    type="time"
                    step={1800}
                    value={form.studyEnd}
                    onChange={(e) => update({ studyEnd: e.target.value })}
                  />
                </label>
              </div>
            )}
            <h3>{t("studyLimits.blockedHeading")}</h3>
            {form.blocked.length === 0 && (
              <p className="hint">{t("studyLimits.blockedNone")}</p>
            )}
            {form.blocked.map((b, i) => (
              <fieldset key={b.key} className="blocked">
                <legend>{t("studyLimits.blockedPeriod", { n: i + 1 })}</legend>
                <div className="fields">
                  <label>
                    {t("studyLimits.starts")}
                    <input
                      id={fieldId(b, "start")}
                      type="datetime-local"
                      required
                      value={b.start ? isoToZonedLocal(b.start, timeZone) : ""}
                      onChange={(e) =>
                        updateBlocked(b.key, {
                          start: zonedToIso(e.target.value, timeZone),
                        })
                      }
                    />
                  </label>
                  <label>
                    {t("studyLimits.ends")}
                    <input
                      id={fieldId(b, "end")}
                      type="datetime-local"
                      required
                      value={b.end ? isoToZonedLocal(b.end, timeZone) : ""}
                      onChange={(e) =>
                        updateBlocked(b.key, {
                          end: zonedToIso(e.target.value, timeZone),
                        })
                      }
                    />
                  </label>
                  <label>
                    {t("studyLimits.label")}
                    <input
                      maxLength={200}
                      value={b.label}
                      onChange={(e) =>
                        updateBlocked(b.key, { label: e.target.value })
                      }
                    />
                  </label>
                </div>
                <button
                  type="button"
                  className="link"
                  onClick={() =>
                    setForm((f) => ({
                      ...f,
                      blocked: f.blocked.filter((v) => v.key !== b.key),
                    }))
                  }
                >
                  {t("studyLimits.removeBlocked", { n: i + 1 })}
                </button>
              </fieldset>
            ))}
            <div className="row">
              <button
                type="button"
                className="secondary"
                disabled={form.blocked.length >= MAX_BLOCKED}
                onClick={() =>
                  update({
                    blocked: [
                      ...form.blocked,
                      { key: newId(), start: null, end: null, label: "" },
                    ],
                  })
                }
              >
                {t("studyLimits.addBlocked")}
              </button>
              <button>{t("studyLimits.save")}</button>
            </div>
            <WhatIfPreview
              build={() => ({ limits: toBody(form, revision) })}
              resetKey={JSON.stringify(toBody(form, revision))}
              startDate={startDate}
              timeZone={timeZone}
              disabled={disabled}
              context={t("studyLimits.previewContext")}
              onConflict={async () => reload(await requestJson(CONSTRAINTS))}
              onSave={() => save({ replan: true })}
            />
          </fieldset>
        </form>
      )}
      <SectionStatus section="limits" feedback={feedback} />
    </section>
  );
  return (
    <>
      {limitsPanel}
      {state === "ready" && rest && (
        <RestSettings
          key={restLoads}
          saved={rest}
          revision={revision}
          disabled={disabled}
          run={run}
          onSaved={async (record) => {
            setRevision(record?.revision);
            setRest(record?.rest ?? rest);
            await onSaved();
          }}
          onReloaded={(latest) => {
            setForm(toForm(latest));
            setRevision(latest?.revision);
            setRest(latest?.rest ?? null);
          }}
          feedback={feedback}
          focusNonce={restFocus}
          startDate={startDate}
          timeZone={timeZone}
          onReplan={onReplan}
        />
      )}
    </>
  );
}

import { useEffect, useId, useMemo, useRef, useState } from "react";
import { json, requestJson } from "./api.js";
import { dateTimeFormat } from "./i18n/format.js";
import { useI18n } from "./i18n/index.js";
import PlanComparison from "./PlanComparison.jsx";
import { durationShort, zoneName } from "./plan.js";
import { mergeMoves } from "./planComparison.js";
import { CONSTRAINTS, MAX_BLOCKED } from "./StudyLimits.jsx";
import {
  isPlanningDay,
  isTimeZone,
  timeOfDay,
  WINDOW_DAYS,
  zonedToIso,
} from "./time.js";
import WeeklySchedule from "./WeeklySchedule.jsx";
import { WHAT_IF } from "./WhatIfPreview.jsx";

const PREVIEW_DELAY = 350;
const STEP = 30;
const SLIDER_MAX = 12 * 60;
const EVENING_START = "18:00";
const EVENING_END = "22:00";

function eveningOptions(startDate, timeZone) {
  const day = new Date(`${startDate}T00:00:00Z`);
  const now = new Date();
  return Array.from({ length: WINDOW_DAYS }, () => {
    const key = day.toISOString().slice(0, 10);
    day.setUTCDate(day.getUTCDate() + 1);
    return {
      key,
      start: zonedToIso(`${key}T${EVENING_START}`, timeZone),
      end: zonedToIso(`${key}T${EVENING_END}`, timeZone),
    };
  }).filter(({ end }) => end && Date.parse(end) > now.getTime());
}

/** Debounce edits and let only one solve run. The latest input wins when
 * the current request settles, including after closing and reopening. */
function useLivePreview(body, key, enabled) {
  const [pending, setPending] = useState(false);
  const [outcome, setOutcome] = useState(null);
  const settled = outcome?.key;

  useEffect(() => {
    if (!enabled || !body || pending || settled === key) return;
    const timer = setTimeout(async () => {
      setPending(true);
      try {
        const result = await requestJson(WHAT_IF, json(JSON.parse(body)));
        setOutcome({ key, result });
      } catch (error) {
        setOutcome({ key, error });
      } finally {
        setPending(false);
      }
    }, PREVIEW_DELAY);
    return () => clearTimeout(timer);
  }, [body, enabled, key, pending, settled]);

  return outcome?.key === key ? outcome : null;
}

/** Try a limit or an evening off using the real planner, then save explicitly. */
export default function LiveWhatIf({
  startDate,
  timeZone,
  baselineVersion,
  tasks,
  busy = [],
  disabled = false,
  run,
  onSaved,
}) {
  const { t, lang } = useI18n();
  const panelId = useId();
  const calendarId = useId();
  const hoursId = useId();
  const slider = useRef(null);
  const [open, setOpen] = useState(false);
  const [loaded, setLoaded] = useState(null);
  const [loadError, setLoadError] = useState(null);
  const [loadVersion, setLoadVersion] = useState(0);
  const [attempt, setAttempt] = useState(0);
  const [draftDaily, setDraftDaily] = useState(undefined);
  const [evening, setEvening] = useState("");
  const [saving, setSaving] = useState(false);
  const validWindow = useMemo(
    () => isPlanningDay(startDate) && isTimeZone(timeZone),
    [startDate, timeZone],
  );
  const evenings = useMemo(
    () => (open && validWindow ? eveningOptions(startDate, timeZone) : []),
    [open, validWindow, startDate, timeZone],
  );

  function reload() {
    setLoaded(null);
    setLoadError(null);
    setDraftDaily(undefined);
    setEvening("");
    setLoadVersion((version) => version + 1);
  }

  useEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    requestJson(CONSTRAINTS, { signal: controller.signal }).then(
      (record) => {
        if (!controller.signal.aborted) setLoaded(record);
      },
      (error) => {
        if (!controller.signal.aborted) setLoadError(error);
      },
    );
    return () => controller.abort();
  }, [open, loadVersion]);

  const savedDaily = loaded?.daily_max_minutes ?? null;
  const daily = draftDaily === undefined ? savedDaily : draftDaily;
  // The final slider step clears the limit. Zero remains a real limit.
  // It must sit on the slider's step grid or a saved limit like 735 could
  // never be cleared.
  const unlimited =
    Math.ceil(Math.max(SLIDER_MAX, savedDaily ?? 0) / STEP) * STEP + STEP;
  const blocked = loaded?.blocked ?? [];
  const roomToBlock = blocked.length < MAX_BLOCKED;
  const availableEvenings = evenings.filter(
    ({ start, end }) =>
      !blocked.some(
        (block) =>
          Date.parse(block.start) <= Date.parse(start) &&
          Date.parse(block.end) >= Date.parse(end),
      ),
  );
  const selected =
    roomToBlock && availableEvenings.find(({ key }) => key === evening);
  const proposal =
    loaded && (daily !== savedDaily || selected)
      ? {
          revision: loaded.revision,
          daily_max_minutes: daily,
          study_start: loaded.study_start,
          study_end: loaded.study_end,
          blocked: selected
            ? [
                ...blocked,
                {
                  start: selected.start,
                  end: selected.end,
                  label: t("whatIf.live.eveningLabel"),
                },
              ]
            : blocked,
        }
      : null;
  const body = proposal
    ? JSON.stringify({
        start_date: startDate,
        timezone: timeZone,
        ...(baselineVersion ? { baseline_version_id: baselineVersion } : {}),
        limits: proposal,
      })
    : null;
  // Logging work or a check-in changes the saved tasks without changing the
  // proposal, so the saved work is part of the preview's identity.
  const work = JSON.stringify(
    tasks.map(({ id, revision, minutes }) => [id, revision, minutes]),
  );
  const key = JSON.stringify([body, lang, loadVersion, attempt, work]);
  const locked = disabled || saving || !validWindow;
  const outcome = useLivePreview(body, key, open && !locked);
  const result = body && outcome?.result;
  const canShowCalendar =
    result?.status === "fits" || result?.status === "triage";

  async function apply() {
    if (locked || !result) return;
    setSaving(true);
    try {
      await run("live-what-if", async () => {
        let draft;
        try {
          if (canShowCalendar) {
            draft = await requestJson(
              `${WHAT_IF}/apply-limits`,
              json({
                start_date: startDate,
                timezone: timeZone,
                baseline_version_id: result.baseline_version_id,
                limits: proposal,
                preview_revision: result.preview_revision,
                status: result.status,
                sessions: result.sessions,
              }),
            );
          } else {
            await requestJson(CONSTRAINTS, json(proposal, "PUT"));
          }
        } catch (error) {
          if (error.status === 409) reload();
          throw error;
        }
        setOpen(false);
        await onSaved(result.status, draft);
        return t(draft ? "whatIf.compare.saved" : "studyLimits.savedReplan");
      });
    } finally {
      setSaving(false);
    }
  }

  function toggle() {
    if (open) setOpen(false);
    else {
      reload();
      setOpen(true);
    }
  }

  const dayFormat = dateTimeFormat({
    weekday: "short",
    month: "short",
    day: "numeric",
    timeZone: "UTC",
  });
  const limitText =
    daily === null
      ? t("whatIf.live.unlimited")
      : t("studyLimits.perDay", { time: durationShort(daily) });
  // One replay step per run of back-to-back moves, as in the comparison.
  const replayMoves = useMemo(
    () =>
      mergeMoves(result?.changes?.moved ?? []).map(({ before, after }) => ({
        previous: before,
        current: after,
      })),
    [result],
  );
  const lines = (result?.explanation ?? "").split("\n").filter(Boolean);

  return (
    <div className="live-whatif">
      <button
        type="button"
        className="secondary"
        aria-expanded={open}
        aria-controls={panelId}
        disabled={locked}
        onClick={toggle}
      >
        {open ? t("whatIf.live.close") : t("whatIf.live.open")}
      </button>
      <div id={panelId}>
        {open && (
          <div className="live-whatif__editor">
            {!loaded && !loadError && (
              <p role="status">{t("studyLimits.loading")}</p>
            )}
            {loadError && (
              <p className="error" role="alert">
                {t("studyLimits.loadFailed", { error: loadError.message })}{" "}
                <button
                  type="button"
                  className="link"
                  disabled={locked}
                  onClick={reload}
                >
                  {t("studyLimits.tryAgain")}
                </button>
              </p>
            )}
            {loaded && (
              <>
                <fieldset className="live-whatif__controls" disabled={locked}>
                  <label>
                    <span className="live-whatif__label">
                      {t("whatIf.live.daily")}
                      <output aria-hidden="true">{limitText}</output>
                    </span>
                    <input
                      ref={slider}
                      type="range"
                      min={0}
                      max={unlimited}
                      step={STEP}
                      value={daily ?? unlimited}
                      aria-label={t("whatIf.live.daily")}
                      aria-valuetext={limitText}
                      onChange={(event) => {
                        const minutes = Number(event.target.value);
                        setDraftDaily(minutes === unlimited ? null : minutes);
                      }}
                    />
                  </label>
                  <label>
                    {t("whatIf.live.evening")}
                    <select
                      value={evening}
                      aria-describedby={hoursId}
                      disabled={!roomToBlock || !availableEvenings.length}
                      onChange={(event) => setEvening(event.target.value)}
                    >
                      <option value="">{t("whatIf.live.none")}</option>
                      {availableEvenings.map(({ key: day }) => (
                        <option key={day} value={day}>
                          {dayFormat.format(new Date(`${day}T00:00:00Z`))}
                        </option>
                      ))}
                    </select>
                  </label>
                </fieldset>
                <p id={hoursId} className="hint">
                  {roomToBlock
                    ? t("whatIf.live.hours", {
                        from: timeOfDay(EVENING_START),
                        to: timeOfDay(EVENING_END),
                        zone: zoneName(timeZone),
                      })
                    : t("whatIf.live.maximumBlocked")}
                </p>
                <p className="visually-hidden" role="status">
                  {body && !outcome ? t("whatIf.working") : result?.summary}
                </p>
                <p className="notice" aria-hidden="true">
                  {body && !outcome ? t("whatIf.working") : ""}
                </p>
                {body && outcome?.error && (
                  <p className="error" role="alert">
                    {outcome.error.message}{" "}
                    <button
                      type="button"
                      className="link"
                      disabled={locked}
                      onClick={
                        outcome.error.status === 409
                          ? reload
                          : () => setAttempt((n) => n + 1)
                      }
                    >
                      {outcome.error.status === 409
                        ? t("whatIf.live.reload")
                        : t("studyLimits.tryAgain")}
                    </button>
                  </p>
                )}
                {result && (
                  <section
                    aria-labelledby={calendarId}
                    className={`whatif__result whatif__result--${result.status}`}
                  >
                    <h3 id={calendarId}>{t("whatIf.live.schedule")}</h3>
                    <p className="whatif__summary">{result.summary}</p>
                    {lines.length > 0 && (
                      <details>
                        <summary>{t("whatIf.details")}</summary>
                        <ul className="whatif__lines">
                          {lines.map((line, index) => (
                            <li key={index}>{line}</li>
                          ))}
                        </ul>
                      </details>
                    )}
                    {canShowCalendar && result.has_baseline && (
                      <PlanComparison
                        {...{ result, startDate, timeZone, tasks }}
                      />
                    )}
                    {canShowCalendar && (
                      <details open={!result.has_baseline}>
                        <summary>{t("whatIf.compare.calendar")}</summary>
                        {!result.has_baseline && (
                          <p className="hint">
                            {t("whatIf.compare.noBaseline")}
                          </p>
                        )}
                        <WeeklySchedule
                          startDate={startDate}
                          timeZone={timeZone}
                          tasks={tasks}
                          sessions={result.sessions}
                          changes={result.changes}
                          replayMoves={replayMoves}
                          busy={[...busy, ...proposal.blocked]}
                        />
                      </details>
                    )}
                    <div className="actions">
                      <button type="button" disabled={locked} onClick={apply}>
                        {t(
                          canShowCalendar
                            ? "whatIf.compare.keep"
                            : "whatIf.live.apply",
                        )}
                      </button>
                      <button
                        type="button"
                        className="secondary"
                        disabled={locked}
                        onClick={() => {
                          setDraftDaily(undefined);
                          setEvening("");
                          setAttempt((n) => n + 1);
                          slider.current?.focus();
                        }}
                      >
                        {t(
                          result.has_baseline
                            ? "whatIf.compare.keepCurrent"
                            : "whatIf.live.reset",
                        )}
                      </button>
                    </div>
                  </section>
                )}
              </>
            )}
          </div>
        )}
      </div>
    </div>
  );
}

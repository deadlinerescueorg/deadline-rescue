/**
 * "How did it go?": one tap per finished session to say Done, Partly or
 * Missed.
 *
 * Sessions whose end time has passed and that have no check-in yet are listed
 * compactly. Done logs the whole session as completed work, Partly logs the
 * minutes the student picks (15, 30 or 45 when they fit, or any number up to
 * the session length) and Missed logs nothing. The server remembers each
 * answer, so the same session is never asked about twice, even after a reload.
 *
 * Missed and Partly then offer one action, "Fit the rest into my week"; so does Done
 * when it was the last session of the plan. The result is announced through a
 * polite live region, and focus moves to it because the row that held the
 * pressed button disappears.
 *
 * Each row can also "Start session" in the focus view, for a session done
 * late. When the focus timer times a row's session, Done and Partly send its
 * real minutes as `actual_minutes` and Partly starts from them.
 */
import { useEffect, useId, useRef, useState } from "react";
import { json, requestJson } from "./api.js";
import { isLongRun, matchesSession, prefill } from "./focusTimer.js";
import {
  awaitingCheckIn,
  checkInKey,
  clockRange,
  durationWords,
  relativeDay,
  shortTitle,
} from "./plan.js";
import { formatDuration } from "./i18n/format.js";
import { t, useI18n } from "./i18n/index.js";

/** Minutes offered as one-tap choices for a partly done session. */
const PRESET_MINUTES = [15, 30, 45];
const MS_PER_MINUTE = 60_000;

/** Minutes in a merged session block. */
const lengthOf = (block) =>
  Math.round((Date.parse(block.end) - Date.parse(block.start)) / MS_PER_MINUTE);

/** "Today, 9:00–10:00 AM" ("Hoy, 9:00–10:00"): when a session was planned. */
function whenText(block, timeZone, now) {
  const day = relativeDay(block.start, timeZone, now);
  const label = day.charAt(0).toUpperCase() + day.slice(1);
  return t("checkIns.when", {
    day: label,
    range: clockRange(block.start, block.end, timeZone),
  });
}

/**
 * The focus timer's real minutes for this answer, read at the moment of the
 * tap, or null when the session is not the timed one (or was missed).
 */
function timedMinutes(timer, version, block, outcome) {
  if (outcome === "missed" || !matchesSession(timer, version, block))
    return null;
  return prefill(timer, Date.now()).actual;
}

/** Whether this row's session is timed and the timer ran far past the plan. */
function longRunFor(timer, version, block) {
  return matchesSession(timer, version, block) && isLongRun(timer, Date.now());
}

/** Progress offered for "Partly" on the timed session, as input text. */
function timedPartly(timer, version, block) {
  return matchesSession(timer, version, block)
    ? String(prefill(timer, Date.now()).partly)
    : "";
}

/** The sentence announced after an answer was saved. */
function resultText(receipt) {
  const logged = receipt.logged_minutes;
  const time = logged ? durationWords(logged) : "";
  if (receipt.outcome === "done") {
    return logged
      ? t("checkIns.result.doneLogged", { time })
      : t("checkIns.result.doneNone");
  }
  if (receipt.outcome === "partly") {
    return logged
      ? t("checkIns.result.partlyLogged", { time })
      : t("checkIns.result.partlyNone");
  }
  // The offer's button sits right below, so the message itself stays short.
  return t("checkIns.result.missed");
}

/**
 * @param {object} props
 * @param {string} props.version Approved plan version the sessions belong to.
 * @param {object[]} props.tasks Assignments, for titles.
 * @param {object[]} props.sessions The plan's sessions (30-minute blocks).
 * @param {object[]} props.checkIns Check-ins already recorded for this version.
 * @param {string} props.timeZone IANA zone of the plan.
 * @param {Date} [props.now] The current time (tests pass a fixed one).
 * @param {boolean} [props.disabled] Lock the buttons (another request runs).
 * @param {(receipt: object) => Promise<void>|void} [props.onChecked] Called
 *   after the server stored an answer, so the page can update its progress.
 * @param {Function} [props.onRecover] Inspect options for a missed session.
 * @param {() => void} props.onReplan Start "Fit the rest into my week".
 * @param {object|null} [props.timer] The focus timer, if one exists.
 * @param {(block: object) => void} [props.onStart] Start timing a session;
 *   without it no "Start session" button is shown.
 * @param {() => void} [props.onReturn] Reopen the timed session.
 * @param {() => void} [props.onReview] Open the focus view's check-in for a
 *   timed session that ran far past the plan, instead of saving from here.
 */
export default function CheckIns({
  version,
  tasks,
  sessions,
  checkIns,
  timeZone,
  now = new Date(),
  disabled = false,
  onChecked = () => {},
  onReplan,
  onRecover,
  timer = null,
  onStart,
  onReturn = () => {},
  onReview,
}) {
  // Subscribes to language changes; helpers above call the module-level `t`.
  useI18n();
  const headingId = useId();
  const status = useRef(null);
  const [local, setLocal] = useState([]);
  const [open, setOpen] = useState(null);
  const [custom, setCustom] = useState("");
  const [customError, setCustomError] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  // The saved receipt, not its sentence, so the sentence is written in the
  // language shown now even if the student switches after answering.
  const [result, setResult] = useState({ receipt: null, offer: false });
  const resultSentence = result.receipt ? resultText(result.receipt) : "";
  const titles = new Map((tasks ?? []).map((task) => [task.id, task.title]));
  const waiting = awaitingCheckIn(sessions, [...checkIns, ...local], now);
  const locked = disabled || saving;

  // The pressed row disappears; keep keyboard and screen reader users here.
  useEffect(() => {
    if (result.receipt) status.current?.focus();
  }, [result]);

  async function submit(block, outcome, minutes) {
    if (saving) return;
    // A timer that ran far past the plan may have been left running: let
    // the focus view ask for the real minutes before anything is saved.
    if (outcome !== "missed" && onReview && longRunFor(timer, version, block)) {
      onReview();
      return;
    }
    setSaving(true);
    setError("");
    const body = { task_id: block.task_id, start: block.start, outcome };
    if (minutes !== undefined) body.minutes = minutes;
    const actual = timedMinutes(timer, version, block, outcome);
    if (actual !== null) body.actual_minutes = actual;
    let receipt;
    try {
      receipt = await requestJson(
        `/api/scheduling/versions/${encodeURIComponent(version)}/checkins`,
        json(body),
      );
    } catch (e) {
      setError(e.message || t("checkIns.failed"));
      setSaving(false);
      return;
    }
    setLocal((current) => [...current, receipt]);
    setOpen(null);
    setCustom("");
    setCustomError("");
    const last = !sessions.some(
      (s) => Date.parse(s.start) >= Date.parse(block.end),
    );
    const offer = !receipt.superseded && (receipt.outcome !== "done" || last);
    setResult({ receipt, offer });
    try {
      await onChecked(receipt);
    } catch {
      setError(t("checkIns.staleProgress"));
    }
    setSaving(false);
  }

  function submitCustom(event, block) {
    event.preventDefault();
    const minutes = Number(custom);
    const length = lengthOf(block);
    if (!Number.isInteger(minutes) || minutes < 1 || minutes > length) {
      setCustomError(t("checkIns.customRange", { max: length }));
      return;
    }
    setCustomError("");
    submit(block, "partly", minutes);
  }

  if (!waiting.length && !resultSentence && !error) return null;
  return (
    <section
      id="session-checkins"
      className="checkins"
      aria-labelledby={headingId}
    >
      <h3 id={headingId}>{t("checkIns.heading")}</h3>
      <p
        role="status"
        ref={status}
        tabIndex={-1}
        className="status-line checkins__status"
      >
        {resultSentence}
      </p>
      {result.offer && (
        <p>
          <button
            type="button"
            disabled={locked}
            onClick={() => {
              setResult({ receipt: null, offer: false });
              onReplan();
            }}
          >
            {t("checkIns.replan")}
          </button>
          {onRecover && result.receipt?.outcome === "missed" && (
            <button
              type="button"
              className="secondary"
              disabled={locked}
              onClick={() => onRecover(result.receipt)}
            >
              {t("deadlineMap.recover")}
            </button>
          )}
        </p>
      )}
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {waiting.length > 0 && (
        <ul className="checkins__list">
          {waiting.map((block) => {
            const key = checkInKey(block.task_id, block.start);
            const title = shortTitle(
              titles.get(block.task_id) ?? t("checkIns.sessionFallback"),
            );
            const length = lengthOf(block);
            const choices = PRESET_MINUTES.filter((m) => m <= length);
            const timed = matchesSession(timer, version, block);
            return (
              <li key={key} className="checkins__item">
                <div className="checkins__what">
                  <strong>{title}</strong>
                  <span>{whenText(block, timeZone, now)}</span>
                </div>
                <div className="checkins__actions">
                  <button
                    type="button"
                    className="secondary"
                    disabled={locked}
                    onClick={() => submit(block, "done")}
                  >
                    {t("checkIns.done")}
                    <span className="visually-hidden">, {title}</span>
                  </button>
                  <button
                    type="button"
                    className="secondary"
                    aria-expanded={open === key}
                    disabled={locked}
                    onClick={() => {
                      setOpen(open === key ? null : key);
                      // A timed session starts from the real minutes.
                      setCustom(timedPartly(timer, version, block));
                      setCustomError("");
                    }}
                  >
                    {t("checkIns.partly")}
                    <span className="visually-hidden">, {title}</span>
                  </button>
                  <button
                    type="button"
                    className="secondary"
                    disabled={locked}
                    onClick={() => submit(block, "missed")}
                  >
                    {t("checkIns.missed")}
                    <span className="visually-hidden">, {title}</span>
                  </button>
                  {onStart &&
                    (timed ? (
                      <button
                        type="button"
                        className="secondary"
                        onClick={onReturn}
                      >
                        {t("checkIns.returnToSession")}
                      </button>
                    ) : (
                      <button
                        type="button"
                        className="secondary"
                        disabled={locked || Boolean(timer)}
                        onClick={() => onStart(block)}
                      >
                        {t("checkIns.startSession")}
                        <span className="visually-hidden">, {title}</span>
                      </button>
                    ))}
                </div>
                {open === key && (
                  <div
                    className="checkins__minutes"
                    role="group"
                    aria-label={t("checkIns.minutesGroup", { title })}
                  >
                    {choices.map((minutes) => (
                      <button
                        type="button"
                        key={minutes}
                        className="secondary"
                        disabled={locked}
                        onClick={() => submit(block, "partly", minutes)}
                      >
                        {formatDuration(minutes, { compact: true })}
                      </button>
                    ))}
                    <form
                      className="checkins__custom"
                      noValidate
                      onSubmit={(event) => submitCustom(event, block)}
                    >
                      <label>
                        {t("checkIns.otherMinutes")}
                        <input
                          type="number"
                          inputMode="numeric"
                          min={1}
                          max={length}
                          value={custom}
                          onChange={(event) => setCustom(event.target.value)}
                        />
                      </label>
                      <button
                        type="submit"
                        className="secondary"
                        disabled={locked}
                      >
                        {t("checkIns.logMinutes")}
                      </button>
                    </form>
                    {customError && (
                      <p className="error" role="alert">
                        {customError}
                      </p>
                    )}
                  </div>
                )}
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}

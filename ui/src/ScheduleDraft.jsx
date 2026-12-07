/**
 * Make, replan, approve, and export workspace schedule versions.
 *
 * Renders the planning actions, a persistent status line, the server's
 * explanation of what moved (or why the work cannot fit, with one-click ways
 * to make it fit), and the week calendar. The parent remounts this component
 * (via its key) whenever the window or the saved inputs change, and learns
 * what is on screen through `onState` so the page summary can describe it.
 *
 * When the work cannot all fit, the student can ask for a "triage" plan: the
 * most important work first, with every shortfall named. That draft is
 * approved and exported like any other, but it is never described as
 * covering everything, and later plans keep asking for triage until the
 * student makes an ordinary one.
 *
 * When the student's rest rules are why it doesn't fit (`rest_conflict`),
 * one tap makes this plan with "allow this once" (`allow_rest_once`): rest
 * time only where nothing else is left, for this plan alone. A pointer opens
 * the Rest settings instead. The rules never bend silently.
 *
 * An approved plan also lists today's sessions with "Start session", which
 * opens the focus view (FocusSession). The timer lives in localStorage, so
 * the view reopens after a reload, and its check-in is reported through
 * `onCheckedIn` like any other.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import CheckIns from "./CheckIns.jsx";
import {
  api,
  json,
  requestCalendar,
  requestJson,
  saveCalendar,
} from "./api.js";
import DeadlineMap from "./DeadlineMap.jsx";
import FocusSession from "./FocusSession.jsx";
import {
  finishTimer,
  loadChime,
  loadTimer,
  matchesSession,
  retarget,
  saveChime,
  startTimer,
} from "./focusTimer.js";
import InfeasibleHelp from "./InfeasibleHelp.jsx";
import PlanPins from "./PlanPins.jsx";
import { PINS } from "./planPins.js";
import { t, useI18n } from "./i18n/index.js";
import {
  awaitingCheckIn,
  checkInKey,
  cleanTitle,
  durationWords,
  localDay,
  mergeSessions,
  plannedMinutes,
  studyDays,
} from "./plan.js";
import TodaySessions from "./TodaySessions.jsx";
import { primeChime, useChime, useStoredTimer } from "./useFocusTimer.js";
import useNow from "./useNow.js";
import WeeklyRecap from "./WeeklyRecap.jsx";
import WeeklySchedule from "./WeeklySchedule.jsx";

const NO_CHECKINS = Object.freeze({});
const NO_LIST = Object.freeze([]);
/** Outcomes of a planning request that have their own message. */
const KNOWN_OUTCOMES = new Set(["infeasible", "unresolved", "invalid_plan"]);

/** The calm sentence for a planning outcome (a generic one when unknown). */
function outcomeText(status) {
  return KNOWN_OUTCOMES.has(status)
    ? t(`scheduleDraft.outcome.${status}`)
    : t("scheduleDraft.failedDraft");
}

/** A failed draft carries the server's explanation of why it cannot fit. */
class DraftFailure extends Error {
  constructor(message, explanation, status, atRisk = [], restConflict = false) {
    super(message);
    this.explanation = explanation;
    this.status = status;
    this.atRisk = atRisk;
    this.restConflict = restConflict;
  }
}

/**
 * "Plan approved: 20 hours over 5 days." for the confirmation line.
 *
 * @param {object[]} sessions
 * @param {string} timeZone
 * @param {number} excluded Assignments outside the window.
 * @param {boolean} [triage] Some work gets less time than it needs, so the
 *   plan must not claim to cover every deadline.
 */
function approvalSummary(sessions, timeZone, excluded, triage = false) {
  const minutes = plannedMinutes(sessions);
  if (!minutes) return t("scheduleDraft.approved.plain");
  let variant = "covered";
  if (triage) variant = "triage";
  else if (excluded > 0) variant = "partial";
  return t(`scheduleDraft.approved.${variant}`, {
    duration: durationWords(minutes),
    count: studyDays(sessions, timeZone),
  });
}

/**
 * The calm line after a timed check-in: what was logged and, for work done,
 * how long it really took. Running over is framed as information, never as
 * a shortfall.
 *
 * @param {object} receipt The stored check-in.
 * @param {number} length The session's planned minutes.
 */
function focusResultText(receipt, length) {
  const logged = receipt.logged_minutes;
  const actual = receipt.actual_minutes;
  if (receipt.outcome === "missed") return t("scheduleDraft.focus.missed");
  const opener =
    receipt.outcome === "done"
      ? t("scheduleDraft.focus.nice")
      : t("scheduleDraft.focus.thanks");
  const parts = [opener];
  if (logged) {
    parts.push(
      t("scheduleDraft.focus.logged", { duration: durationWords(logged) }),
    );
  }
  if (actual) {
    parts.push(
      t("scheduleDraft.focus.focused", { duration: durationWords(actual) }),
    );
  }
  if (receipt.outcome === "done" && actual > length) {
    parts.push(t("scheduleDraft.focus.longer"));
  }
  return parts.join(" ");
}

/**
 * @param {object} props
 * @param {string} props.startDate First day of the planning window.
 * @param {string} props.timeZone IANA zone of the planning window.
 * @param {object[]} props.tasks Saved tasks, for calendar titles.
 * @param {object[]} [props.busy] Saved busy intervals, shown on the calendar.
 * @param {boolean} props.disabled Lock actions while another request runs.
 * @param {string|null} props.previousVersion Baseline for "Replan".
 * @param {object|null} props.restoredPlan Approved plan restored on load.
 * @param {object|null} [props.initialDraft] Draft from the assistant or a
 *   reload (`restored: true`).
 * @param {(version: string, entry?: object) => void} props.onDraftVersion
 *   Report a new validated draft version.
 * @param {(busy: boolean) => void} [props.onBusy] Report a request in flight.
 * @param {(state: object) => void} [props.onState] Report what is on screen:
 *   `{phase, approved, sessions, excluded, explanation, shortfalls, version}` where
 *   phase is one of none, working, draft, approved, triage (a plan that
 *   leaves some work short, approved or not), stale, infeasible, failed.
 * @param {boolean} [props.triageWanted] The last plan was a triage plan, so
 *   the next one asks for triage too.
 * @param {(triage: boolean) => void} [props.onTriage] Report whether the
 *   plan just made was a triage plan.
 * @param {() => void} [props.onOpenRest] Open Settings at Rest, offered when
 *   rest rules are why the work doesn't fit (`rest_conflict`).
 * @param {import("react").MutableRefObject} [props.controlsRef] Receives
 *   `{generate}` so the page summary can start a plan.
 * @param {(text: string) => void} [props.onAsk] Put a question in the
 *   assistant's message box.
 * @param {Record<string, object[]>} [props.checkIns] Recorded check-ins by
 *   plan version id.
 * @param {(version: string, receipt: object) => Promise<void>|void}
 *   [props.onCheckedIn] Report a stored check-in so the page can keep it and
 *   refresh progress.
 */
export default function ScheduleDraft({
  startDate,
  timeZone,
  tasks,
  busy = [],
  disabled,
  previousVersion,
  restoredPlan,
  initialDraft = null,
  onDraftVersion,
  onBusy = () => {},
  onState = () => {},
  controlsRef,
  onAsk,
  checkIns: allCheckIns = NO_CHECKINS,
  onCheckedIn = () => {},
  triageWanted = false,
  onTriage = () => {},
  onOpenRest,
  onApplyLink,
  pins = NO_LIST,
  onPins,
}) {
  const { t, lang } = useI18n();
  // The parent remounts this component (via its key) when the assistant
  // produces a new draft, so the initial value is the only one needed.
  const [draft, setDraft] = useState(initialDraft);
  // The draft on screen was made with "allow this once" for rest time.
  const [mapTask, setMapTask] = useState(null);
  const [calendarFocus, setCalendarFocus] = useState(null);
  const [slotSource, setSlotSource] = useState(null);
  const [savedSlotVersion, setSavedSlotVersion] = useState(null);
  const [slotSaving, setSlotSaving] = useState(false);
  const mapHeading = useRef(null);
  const calendar = useRef(null);
  const [restOnce, setRestOnce] = useState(false);
  const [approvedVersion, setApprovedVersion] = useState(null);
  const [pending, setPending] = useState(null);
  const [error, setError] = useState(null);
  const [pinConflicts, setPinConflicts] = useState(null);
  const activeRequest = useRef(null);
  const downloadButton = useRef(null);
  const statusLine = useRef(null);
  // Set after approval so focus can move once the new buttons render.
  const focusAfterApproval = useRef(false);
  // A draft's explanation is written by the server in the language of the
  // request that made it, and the draft is held in state, so after a language
  // switch read the stored version's explanation again. Only some drafts have
  // one to re-read (a triage draft's); the others keep what they have.
  const shownLang = useRef(lang);
  const draftVersion = draft?.version_id;
  useEffect(() => {
    // Only note the language once a draft is on screen, so a draft that
    // arrives after a switch (from a request made before it) is still read.
    if (!draftVersion || shownLang.current === lang) return;
    shownLang.current = lang;
    let active = true;
    api("/workspace").then(
      (data) => {
        const entry = data?.plans?.find(
          (item) => item.version === draftVersion,
        );
        if (!active || typeof entry?.explanation !== "string") return;
        setDraft((current) =>
          current?.version_id === draftVersion
            ? { ...current, explanation: entry.explanation }
            : current,
        );
      },
      () => {},
    );
    return () => {
      active = false;
    };
  }, [lang, draftVersion]);
  const plan = draft ?? restoredPlan;
  const version = plan?.version_id;
  const currentSlot = slotSource?.version === version ? slotSource : null;
  const versionPath = version
    ? `/api/scheduling/versions/${encodeURIComponent(version)}`
    : null;
  const approved = Boolean(
    version &&
    (version === approvedVersion || version === restoredPlan?.version_id),
  );
  const sessions = draft ? draft.result?.sessions : restoredPlan?.sessions;
  const hasSessions = Boolean(sessions?.length);
  const stale = !draft && Boolean(restoredPlan?.inputs_changed);
  // The server found the approval no longer valid; it can only be replanned.
  const unfit = stale && restoredPlan?.valid === false;
  const calendarTasks = stale
    ? Object.entries(restoredPlan.titles ?? {}).map(([id, title]) => ({
        id,
        title,
      }))
    : tasks;
  const excluded = draft?.excluded_task_ids?.length ?? 0;
  const shortfalls = useMemo(() => {
    const list = draft ? draft.result?.shortfalls : restoredPlan?.shortfalls;
    return Array.isArray(list) && !stale ? list : [];
  }, [draft, restoredPlan, stale]);
  const isTriage = shortfalls.length > 0;
  // A plan on screen decides; otherwise remember what the last one was.
  const wantsTriage = plan && !stale ? isTriage : triageWanted;
  // Report it for adopted (assistant or restored) plans too, so a remount
  // after a priority edit keeps asking for triage.
  useEffect(() => {
    if (plan && !stale) onTriage(isTriage);
  }, [plan, stale, isTriage, onTriage]);

  useEffect(() => () => activeRequest.current?.abort(), []);

  // Finished sessions of the approved plan wait here for "How did it go?".
  const now = useNow();
  const checkIns = allCheckIns[version] ?? NO_LIST;
  const checkInOpen = Boolean(version && (approved || stale) && hasSessions);
  const awaiting = useMemo(
    () =>
      new Set(
        checkInOpen
          ? awaitingCheckIn(sessions, checkIns, now).map((b) =>
              checkInKey(b.task_id, b.start),
            )
          : [],
      ),
    [checkInOpen, sessions, checkIns, now],
  );

  // The focus timer: one at a time, stored so a reload reopens it (unless
  // the student had stepped back to the plan, which is stored too).
  const [storedTimer, setTimer] = useStoredTimer();
  // Started on an earlier approval that this one keeps? Check in here.
  const timer = checkInOpen
    ? retarget(storedTimer, version, sessions)
    : storedTimer;
  const focusOpen = Boolean(timer && !timer.hidden);
  const [chime, setChime] = useState(loadChime);
  const [focusResult, setFocusResult] = useState({ text: "", offer: false });
  const focusStatus = useRef(null);
  const returnFocus = useRef(false);
  useChime(timer, chime, setTimer);
  const titles = new Map((calendarTasks ?? []).map((c) => [c.id, c.title]));

  // Leaving the focus view: keep keyboard users on the plan.
  useEffect(() => {
    if (focusOpen || !returnFocus.current) return;
    returnFocus.current = false;
    focusStatus.current?.focus();
  }, [focusOpen]);

  function startFocus(block) {
    // One timer at a time, even if another tab started one a moment ago.
    if (timer || loadTimer()) return;
    if (chime) primeChime();
    setFocusResult({ text: "", offer: false });
    setTimer(
      startTimer(
        {
          version,
          block,
          title:
            cleanTitle(titles.get(block.task_id)) ||
            t("scheduleDraft.studySession"),
        },
        Date.now(),
      ),
    );
  }

  /** Step back to the plan; the timer keeps running. */
  function hideFocus() {
    returnFocus.current = true;
    if (timer) setTimer({ ...timer, hidden: true });
  }

  function showFocus() {
    if (timer) setTimer({ ...timer, hidden: false });
  }

  /** Stop a timer that ran far past the plan and ask about it in the view. */
  function reviewFocus() {
    if (timer) setTimer({ ...finishTimer(timer, Date.now()), hidden: false });
  }

  /** Forget the timer (recorded or discarded) and leave the focus view. */
  function endFocus() {
    returnFocus.current = true;
    setTimer(null);
  }

  function chooseChime(on) {
    if (on) primeChime();
    saveChime(on);
    setChime(on);
  }

  /** A check-in from the focus view was stored: close it and report it. */
  async function focusSaved(receipt) {
    const timed = timer;
    // Clear only the timer this check-in belongs to: while the answer was
    // in flight, another tab may have started a newer one.
    const stored = loadTimer();
    if (!stored || stored.startedAt === timed.startedAt) endFocus();
    const length = Math.round(
      (Date.parse(timed.end) - Date.parse(timed.start)) / 60_000,
    );
    const last = !(sessions ?? []).some(
      (s) => Date.parse(s.start) >= Date.parse(timed.end),
    );
    setFocusResult({
      text: focusResultText(receipt, length),
      offer:
        timed.version === version &&
        !receipt.superseded &&
        (receipt.outcome !== "done" || last),
    });
    try {
      await onCheckedIn(timed.version, receipt);
    } catch {
      setFocusResult((current) => ({
        ...current,
        text: `${current.text} ${t("scheduleDraft.staleProgress")}`,
      }));
    }
  }

  /** The "How did it go?" list answered for the timed session: clear it. */
  function listChecked(receipt) {
    if (matchesSession(timer, version, receipt)) setTimer(null);
    return onCheckedIn(version, receipt);
  }

  // Let the page lock other edits while a request here is in flight.
  useEffect(() => {
    onBusy(pending !== null || slotSaving);
  }, [pending, slotSaving, onBusy]);
  useEffect(() => () => onBusy(false), [onBusy]);

  // The Approve button disappears on approval; keep focus nearby.
  useEffect(() => {
    if (!focusAfterApproval.current || pending) return;
    focusAfterApproval.current = false;
    (downloadButton.current ?? statusLine.current)?.focus();
  }, [approvedVersion, pending]);

  // Tell the page what is showing, for the summary at the top.
  let phase = "none";
  if (pending === "generate" || pending === "replan") phase = "working";
  else if (error?.status === "infeasible") phase = "infeasible";
  else if (error && !plan) phase = "failed";
  else if (stale) phase = "stale";
  else if (isTriage) phase = "triage";
  else if (approved) phase = "approved";
  else if (plan) phase = "draft";
  const planExplanation = (draft ?? restoredPlan)?.explanation;
  const explanationText =
    error?.explanation ??
    (typeof planExplanation === "string" ? planExplanation : null);
  useEffect(() => {
    onState({
      phase,
      approved,
      sessions: sessions ?? [],
      excluded,
      explanation: explanationText,
      shortfalls,
      version: version ?? null,
    });
  }, [
    phase,
    approved,
    sessions,
    excluded,
    explanationText,
    shortfalls,
    version,
    onState,
  ]);

  async function run(action, request, onSuccess) {
    if (activeRequest.current) return;
    const controller = new AbortController();
    activeRequest.current = controller;
    setPending(action);
    setError(null);
    try {
      const result = await request(controller.signal);
      if (!controller.signal.aborted) onSuccess(result);
    } catch (error) {
      if (!controller.signal.aborted) {
        setError({
          action,
          message: error.message || t("scheduleDraft.requestFailed"),
          explanation: error.explanation ?? null,
          status: error.status ?? null,
          atRisk: error.atRisk ?? [],
          restConflict: Boolean(error.restConflict),
        });
      }
    } finally {
      if (activeRequest.current === controller) {
        activeRequest.current = null;
        if (!controller.signal.aborted) setPending(null);
      }
    }
  }

  /**
   * Make a draft or replan. `allowRest` is the one-tap "allow this once":
   * this plan alone may use rest time where nothing else is left.
   */
  function schedule(action, triage = wantsTriage, allowRest = false) {
    const endpoint =
      action === "replan"
        ? `/api/scheduling/versions/${encodeURIComponent(previousVersion)}/replan`
        : "/api/scheduling/preview";
    return run(
      action,
      (signal) =>
        requestJson(endpoint, {
          ...json({
            start_date: startDate,
            timezone: timeZone,
            ...(triage ? { triage: true } : {}),
            ...(allowRest ? { allow_rest_once: true } : {}),
          }),
          signal,
        }),
      (preview) => {
        const status = preview?.result?.status;
        if (preview?.result?.solver_status === "PIN_CONFLICT") {
          setPinConflicts({
            pinConflict: true,
            violations: preview.result.violations,
          });
        } else setPinConflicts(null);
        if (
          status !== "feasible" &&
          status !== "optimal" &&
          status !== "triage"
        ) {
          throw new DraftFailure(
            outcomeText(status),
            typeof preview?.explanation === "string"
              ? preview.explanation
              : null,
            status ?? null,
            Array.isArray(preview?.at_risk) ? preview.at_risk : [],
            preview?.rest_conflict === true,
          );
        }
        setDraft(preview);
        setRestOnce(allowRest);
        setApprovedVersion(null);
        onTriage(status === "triage");
        if (preview.version_id)
          onDraftVersion(preview.version_id, preview.history_entry);
      },
    );
  }

  // Let the summary at the top start a plan with the same request.
  const planningDisabled =
    disabled ||
    pending !== null ||
    slotSaving ||
    !startDate ||
    !timeZone.trim();
  const generate = () => schedule(previousVersion ? "replan" : "generate");
  useEffect(() => {
    if (!controlsRef) return;
    controlsRef.current = planningDisabled ? null : { generate };
    return () => {
      controlsRef.current = null;
    };
  });

  const requestMove = useCallback(
    (body, signal) =>
      requestJson(`${versionPath}/move`, { ...json(body), signal }),
    [versionPath],
  );

  function saveMove(preview) {
    setPinConflicts(null);
    setDraft(preview);
    setError(null);
    setApprovedVersion(null);
    onTriage(preview.result.status === "triage");
    onDraftVersion(preview.version_id, preview.history_entry);
  }

  function showDay(instant, scroll = false) {
    if (!instant) return;
    setCalendarFocus((current) => ({
      day: localDay(instant, plan.timezone),
      revision: (current?.revision ?? 0) + 1,
    }));
    if (scroll) calendar.current?.scrollIntoView?.({ block: "start" });
  }

  function selectMapTask(task) {
    if (slotSaving) return;
    setMapTask(task.id);
    setSlotSource(null);
    const study = mergeSessions(sessions).filter(
      (block) => block.task_id === task.id,
    );
    showDay(
      study.find((block) => Date.parse(block.start) >= now.getTime())?.start ??
        study[0]?.start,
    );
  }

  function selectSlotSource(source) {
    setSlotSource(source && { ...source, version });
  }

  function startRecovery(block) {
    setMapTask(block.task_id);
    selectSlotSource({ block, recover: true });
    mapHeading.current?.focus();
  }

  function saveSlot(preview, target, taskId) {
    setMapTask(taskId);
    setSlotSource(null);
    setSavedSlotVersion(preview.version_id);
    showDay(target);
    saveMove(preview);
    mapHeading.current?.focus();
  }

  function updatePin(block, enabled) {
    return run(
      "pin",
      (signal) =>
        requestJson(PINS, {
          ...json(
            {
              task_id: block.task_id,
              start: block.start,
              enabled,
              version_id: version,
            },
            "PUT",
          ),
          signal,
        }),
      (result) => {
        onPins?.(result.pins);
        setPinConflicts(null);
      },
    );
  }

  function approve() {
    return run(
      "approve",
      (signal) =>
        requestJson(`${versionPath}/approve`, { method: "POST", signal }),
      (receipt) => {
        if (receipt?.version_id !== version || !receipt.approved_at) {
          throw Error(t("scheduleDraft.approvalUnconfirmed"));
        }
        focusAfterApproval.current = true;
        setApprovedVersion(version);
      },
    );
  }

  function download() {
    return run(
      "download",
      (signal) => requestCalendar(`${versionPath}/calendar.ics`, { signal }),
      saveCalendar,
    );
  }

  const locked = disabled || pending !== null || slotSaving;
  let draftStatus = approved
    ? approvalSummary(
        sessions ?? [],
        plan?.timezone ?? timeZone,
        excluded,
        isTriage,
      )
    : draft?.restored
      ? t("scheduleDraft.status.restored")
      : isTriage
        ? t("scheduleDraft.status.triage")
        : t("scheduleDraft.status.draft");
  if (stale) draftStatus = t("scheduleDraft.status.stale");
  if (unfit) draftStatus = t("scheduleDraft.status.unfit");
  if (
    [pending, error?.action].some(
      (action) => action === "generate" || action === "replan",
    )
  ) {
    draftStatus = approved
      ? t("scheduleDraft.status.previousApproved")
      : t("scheduleDraft.status.previousDraft");
  }
  // A triage plan states its trade-off up front; later lines (what moved)
  // stay folded away like any other explanation.
  const [triageLine, ...otherLines] = (
    typeof planExplanation === "string" && (draft || isTriage)
      ? planExplanation
      : ""
  ).split("\n");
  const explanation = isTriage
    ? otherLines.join("\n").trim() || null
    : draft && typeof draft.explanation === "string"
      ? draft.explanation
      : null;
  const makeAgain = () => schedule(previousVersion ? "replan" : "generate");
  // Keep asking for triage if that is what's showing; rest time may then
  // make everything fit, which gives an ordinary plan.
  const allowRestOnce = () =>
    schedule(previousVersion ? "replan" : "generate", wantsTriage, true);
  const canDownload = versionPath && approved && hasSessions && !stale;
  return (
    <div className="schedule-draft">
      {/* One clear next action first; alternatives stay quieter. */}
      <div className="actions">
        {versionPath && !approved && !stale && (
          <button type="button" disabled={locked} onClick={approve}>
            {t("scheduleDraft.approve")}
          </button>
        )}
        {canDownload && (
          <button
            type="button"
            ref={downloadButton}
            disabled={locked}
            onClick={download}
          >
            {t("scheduleDraft.download")}
          </button>
        )}
        {previousVersion && (!plan || stale || approved) && (
          <button
            type="button"
            className={!plan || stale ? undefined : "secondary"}
            disabled={planningDisabled}
            onClick={() => schedule("replan")}
          >
            {t("scheduleDraft.replan")}
          </button>
        )}
        <button
          type="button"
          className={plan || previousVersion ? "secondary" : undefined}
          disabled={planningDisabled}
          onClick={() => schedule("generate")}
        >
          {plan
            ? t("scheduleDraft.makeNew")
            : previousVersion
              ? t("scheduleDraft.startFresh")
              : t("scheduleDraft.makePlan")}
        </button>
      </div>
      {/* Always mounted so screen readers announce every change. */}
      <p role="status" ref={statusLine} tabIndex={-1} className="status-line">
        {pending
          ? t(`scheduleDraft.progress.${pending}`)
          : plan
            ? draftStatus
            : ""}
      </p>
      {error && (
        <div
          className={error.status === "infeasible" ? "attention" : "error"}
          role="alert"
        >
          {error.message}
          {error.explanation && (
            <p className="explanation">{error.explanation}</p>
          )}
        </div>
      )}
      {error?.status === "infeasible" && (
        <InfeasibleHelp
          disabled={locked}
          onFixed={() => schedule(previousVersion ? "replan" : "generate")}
          onTriage={() =>
            schedule(previousVersion ? "replan" : "generate", true)
          }
          onAsk={onAsk}
          tasks={tasks}
          atRisk={error.atRisk}
          startDate={startDate}
          timeZone={timeZone}
          restConflict={error.restConflict}
          onAllowRest={allowRestOnce}
          onOpenRest={onOpenRest}
        />
      )}
      {isTriage && (
        <div className="triage-summary">
          <p className="explanation">
            {triageLine.trim() || t("scheduleDraft.triage.fallback")}
          </p>
          <div className="actions">
            {draft?.rest_conflict === true && (
              <button
                type="button"
                disabled={planningDisabled}
                onClick={allowRestOnce}
              >
                {t("rest.allowOnce")}
              </button>
            )}
            <button
              type="button"
              className="secondary"
              disabled={planningDisabled}
              onClick={makeAgain}
            >
              {t("scheduleDraft.triage.again")}
            </button>
            {draft?.rest_conflict === true && onOpenRest && (
              <button type="button" className="link" onClick={onOpenRest}>
                {t("scheduleDraft.triage.changeRest")}
              </button>
            )}
          </div>
        </div>
      )}
      {restOnce && draft && !approved && (
        <p className="hint rest-once">{t("scheduleDraft.restOnceHint")}</p>
      )}
      {explanation && (
        <details className="what-moved">
          <summary>{t("scheduleDraft.aboutPlan")}</summary>
          <p className="explanation">{explanation}</p>
        </details>
      )}
      {stale && (
        <p className="attention">
          {unfit
            ? t("scheduleDraft.staleUnfit")
            : t("scheduleDraft.staleChanged")}
        </p>
      )}
      {plan && !hasSessions && <p>{t("scheduleDraft.noSessions")}</p>}
      {excluded > 0 && (
        <p className="hint">
          {t("scheduleDraft.excluded", { count: excluded })}
        </p>
      )}
      {/* Always mounted while a plan shows, so results are announced. */}
      {(plan || timer) && (
        <div className="focus-status">
          <p
            role="status"
            ref={focusStatus}
            tabIndex={-1}
            className="status-line"
          >
            {timer && !focusOpen
              ? timer.finishedAt === null
                ? t("scheduleDraft.focus.running", { title: timer.title })
                : t("scheduleDraft.focus.waiting", { title: timer.title })
              : focusResult.text}
          </p>
          {timer && !focusOpen && (
            <button type="button" onClick={showFocus}>
              {t("scheduleDraft.focus.return")}
            </button>
          )}
          {!timer && focusResult.offer && (
            <button
              type="button"
              disabled={locked}
              onClick={() => {
                setFocusResult({ text: "", offer: false });
                schedule("replan");
              }}
            >
              {t("scheduleDraft.focus.fitRest")}
            </button>
          )}
        </div>
      )}
      {checkInOpen && approved && !stale && (
        <TodaySessions
          version={version}
          sessions={sessions}
          checkIns={checkIns}
          titles={titles}
          timeZone={plan.timezone}
          now={now}
          timer={timer}
          onStart={startFocus}
          onReturn={showFocus}
        />
      )}
      {checkInOpen && (
        <CheckIns
          version={version}
          tasks={calendarTasks}
          sessions={sessions}
          checkIns={checkIns}
          timeZone={plan.timezone}
          now={now}
          disabled={locked}
          onChecked={listChecked}
          onReplan={() => schedule("replan")}
          onRecover={!unfit ? startRecovery : undefined}
          timer={timer}
          onStart={startFocus}
          onReturn={showFocus}
          onReview={reviewFocus}
        />
      )}
      {focusOpen && (
        <FocusSession
          timer={timer}
          timeZone={plan?.timezone ?? timeZone}
          chime={chime}
          onChime={chooseChime}
          onChange={setTimer}
          onHide={hideFocus}
          onDiscard={endFocus}
          onSaved={focusSaved}
        />
      )}
      {/* The recap's sentence is written by the server in the chosen language,
          so a language switch loads it afresh. */}
      {plan && <WeeklyRecap key={lang} />}
      <PlanPins
        pins={pins ?? NO_LIST}
        tasks={tasks}
        timeZone={plan?.timezone ?? timeZone}
        error={pinConflicts}
        disabled={locked}
        onUnpin={(pin) => updatePin(pin, false)}
        onShow={plan ? (instant) => showDay(instant, true) : undefined}
      />
      {plan && (
        <>
          <DeadlineMap
            tasks={tasks}
            sessions={sessions ?? NO_LIST}
            startDate={plan.start_date}
            timeZone={plan.timezone}
            now={now}
            versionPath={versionPath}
            disabled={locked}
            canFind={Boolean(versionPath && !stale)}
            missed={
              approved && !unfit
                ? checkIns.filter((entry) => entry.outcome === "missed")
                : NO_LIST
            }
            selected={mapTask}
            onSelect={selectMapTask}
            onShow={(instant) => showDay(instant, true)}
            source={currentSlot}
            onSource={selectSlotSource}
            onSaved={saveSlot}
            onSaving={setSlotSaving}
            headingRef={mapHeading}
            onApplyLink={onApplyLink}
            pins={pins}
          />
          {version && savedSlotVersion === version && (
            <p role="status">{t("deadlineMap.status")}</p>
          )}
          <div ref={calendar}>
            <WeeklySchedule
              key={calendarFocus?.revision ?? 0}
              initialDay={calendarFocus?.day}
              highlightedTask={mapTask}
              startDate={plan.start_date}
              timeZone={plan.timezone}
              tasks={calendarTasks}
              busy={busy}
              sessions={sessions ?? []}
              changes={draft?.changes}
              replayMoves={draft?.replay_moves}
              replayVersion={version}
              awaiting={awaiting}
              now={now}
              requestMove={versionPath && !stale ? requestMove : undefined}
              moveDisabled={locked}
              onMoveSaved={saveMove}
              pins={pins ?? NO_LIST}
              pinConflicts={pinConflicts}
              onPin={onPins && !stale ? updatePin : undefined}
              playheadTasks={!stale ? tasks : undefined}
              checkIns={checkIns}
            />
          </div>
        </>
      )}
    </div>
  );
}

/**
 * Deadline Rescue: one calm page from "what's due" to an approved plan.
 *
 * Layout, top to bottom:
 * 1. A one-sentence summary of where the student stands, with the single
 *    most useful next step ("Let's get you a plan.", "You're on track.").
 * 2. The three steps (Add work, Check details, Your plan) as a short track.
 * 3. The flow: only the steps that matter right now are open. Finished
 *    steps shrink to one line. Beside it on wide screens (behind a tab on
 *    phones) sits the planning assistant.
 * 4. Settings, in a drawer: time zone and first day, study limits, rest
 *    (days off, meal times, earliest and latest study times), imported
 *    calendars, plan history, and deleting everything.
 *
 * One `busy` flag (an intake action, an assistant turn or a schedule request
 * in flight) locks every control that would make the in-flight request stale.
 * Each action reports its result next to the form that caused it and then
 * moves focus to a sensible place (a heading, or the first field the server
 * rejected), because the form's own controls were disabled while it ran.
 * Every major panel sits in its own error boundary.
 *
 * Found assignments that are not saved yet survive a reload (localStorage),
 * and so does the latest unapproved draft (it is restored from plan history).
 */
import { useCallback, useEffect, useRef, useState } from "react";
import {
  api,
  apiWithHeaders,
  isMissingRoute,
  json,
  modelHeaders,
  requestJson,
  requestNoContent,
} from "./api.js";
import AddAssignments from "./AddAssignments.jsx";
import AgentChat from "./AgentChat.jsx";
import AppearanceSettings from "./AppearanceSettings.jsx";
import LanguageSettings from "./LanguageSettings.jsx";
import AssistantSettings from "./AssistantSettings.jsx";
import BusyTimes from "./BusyTimes.jsx";
import CalendarFeed from "./CalendarFeed.jsx";
import CalendarReminders from "./CalendarReminders.jsx";
import CalendarImport from "./CalendarImport.jsx";
import Checklist from "./Checklist.jsx";
import DeleteAllData from "./DeleteAllData.jsx";
import {
  blankDraft,
  draftFieldId,
  MAX_REVIEW,
  mergeDrafts,
  mergeSummary,
  parseNotices,
  taskHeadingId,
  withoutReader,
} from "./drafts.js";
import ErrorBoundary from "./ErrorBoundary.jsx";
import Hero from "./Hero.jsx";
import { t, useI18n } from "./i18n/index.js";
import { resolveLanguage } from "./i18n/language.js";
import LiveWhatIf from "./LiveWhatIf.jsx";
import { loadModelKey } from "./modelKey.js";
import { useOffline, writesBlocked } from "./offline.js";
import { clearOfflineData } from "./serviceWorker.js";
import { cleanTitle, durationShort } from "./plan.js";
import { clearTimer } from "./focusTimer.js";
import { loadReview, saveReview } from "./persist.js";
import PaceSuggestions from "./PaceSuggestions.jsx";
import PlanningWindow from "./PlanningWindow.jsx";
import ReviewDrafts from "./ReviewDrafts.jsx";
import SavedDocuments from "./SavedDocuments.jsx";
import ScheduleDraft from "./ScheduleDraft.jsx";
import SectionStatus from "./SectionStatus.jsx";
import SettingsDrawer from "./SettingsDrawer.jsx";
import StudyLimits from "./StudyLimits.jsx";
import { deviceTimeZone, formatInstant, localToday } from "./time.js";

const EMPTY_WORKSPACE = { tasks: [], busy: [], plans: [], pins: [] };
const NO_FEEDBACK = { section: "", status: "", error: "" };
const NO_PLAN = { phase: "none", sessions: [], excluded: 0 };
/** Catalog keys of the three steps, in order. */
const STEPS = ["app.steps.add", "app.steps.check", "app.steps.plan"];

/** Keep list fields usable even if the server omits them. */
function workspaceShape(data) {
  return {
    ...data,
    tasks: Array.isArray(data?.tasks) ? data.tasks : [],
    busy: Array.isArray(data?.busy) ? data.busy : [],
    plans: Array.isArray(data?.plans) ? data.plans : [],
    pins: Array.isArray(data?.pins) ? data.pins : [],
  };
}

/**
 * The newest plan in history when it is a draft worth showing again: newer
 * than the approved plan and not started yet (an approval would be refused).
 */
function restorableDraft(plans, approved, start, tz, now = Date.now()) {
  const latest = plans[0];
  if (!latest?.version || latest.version === approved?.version_id) return null;
  if (
    approved?.approved_at &&
    Date.parse(latest.recorded) <= Date.parse(approved.approved_at)
  )
    return null;
  const sessions = Array.isArray(latest.sessions) ? latest.sessions : [];
  if (!sessions.length || sessions.some((s) => Date.parse(s.start) < now))
    return null;
  return {
    version_id: latest.version,
    start_date: latest.start_date ?? start,
    timezone: latest.timezone ?? tz,
    result: {
      status: latest.shortfalls?.length ? "triage" : "feasible",
      sessions,
      shortfalls: latest.shortfalls ?? [],
    },
    explanation: latest.explanation,
    restored: true,
  };
}

export default function App() {
  // Re-render on a language change; `t` is read at call time.
  const { tRich, lang } = useI18n();
  const [saved, setSaved] = useState(EMPTY_WORKSPACE);
  // Optional estimate suggestions learned from finished work (may be empty).
  const [paceSuggestions, setPaceSuggestions] = useState([]);
  // Set after accepting suggestions: replan once the page is idle again.
  const [replanWanted, setReplanWanted] = useState(false);
  const [drafts, setDrafts] = useState(loadReview);
  const draftsRef = useRef(drafts);
  draftsRef.current = drafts;
  const [tz, setTz] = useState(deviceTimeZone);
  const [start, setStart] = useState(localToday);
  const [feedback, setFeedback] = useState(NO_FEEDBACK);
  const [loadError, setLoadError] = useState("");
  const [working, setWorking] = useState(false);
  const [ready, setReady] = useState(false);
  const [workspaceRevision, setWorkspaceRevision] = useState(0);
  const [previousVersion, setPreviousVersion] = useState(null);
  const [restoredPlan, setRestoredPlan] = useState(null);
  // Check-ins by approved version id; kept here so a remount of the plan panel
  // cannot bring back a prompt the student already answered.
  const [checkIns, setCheckIns] = useState({});
  // Why the calendar disappeared, shown until the next draft.
  const [planNotice, setPlanNotice] = useState("");
  // The latest validated draft from the assistant (or restored on load).
  const [agentDraft, setAgentDraft] = useState(null);
  // Incoming drafts remount the panel. Saving an edit inside it keeps its state.
  const [incomingDraftVersion, setIncomingDraftVersion] = useState("");
  // What the schedule panel shows, for the summary at the top.
  const [planState, setPlanState] = useState(NO_PLAN);
  // The last plan left some work short, so the next one asks for triage too.
  const [triageWanted, setTriageWanted] = useState(false);
  // Requests in flight elsewhere; any of them pauses conflicting edits.
  const [assistantBusy, setAssistantBusy] = useState(false);
  const [scheduleBusy, setScheduleBusy] = useState(false);
  const [settingsOpen, setSettingsOpen] = useState(false);
  // Bumped to open Settings straight at the Assistant section.
  const [assistantFocus, setAssistantFocus] = useState(0);
  // Bumped to open Settings straight at the Rest section.
  const [restFocus, setRestFocus] = useState(0);
  const [addOpen, setAddOpen] = useState(false);
  const [tab, setTab] = useState("plan");
  const [prefill, setPrefill] = useState(null);
  // Delete routes are optional; hide each after the server says it has none.
  const [removable, setRemovable] = useState({
    task: true,
    calendar: true,
    workspace: true,
  });
  // "Clear finished" is a separate, newer route; losing it keeps single removal.
  const [clearable, setClearable] = useState(true);
  // Incremented after deleting all data to remount stateful panels.
  const [generation, setGeneration] = useState(0);
  // Incremented by "Try again" to rerun the initial workspace load.
  const [loadAttempt, setLoadAttempt] = useState(0);
  // Called once the current action ends and its controls are enabled again.
  const pendingFocus = useRef(null);
  const headings = {
    add: useRef(null),
    review: useRef(null),
    plan: useRef(null),
    checklist: useRef(null),
    busy: useRef(null),
    data: useRef(null),
  };
  // Counts completed "Delete everything" runs, to drop reloads that began earlier.
  const deletions = useRef(0);
  const extractField = useRef(null);
  const settingsButton = useRef(null);
  const planControls = useRef(null);
  // Offline (or showing a stored copy), every write waits for a connection;
  // the banner says why (see OfflineBanner).
  const offline = writesBlocked(useOffline());
  const busy = working || assistantBusy || scheduleBusy || offline;
  const hasPlan = Boolean(previousVersion);
  const hasPlanRef = useRef(hasPlan);
  hasPlanRef.current = hasPlan;
  // The window when a load starts; later changes go through changeWindow.
  const windowRef = useRef({ start, tz });
  windowRef.current = { start, tz };

  // Unsaved review drafts survive a reload.
  useEffect(() => saveReview(drafts), [drafts]);

  /**
   * Reload saved tasks and busy times after a successful write. The schedule
   * is remounted (its draft no longer matches the inputs), so say why.
   */
  const refresh = useCallback(async () => {
    setRestoredPlan(null);
    setAgentDraft(null);
    setWorkspaceRevision((current) => current + 1);
    if (hasPlanRef.current) setPlanNotice(t("app.inputsChanged"));
    setSaved(workspaceShape(await api("/workspace")));
  }, []);

  // Load the workspace on mount (and on retry); ignore stale replies.
  useEffect(() => {
    let active = true;
    // Read the workspace, then the approval (which needs the workspace cookie
    // intake sets). The server words the plan's notes in the request's
    // language, so if the student switched while this was in flight, read
    // both again: the newest language must win over a slower, older answer.
    async function read() {
      for (;;) {
        // Each request reads the language header when it is sent, so sample
        // the language right before each one: the answer is only kept when
        // both were asked in the language now on screen.
        const workspaceLang = resolveLanguage();
        const data = await api("/workspace");
        const planLang = resolveLanguage();
        let plan;
        try {
          ({ plan } = await requestJson(
            "/api/scheduling/versions/latest-approved",
          ));
        } catch (e) {
          // The standalone intake server has no scheduling routes.
          if (active && e.status !== 404) {
            setLoadError(t("app.error.restorePlan", { message: e.message }));
          }
        }
        const now = resolveLanguage();
        if (!active || (workspaceLang === now && planLang === now)) {
          return { data, plan };
        }
      }
    }
    read().then(
      ({ data, plan }) => {
        if (!active) return;
        const workspace = workspaceShape(data);
        setSaved(workspace);
        let windowStart = windowRef.current.start;
        let windowZone = windowRef.current.tz;
        if (plan?.version_id) {
          setRestoredPlan(plan);
          setCheckIns({ [plan.version_id]: plan.checkins ?? [] });
          setPreviousVersion(plan.version_id);
          if (plan.start_date) windowStart = plan.start_date;
          if (plan.timezone) windowZone = plan.timezone;
          setStart(windowStart);
          setTz(windowZone);
        }
        const draft = restorableDraft(
          workspace.plans,
          plan,
          windowStart,
          windowZone,
        );
        if (draft) {
          setAgentDraft(draft);
          setIncomingDraftVersion(draft.version_id);
          setStart(draft.start_date);
          setTz(draft.timezone);
          setPreviousVersion(draft.version_id);
        }
        setReady(true);
      },
      (e) => active && setLoadError(e.message),
    );
    return () => {
      active = false;
    };
  }, [loadAttempt]);

  // Move focus once the finished action's controls are enabled again.
  useEffect(() => {
    if (working) return;
    const target = pendingFocus.current?.();
    pendingFocus.current = null;
    target?.focus();
  }, [working, feedback]);

  function retryLoad() {
    setLoadError("");
    setLoadAttempt((n) => n + 1);
  }

  /**
   * Run one action with the page locked and feedback in `section`.
   *
   * @param {string} section Where the status or error is shown.
   * @param {() => Promise<string|void>} task Returns the success message.
   * @param {(error: Error|null) => (HTMLElement|null|undefined)} [focus]
   *   Chooses what to focus afterwards; defaults to nothing.
   * @param {string} [waiting] Status shown while the task runs.
   */
  async function run(section, task, focus, waiting = t("app.working")) {
    setWorking(true);
    setFeedback({ section, status: waiting, error: "" });
    try {
      const status = await task();
      setFeedback({ section, status: status ?? "", error: "" });
      if (focus) pendingFocus.current = () => focus(null);
    } catch (e) {
      setFeedback({
        section,
        status: "",
        error: e?.message || t("app.error.generic"),
      });
      if (focus) pendingFocus.current = () => focus(e);
    } finally {
      setWorking(false);
    }
  }

  // Learn the pace again whenever the saved work changes, or the language
  // does (the suggestions are written by the server in the chosen language).
  // It is optional help, so a failure just hides the suggestions.
  useEffect(() => {
    let active = true;
    requestJson("/api/scheduling/pace").then(
      (report) => active && setPaceSuggestions(report.suggestions ?? []),
      () => active && setPaceSuggestions([]),
    );
    return () => {
      active = false;
    };
  }, [saved, lang]);

  // The approved plan's notes are written per request too: after a switch,
  // read them again, keeping the plan on screen if the server cannot answer.
  // (Before the first load finishes, that load itself keeps up with a switch.)
  const shownLang = useRef(lang);
  useEffect(() => {
    if (shownLang.current === lang) return;
    shownLang.current = lang;
    if (!ready) return;
    let active = true;
    requestJson("/api/scheduling/versions/latest-approved").then(
      ({ plan }) =>
        active &&
        setRestoredPlan((current) =>
          plan?.version_id && current?.version_id === plan.version_id
            ? plan
            : current,
        ),
      () => {},
    );
    return () => {
      active = false;
    };
  }, [lang, ready]);

  // Calendar apps fetch the feed with no language header, so tell the server
  // which language to write its calendar text in. It is a preference, so a
  // failure (or a server without the route) is ignored. Saves go one at a
  // time and the newest choice always goes last, so a slow older request can
  // never land after (and overwrite) a newer one.
  const languageSave = useRef({ busy: false, last: null, again: false });
  const saveLanguage = useCallback(async (force = false) => {
    const state = languageSave.current;
    if (force) state.again = true;
    if (state.busy) return;
    state.busy = true;
    try {
      while (state.again || state.last !== resolveLanguage()) {
        state.again = false;
        const next = resolveLanguage();
        try {
          await requestJson(
            "/api/scheduling/language",
            json({ language: next }, "PUT"),
          );
        } catch {
          // A preference: the feed just stays in the last saved language.
        }
        state.last = next;
      }
    } finally {
      state.busy = false;
    }
  }, []);
  useEffect(() => {
    if (ready) saveLanguage();
  }, [lang, ready, saveLanguage]);

  // After accepting, replan through the normal path once the page is idle, so
  // the validator checks the result. Without a plan area it only clears.
  useEffect(() => {
    if (!replanWanted || working) return;
    setReplanWanted(false);
    planControls.current?.generate();
  }, [replanWanted, working]);

  function applyPace(items) {
    return run(
      "pace",
      async () => {
        let applied;
        try {
          ({ applied } = await requestJson(
            "/api/scheduling/pace/apply",
            json({ tasks: items }),
          ));
        } catch (e) {
          if (e?.status !== 409) throw e;
          // The task changed after the suggestion was shown. Reload, which
          // learns the pace again, so the updated suggestion is offered.
          await refresh();
          return e.message;
        }
        await refresh();
        if (!applied.length) return t("app.pace.unchanged");
        setReplanWanted(true);
        return t("app.pace.updated", { count: applied.length });
      },
      () => null,
    );
  }

  function edit(id, field, value) {
    setDrafts((ds) =>
      ds.map((d) => (d.id === id ? { ...d, [field]: value } : d)),
    );
  }

  /** Add candidates to the review list (deduplicated, capped). */
  function stage(candidates) {
    const result = mergeDrafts(draftsRef.current, candidates);
    setDrafts(result.drafts);
    return result;
  }

  function extract({ text, file }) {
    return run(
      "extract",
      async () => {
        // The student's own key (when saved) lets the server use their model
        // to read the document; it travels only in these headers.
        const saved = loadModelKey();
        const keyHeaders = saved ? modelHeaders(saved) : {};
        let parsed;
        if (file === undefined) {
          const request = json({ text, timezone: tz });
          parsed = await apiWithHeaders("/parse/text", {
            ...request,
            headers: { ...request.headers, ...keyHeaders },
          });
        } else {
          const data = new FormData();
          if (file) data.append("file", file);
          data.append("timezone", tz);
          parsed = await apiWithHeaders("/parse/pdf", {
            method: "POST",
            headers: keyHeaders,
            body: data,
          });
        }
        const { body: rows, headers } = parsed;
        const notices = parseNotices(headers);
        const outcome = !rows?.length
          ? t("app.extract.none")
          : (() => {
              const result = stage(rows);
              setAddOpen(false);
              // The ending agrees in number with the count that leads it.
              const found = t(
                result.added === 1
                  ? "app.extract.foundOne"
                  : "app.extract.foundMany",
              );
              return mergeSummary(result, found) || t("app.extract.nothingNew");
            })();
        return [outcome, ...notices].join(" ");
      },
      (error) =>
        error
          ? extractField.current
          : draftsRef.current.length
            ? headings.review.current
            : extractField.current,
      // The student's model can take a minute or two; the built-in reader is
      // instant, so only a saved key gets the longer promise.
      loadModelKey() ? t("app.extract.reading") : undefined,
    );
  }

  /**
   * After a change the student previewed and saved, replan through the normal
   * path when there is a plan to update. Returns whether it will.
   */
  function replanAfterSave() {
    if (!hasPlanRef.current) return false;
    setReplanWanted(true);
    return true;
  }

  /** Save every draft; `replan` (after a "what if" preview) then rechecks the plan. */
  function confirm({ replan = false } = {}) {
    const count = drafts.length;
    return run(
      "review",
      async () => {
        // `reader` is display-only; the server payload stays as it was.
        const tasks = drafts.map(withoutReader);
        const result = await api("/confirm", json({ timezone: tz, tasks }));
        await refresh();
        setDrafts([]);
        const replanning = replan && replanAfterSave();
        const saved = t(
          replanning ? "app.confirm.savedReplan" : "app.confirm.savedNext",
          { count },
        );
        // The assignments are always saved; only the document's full text can
        // be left out (expired upload or a full library).
        return result?.documents_skipped > 0
          ? `${saved} ${t("app.confirm.skippedDocuments", { count: result.documents_skipped })}`
          : saved;
      },
      (error) => {
        if (!error) return headings.plan.current;
        // Focus the first field the server rejected, e.g. task 2's deadline.
        for (const { loc } of error?.fields ?? []) {
          const at = loc.indexOf("tasks");
          const draft = at >= 0 ? draftsRef.current[loc[at + 1]] : null;
          if (!draft) continue;
          const field = String(loc[at + 2] ?? "title");
          return (
            document.getElementById(draftFieldId(draft, field)) ??
            document.getElementById(draftFieldId(draft, "title"))
          );
        }
        return headings.review.current;
      },
    );
  }

  function importCalendar(file) {
    return run(
      "calendar",
      async () => {
        const data = new FormData();
        if (file) data.append("file", file);
        data.append("timezone", tz);
        data.append("start", start);
        const result = await api("/calendar", { method: "POST", body: data });
        await refresh();
        return t(
          result.replaced ? "app.calendar.replaced" : "app.calendar.added",
          {
            source: result.source,
            count: result.count,
          },
        );
      },
      () => headings.add.current,
    );
  }

  function logWork(task, entryId, minutes, input) {
    return run(
      `task:${task.id}`,
      async () => {
        await api(
          `/tasks/${encodeURIComponent(task.id)}/work`,
          json({ entry_id: entryId, minutes }),
        );
        await refresh();
        return t("app.work.saved");
      },
      (error) =>
        error && input.isConnected
          ? input
          : document.getElementById(`task-${task.id}-title`),
    );
  }

  /**
   * "Done early": finish a task at the time already logged, so pace learning
   * remembers it went quicker. A stale read (409) refreshes and says why.
   */
  function finishEarly(task) {
    return run(
      `task:${task.id}`,
      async () => {
        try {
          await api(
            `/tasks/${encodeURIComponent(task.id)}/finish`,
            json({ revision: task.revision }),
          );
        } catch (e) {
          if (e?.status !== 409) throw e;
          await refresh();
          return e.message;
        }
        await refresh();
        return t("app.finishEarly.done");
      },
      () => document.getElementById(taskHeadingId(task)),
    );
  }

  /**
   * Keep a stored check-in and reload the saved work, without the full
   * `refresh`: that would set the approved plan aside, and doing the work
   * as planned should not.
   */
  const recordCheckIn = useCallback(async (version, receipt) => {
    const deletionsBefore = deletions.current;
    setCheckIns((current) => ({
      ...current,
      [version]: [...(current[version] ?? []), receipt],
    }));
    const data = await api("/workspace");
    // "Delete everything" may have finished while this reload was in flight;
    // an older answer must not bring the deleted work back.
    if (deletions.current === deletionsBefore) setSaved(workspaceShape(data));
  }, []);

  /**
   * Mark an optional delete route (`task`, `calendar` or `workspace`) as
   * missing and explain, or rethrow.
   */
  function deleteFailure(error, route) {
    if (!isMissingRoute(error)) throw error;
    setRemovable((current) => ({ ...current, [route]: false }));
    throw Error(t(`app.remove.${route}.unavailable`));
  }

  function setPriority(task, priority) {
    return run(
      `task:${task.id}`,
      async () => {
        try {
          await api(
            `/tasks/${encodeURIComponent(task.id)}`,
            json({ priority, revision: task.revision }, "PATCH"),
          );
        } catch (e) {
          if (e?.status !== 409) throw e;
          // Edited elsewhere since this list loaded: show the latest.
          await refresh();
          return e.message;
        }
        await refresh();
        return t("app.priority.saved");
      },
      () => document.getElementById(`task-${task.id}-priority`),
    );
  }

  function applyStepLink(versionPath, proposal, retry) {
    return run("step-link", async () => {
      let status;
      try {
        status = await requestJson(`${versionPath}/apply-link`, json(proposal));
      } catch (error) {
        if (error.status === 409) retry();
        throw error;
      }
      await refresh();
      setTriageWanted(status === "triage");
      setReplanWanted(true);
      return t("weekControls.linkSaved");
    });
  }

  /** Mark a task as an exam or quiz (or back to an assignment). */
  function setKind(task, kind) {
    return run(
      `task:${task.id}`,
      async () => {
        try {
          await api(
            `/tasks/${encodeURIComponent(task.id)}`,
            json({ kind, revision: task.revision }, "PATCH"),
          );
        } catch (e) {
          if (e?.status !== 409) throw e;
          // Edited elsewhere since this list loaded: show the latest.
          await refresh();
          return e.message;
        }
        await refresh();
        return t("app.kind.saved");
      },
      () => document.getElementById(`task-${task.id}-kind`),
    );
  }

  /**
   * Split `parent` into a new step. Resolves to true once it was saved, so
   * the form knows to clear itself.
   */
  async function addStage(parent, { title, minutes, due }) {
    let saved = false;
    await run(
      `task:${parent.id}`,
      async () => {
        let result;
        try {
          result = await api(
            `/tasks/${encodeURIComponent(parent.id)}/stages`,
            json({
              title,
              minutes,
              ...(due ? { due } : {}),
              revision: parent.revision,
            }),
          );
        } catch (e) {
          if (e?.status !== 409) throw e;
          await refresh();
          return e.message;
        }
        // Saved: clear the form now, so a failed reload can't lead to a
        // second, duplicate step.
        saved = true;
        await refresh();
        const moved = Number(result?.moved_minutes) || 0;
        const name = cleanTitle(parent.title);
        if (moved <= 0) return t("app.stage.added");
        if (moved >= minutes)
          return t("app.stage.movedAll", { moved: durationShort(moved), name });
        const kept = Number(result?.parent_minutes) || 0;
        return t("app.stage.movedSome", {
          moved: durationShort(moved),
          name,
          kept: durationShort(kept),
        });
      },
      (e) =>
        document.getElementById(
          e ? `task-${parent.id}-step-name` : taskHeadingId(parent),
        ),
    );
    return saved;
  }

  /** Save a new order for `parent`'s steps (ids, first to last). */
  function moveStages(parent, order, movedId) {
    return run(
      `task:${parent.id}`,
      async () => {
        try {
          await api(
            `/tasks/${encodeURIComponent(parent.id)}/stages`,
            json({ order, revision: parent.revision }, "PUT"),
          );
        } catch (e) {
          if (e?.status !== 409) throw e;
          await refresh();
          return e.message;
        }
        await refresh();
        return t("app.stage.reordered");
      },
      () => document.getElementById(taskHeadingId({ id: movedId })),
    );
  }

  function removeTask(task) {
    const hasSteps = saved.tasks.some((other) => other.parent === task.id);
    const ok = window.confirm(
      t(hasSteps ? "app.remove.confirmWithSteps" : "app.remove.confirm", {
        title: task.title,
      }),
    );
    if (!ok) return;
    return run(
      "checklist",
      async () => {
        try {
          await requestNoContent(
            `/api/intake/tasks/${encodeURIComponent(task.id)}`,
            { method: "DELETE" },
          );
        } catch (e) {
          if (e.status === 404 && !isMissingRoute(e)) {
            await refresh();
            return t("app.remove.alreadyRemoved", { title: task.title });
          }
          deleteFailure(e, "task");
        }
        await refresh();
        return t("app.remove.removed", { title: task.title });
      },
      () => headings.checklist.current,
    );
  }

  function clearFinished(count) {
    const ok = window.confirm(t("app.clearFinished.confirm", { count }));
    if (!ok) return;
    return run(
      "checklist",
      async () => {
        let result;
        try {
          result = await api("/tasks/clear-finished", { method: "POST" });
        } catch (e) {
          if (!isMissingRoute(e)) throw e;
          setClearable(false);
          throw Error(t("app.clearFinished.unavailable"), { cause: e });
        }
        await refresh();
        return t("app.clearFinished.done", { count: result.removed });
      },
      () => headings.checklist.current,
    );
  }

  function removeCalendar(source) {
    const ok = window.confirm(t("app.removeCalendar.confirm", { source }));
    if (!ok) return;
    return run(
      "busy",
      async () => {
        try {
          await requestNoContent(
            `/api/intake/calendars/${encodeURIComponent(source)}`,
            { method: "DELETE" },
          );
        } catch (e) {
          if (e.status === 404 && !isMissingRoute(e)) {
            await refresh();
            return t("app.removeCalendar.alreadyRemoved", { source });
          }
          deleteFailure(e, "calendar");
        }
        await refresh();
        return t("app.removeCalendar.removed", { source });
      },
      () => headings.busy.current,
    );
  }

  function deleteEverything() {
    return run(
      "data",
      async () => {
        try {
          await requestNoContent("/api/intake/workspace", {
            method: "DELETE",
          });
        } catch (e) {
          deleteFailure(e, "workspace");
        }
        // Start over as a brand-new workspace (the server cleared the cookie)
        // and drop the offline copies of the old one. A focus timer belongs
        // to a deleted plan now; forget it too.
        await clearOfflineData();
        clearTimer();
        setDrafts([]);
        setRestoredPlan(null);
        setAgentDraft(null);
        setPreviousVersion(null);
        setPlanNotice("");
        setPlanState(NO_PLAN);
        setTriageWanted(false);
        deletions.current += 1;
        setGeneration((n) => n + 1);
        setCheckIns({});
        setWorkspaceRevision((n) => n + 1);
        setSaved(workspaceShape(await api("/workspace")));
        // The new workspace starts with the default language: save ours again.
        saveLanguage(true);
        return t("app.deleteAll.done");
      },
      () => headings.data.current,
    );
  }

  /** Record a new draft version in history and make it the replan baseline. */
  const showDraftVersion = useCallback((version, entry) => {
    if (entry)
      setSaved((current) => ({
        ...current,
        plans: [
          entry,
          ...(current.plans ?? []).filter((p) => p.version !== version),
        ],
      }));
    setRestoredPlan(null);
    setPreviousVersion(version);
    setPlanNotice("");
    // An older note (say "Limits saved") no longer describes the page.
    setFeedback((current) =>
      current.section === "limits" || current.section === "review"
        ? NO_FEEDBACK
        : current,
    );
  }, []);
  const showAgentPlan = useCallback(
    (preview) => {
      showDraftVersion(preview.version_id, preview.history_entry);
      setAgentDraft(preview);
      setIncomingDraftVersion(preview.version_id);
    },
    [showDraftVersion],
  );
  /** Use an earlier schedule as the baseline while respecting today's inputs. */
  function replanFromHistory(plan) {
    return run("history", async () => {
      const preview = await requestJson(
        `/api/scheduling/versions/${encodeURIComponent(plan.version)}/replan`,
        json({
          start_date: start,
          timezone: tz,
          triage: Boolean(plan.shortfalls?.length),
        }),
      );
      if (!preview.version_id)
        throw new Error(preview.explanation || t("app.history.cannotRestore"));
      showAgentPlan(preview);
      setTab("plan");
      closeSettings();
    });
  }

  /** A draft made in the plan panel replaces any assistant draft. */
  const showManualDraft = useCallback(
    (version, entry) => {
      showDraftVersion(version, entry);
      setAgentDraft(null);
    },
    [showDraftVersion],
  );
  /** Stage the assistant's parsed candidates without taking focus. */
  function stageCandidates(candidates) {
    const result = stage(candidates);
    // Focus stays in the chat; the message waits beside the review list.
    setFeedback({
      section: "review",
      status:
        mergeSummary(result, t("app.extract.fromAssistant")) ||
        t("app.extract.assistantDuplicate"),
      error: "",
    });
  }

  /** Change the planning window, explaining why the calendar went away. */
  function changeWindow(nextStart, nextTz) {
    if (nextStart === start && nextTz === tz) return;
    const kept = [restoredPlan, agentDraft].some(
      (p) => p?.start_date === nextStart && p?.timezone === nextTz,
    );
    if (kept) setPlanNotice("");
    else if (hasPlan) setPlanNotice(t("app.windowChanged"));
    setStart(nextStart);
    setTz(nextTz);
  }

  /** Start a blank assignment in the review list and focus its title. */
  function addByHand() {
    const draft = blankDraft();
    setDrafts((ds) => (ds.length >= MAX_REVIEW ? ds : [...ds, draft]));
    setAddOpen(false);
    requestAnimationFrame(() =>
      document.getElementById(draftFieldId(draft, "title"))?.focus(),
    );
  }

  /**
   * Reopen Add work, focusing the document field, or the calendar picker
   * when `toCalendar` is set.
   */
  function openAdd(toCalendar = false) {
    setAddOpen(true);
    setTab("plan");
    // Wait for the form to render before focusing it.
    requestAnimationFrame(() => {
      const target = toCalendar
        ? document.querySelector(".calendar-import input[type=file]")
        : extractField.current;
      target?.focus();
    });
  }

  function goTo(ref) {
    setTab("plan");
    requestAnimationFrame(() => {
      ref.current?.scrollIntoView?.({ block: "start", behavior: "smooth" });
      ref.current?.focus({ preventScroll: true });
    });
  }

  function makePlan() {
    planControls.current?.generate();
    goTo(headings.plan);
  }

  function ask(text) {
    setPrefill({ text, nonce: Date.now() });
    setTab("assistant");
  }

  function openAssistantSettings() {
    setSettingsOpen(true);
    setAssistantFocus((n) => n + 1);
  }

  function openRestSettings() {
    setSettingsOpen(true);
    setRestFocus((n) => n + 1);
  }

  function closeSettings() {
    setSettingsOpen(false);
    // Return focus to the opener only if nothing else took it meanwhile;
    // otherwise this deferred focus lands in the middle of the next thing the
    // student does (typing a space there would reopen Settings).
    requestAnimationFrame(() => {
      if (document.activeElement === document.body)
        settingsButton.current?.focus();
    });
  }

  const time = (value) => formatInstant(value, tz);
  const tasks = saved.tasks;
  const calendars = new Set(saved.busy.map((b) => b.source)).size;
  const showAdd = ready && ((!tasks.length && !drafts.length) || addOpen);
  const step = drafts.length ? 1 : tasks.length ? 2 : 0;
  const approved = planState.phase === "approved";
  const showPlan = ready && (tasks.length > 0 || Boolean(previousVersion));
  return (
    <>
      <div inert={settingsOpen || undefined}>
        <header className="page-header">
          <span className="brand">
            <img src="/icons/icon.svg" alt="" width="36" height="36" />
            {t("common.appName")}
          </span>
          <button
            type="button"
            className="secondary header-settings"
            ref={settingsButton}
            aria-haspopup="dialog"
            onClick={() => setSettingsOpen(true)}
          >
            {t("app.settings")}
          </button>
        </header>
        <main>
          <Hero
            ready={ready}
            tasks={tasks}
            drafts={drafts}
            planState={planState}
            timeZone={tz}
            canPlan={!busy}
            onPlan={makePlan}
            onAdd={() => openAdd()}
            onReview={() => goTo(headings.review)}
            addVisible={showAdd}
          />
          {loadError && (
            <div className="error" role="alert">
              {loadError}
              {!ready && (
                <>
                  {" "}
                  <button type="button" className="link" onClick={retryLoad}>
                    {t("app.retry")}
                  </button>
                </>
              )}
            </div>
          )}
          <ol className="steps" aria-label={t("app.steps.label")}>
            {STEPS.map((nameKey, i) => {
              const done = i < step || (i === 2 && approved);
              return (
                <li key={nameKey} className={done ? "done" : undefined}>
                  <button
                    type="button"
                    aria-current={i === step ? "step" : undefined}
                    onClick={() =>
                      i === 0
                        ? openAdd()
                        : goTo(i === 1 ? headings.review : headings.plan)
                    }
                    disabled={
                      (i === 1 && !drafts.length) || (i === 2 && !showPlan)
                    }
                  >
                    <span className="dot" aria-hidden="true">
                      {done ? "✓" : i + 1}
                    </span>
                    <span className="label">{t(nameKey)}</span>
                    {done && (
                      <span className="visually-hidden">
                        {" "}
                        {t("app.steps.done")}
                      </span>
                    )}
                  </button>
                </li>
              );
            })}
          </ol>
          <div className="workspace" data-tab={tab}>
            <div className="flow">
              <ErrorBoundary name={t("app.boundary.intake")}>
                <fieldset disabled={busy || !ready} className="intake">
                  <legend className="visually-hidden">
                    {t("app.intake.legend")}
                  </legend>
                  {/* The checklist is gone once it is empty, so its result
                      (e.g. after "Clear finished") shows here, whichever of
                      Add work or its summary is displayed. */}
                  {ready && tasks.length === 0 && (
                    <SectionStatus section="checklist" feedback={feedback} />
                  )}
                  {showAdd ? (
                    <section
                      aria-labelledby="add-title"
                      className="panel workflow-panel"
                    >
                      <div className="panel-head">
                        <h2 id="add-title" ref={headings.add} tabIndex={-1}>
                          {t("app.steps.add")}
                        </h2>
                        {tasks.length > 0 && (
                          <button
                            type="button"
                            className="link"
                            onClick={() => setAddOpen(false)}
                          >
                            {t("app.addWork.doneAdding")}
                          </button>
                        )}
                      </div>
                      <AddAssignments
                        onExtract={extract}
                        feedback={feedback}
                        fieldRef={extractField}
                      />
                      <p className="hint by-hand">
                        {t("app.addWork.noDocument")}{" "}
                        <button
                          type="button"
                          className="link"
                          onClick={addByHand}
                        >
                          {t("app.addWork.byHand")}
                        </button>
                      </p>
                      <CalendarImport
                        startDate={start}
                        timeZone={tz}
                        onImport={importCalendar}
                        feedback={feedback}
                        calendars={calendars}
                      />
                    </section>
                  ) : (
                    ready && (
                      <div className="step-summary">
                        <span>
                          {tRich(
                            calendars
                              ? "app.stepSummary.withCalendars"
                              : "app.stepSummary.base",
                            {
                              title: <strong>{t("app.steps.add")}</strong>,
                              progress: tasks.length
                                ? t("app.stepSummary.saved", {
                                    count: tasks.length,
                                  })
                                : t("app.stepSummary.found", {
                                    count: drafts.length,
                                  }),
                              calendars: t("app.stepSummary.calendars", {
                                count: calendars,
                              }),
                            },
                          )}
                        </span>
                        <button
                          type="button"
                          className="secondary"
                          onClick={() => openAdd()}
                        >
                          {t("app.addMore")}
                        </button>
                        <button
                          type="button"
                          className="secondary"
                          onClick={() => openAdd(true)}
                        >
                          {t("app.addCalendar")}
                        </button>
                      </div>
                    )
                  )}
                  {drafts.length > 0 && (
                    <section
                      aria-labelledby="review-title"
                      className="panel workflow-panel"
                    >
                      <div className="panel-head">
                        <h2
                          id="review-title"
                          ref={headings.review}
                          tabIndex={-1}
                        >
                          {t("app.steps.check")}
                        </h2>
                        <p>{t("app.check.hint")}</p>
                      </div>
                      {!showAdd && (
                        <SectionStatus section="extract" feedback={feedback} />
                      )}
                      <SectionStatus section="review" feedback={feedback} />
                      <ReviewDrafts
                        drafts={drafts}
                        onEdit={edit}
                        onDiscard={(id) =>
                          setDrafts((ds) => ds.filter((v) => v.id !== id))
                        }
                        onAdd={() =>
                          setDrafts((ds) =>
                            ds.length >= MAX_REVIEW
                              ? ds
                              : [...ds, blankDraft()],
                          )
                        }
                        onConfirm={confirm}
                        whatIf={{
                          startDate: start,
                          timeZone: tz,
                          disabled: busy || !ready,
                          onSave: () => confirm({ replan: true }),
                        }}
                      />
                    </section>
                  )}
                </fieldset>
              </ErrorBoundary>
              {showPlan && (
                <ErrorBoundary name={t("app.boundary.schedule")}>
                  <section
                    aria-labelledby="plan-title"
                    className="panel plan workflow-panel"
                  >
                    <div className="panel-head">
                      <h2 id="plan-title" ref={headings.plan} tabIndex={-1}>
                        {t("app.steps.plan")}
                      </h2>
                    </div>
                    {!drafts.length && planState.phase === "none" && (
                      <SectionStatus section="review" feedback={feedback} />
                    )}
                    {planNotice && <p className="attention">{planNotice}</p>}
                    {tasks.length > 0 && (
                      <LiveWhatIf
                        key={JSON.stringify([
                          generation,
                          workspaceRevision,
                          start,
                          tz,
                          previousVersion,
                        ])}
                        startDate={start}
                        timeZone={tz}
                        baselineVersion={planState.version}
                        tasks={tasks}
                        busy={saved.busy}
                        disabled={busy}
                        run={(section, task) =>
                          run(section, task, (error) =>
                            error ? null : headings.plan.current,
                          )
                        }
                        onSaved={async (status, draft) => {
                          setTriageWanted(status === "triage");
                          if (draft) showAgentPlan(draft);
                          else {
                            await refresh();
                            setReplanWanted(true);
                          }
                        }}
                      />
                    )}
                    <SectionStatus section="live-what-if" feedback={feedback} />
                    <SectionStatus section="step-link" feedback={feedback} />
                    <ScheduleDraft
                      key={`${generation}:${workspaceRevision}:${start}:${tz}:${incomingDraftVersion}`}
                      startDate={start}
                      timeZone={tz}
                      tasks={tasks}
                      busy={saved.busy}
                      disabled={working || assistantBusy || offline}
                      previousVersion={previousVersion}
                      initialDraft={
                        agentDraft?.start_date === start &&
                        agentDraft.timezone === tz
                          ? agentDraft
                          : null
                      }
                      restoredPlan={
                        restoredPlan?.start_date === start &&
                        restoredPlan.timezone === tz
                          ? restoredPlan
                          : null
                      }
                      onDraftVersion={showManualDraft}
                      onBusy={setScheduleBusy}
                      onState={setPlanState}
                      triageWanted={triageWanted}
                      onTriage={setTriageWanted}
                      controlsRef={planControls}
                      onAsk={ask}
                      checkIns={checkIns}
                      onCheckedIn={recordCheckIn}
                      onOpenRest={openRestSettings}
                      onApplyLink={applyStepLink}
                      pins={saved.pins}
                      onPins={(pins) =>
                        setSaved((current) => ({ ...current, pins }))
                      }
                    />
                  </section>
                </ErrorBoundary>
              )}
              {ready && tasks.length > 0 && (
                <ErrorBoundary name={t("app.boundary.assignments")}>
                  <PaceSuggestions
                    suggestions={paceSuggestions}
                    disabled={busy || !ready}
                    onApply={applyPace}
                    startDate={start}
                    timeZone={tz}
                    onStale={refresh}
                    feedback={feedback}
                  />
                  <Checklist
                    tasks={tasks}
                    timeZone={tz}
                    disabled={busy || !ready}
                    onLog={logWork}
                    onFinishEarly={finishEarly}
                    onRemove={removable.task ? removeTask : null}
                    onClearFinished={clearable ? clearFinished : null}
                    onPriority={setPriority}
                    onKind={setKind}
                    onAddStage={addStage}
                    onMoveStages={moveStages}
                    shortfalls={planState.shortfalls ?? []}
                    startDate={start}
                    versionId={planState.version ?? null}
                    feedback={feedback}
                    headingRef={headings.checklist}
                  />
                </ErrorBoundary>
              )}
            </div>
            <div className="assistant-column">
              {ready && (
                <ErrorBoundary name={t("app.boundary.assistant")}>
                  <AgentChat
                    key={generation}
                    startDate={start}
                    timeZone={tz}
                    disabled={working || scheduleBusy || offline}
                    onPlan={showAgentPlan}
                    onCandidates={stageCandidates}
                    onWorkspaceChange={refresh}
                    onBusy={setAssistantBusy}
                    prefill={prefill}
                    onOpenAssistantSettings={openAssistantSettings}
                  />
                </ErrorBoundary>
              )}
            </div>
          </div>
        </main>
        <nav className="mobile-tabs" aria-label={t("app.tabs.label")}>
          <button
            type="button"
            aria-pressed={tab === "plan"}
            onClick={() => setTab("plan")}
          >
            {t("app.tabs.plan")}
          </button>
          <button
            type="button"
            aria-pressed={tab === "assistant"}
            onClick={() => setTab("assistant")}
          >
            {t("app.tabs.assistant")}
          </button>
        </nav>
      </div>
      <SettingsDrawer open={settingsOpen} onClose={closeSettings}>
        <ErrorBoundary name={t("app.boundary.settings")}>
          <section aria-labelledby="window-title" className="panel">
            <h2 id="window-title" className="visually-hidden">
              {t("app.settings.planningDates")}
            </h2>
            <PlanningWindow
              timeZone={tz}
              startDate={start}
              onTimeZone={(zone) => changeWindow(start, zone)}
              onStartDate={(date) => changeWindow(date, tz)}
              disabled={busy}
            />
          </section>
          <AppearanceSettings />
          <LanguageSettings />
          <AssistantSettings focusNonce={assistantFocus} />
          {ready && (
            <StudyLimits
              key={generation}
              timeZone={tz}
              disabled={busy}
              run={run}
              onSaved={refresh}
              feedback={feedback}
              restFocus={restFocus}
              startDate={start}
              onReplan={replanAfterSave}
            />
          )}
          <BusyTimes
            busy={saved.busy}
            timeZone={tz}
            disabled={busy || !ready}
            onRemove={removable.calendar ? removeCalendar : null}
            feedback={feedback}
            headingRef={headings.busy}
          />
          <SavedDocuments key={generation} disabled={busy} />
          <CalendarReminders key={generation} />
          <CalendarFeed key={generation} />
          <section aria-labelledby="history-title" className="panel">
            <h2 id="history-title">{t("app.history.title")}</h2>
            <SectionStatus section="history" feedback={feedback} />
            {saved.plans.length ? (
              saved.plans.map((plan, i) => (
                <details key={plan.version}>
                  <summary>
                    {i === 0
                      ? t("app.history.latest", { time: time(plan.recorded) })
                      : t("app.history.numbered", {
                          number: saved.plans.length - i,
                          time: time(plan.recorded),
                        })}
                  </summary>
                  <ol>
                    {(plan.sessions ?? []).map((slot, j) => (
                      <li key={j}>
                        {t("app.history.session", {
                          title: slot.title,
                          start: time(slot.start),
                          end: time(slot.end),
                        })}
                      </li>
                    ))}
                  </ol>
                  {plan.start_date && (
                    <button
                      type="button"
                      className="secondary"
                      disabled={busy || !ready}
                      onClick={() => replanFromHistory(plan)}
                    >
                      {t("app.history.remake")}
                    </button>
                  )}
                </details>
              ))
            ) : (
              <p className="hint">{t("app.history.empty")}</p>
            )}
          </section>
          {ready && (
            <DeleteAllData
              available={removable.workspace}
              disabled={busy}
              onDelete={deleteEverything}
              feedback={feedback}
              headingRef={headings.data}
            />
          )}
        </ErrorBoundary>
      </SettingsDrawer>
    </>
  );
}

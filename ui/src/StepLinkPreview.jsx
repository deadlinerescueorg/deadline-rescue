import { useEffect, useId, useState } from "react";
import { json, requestJson } from "./api.js";
import { useI18n } from "./i18n/index.js";
import WeeklySchedule from "./WeeklySchedule.jsx";
import { formatInstant } from "./time.js";

/** Preview an additive prerequisite with the same planner used to replan. */
export default function StepLinkPreview({
  versionPath,
  link,
  tasks,
  startDate,
  timeZone,
  onApply,
  onCancel,
  disabled,
}) {
  const { t, lang } = useI18n();
  const heading = useId();
  const [reply, setReply] = useState(null);
  const [attempt, setAttempt] = useState(0);
  const earlier = link.earlier.id;
  const later = link.later.id;
  useEffect(() => {
    const controller = new AbortController();
    requestJson(`${versionPath}/preview-link`, {
      ...json({ earlier, later }),
      signal: controller.signal,
    }).then(
      ({ preview, revision }) => {
        if (!controller.signal.aborted)
          setReply({ lang, result: preview, revision });
      },
      (error) => {
        if (!controller.signal.aborted)
          setReply({ lang, error: error.message });
      },
    );
    return () => controller.abort();
  }, [versionPath, earlier, later, lang, attempt]);
  const current = reply?.lang === lang ? reply : null;
  const result = current?.result;
  const titles = new Map(tasks.map((task) => [task.id, task.title]));
  const moved = result?.changes?.moved ?? [];
  const successful = result?.status === "fits" || result?.status === "triage";

  function retry() {
    setReply(null);
    setAttempt((count) => count + 1);
  }

  return (
    <section className="deadline-map__picker" aria-labelledby={heading}>
      <h4 id={heading}>{t("weekControls.linkPreview")}</h4>
      <p>
        {t("weekControls.order", {
          earlier: link.earlier.title,
          later: link.later.title,
        })}
      </p>
      <div role="status">
        {!current ? t("whatIf.working") : result?.summary}
      </div>
      {current?.error && <p role="alert">{current.error}</p>}
      {!successful && result?.explanation && <p>{result.explanation}</p>}
      {moved.length > 0 && (
        <ul className="week-controls__moves">
          {moved.map(({ previous, current }) => (
            <li key={`${current.task_id}@${current.start}`}>
              <strong>
                {titles.get(current.task_id) ??
                  t("weeklySchedule.studySession")}
              </strong>
              <span>
                {formatInstant(previous.start, timeZone)} →{" "}
                {formatInstant(current.start, timeZone)}
              </span>
            </li>
          ))}
        </ul>
      )}
      {successful && (
        <details>
          <summary>{t("weekControls.previewCalendar")}</summary>
          <WeeklySchedule
            startDate={startDate}
            timeZone={timeZone}
            tasks={tasks}
            sessions={result.sessions}
            changes={result.changes}
            compact
          />
        </details>
      )}
      <div className="actions">
        {successful && (
          <button
            type="button"
            disabled={disabled}
            onClick={() =>
              onApply(
                versionPath,
                {
                  earlier,
                  later,
                  status: result.status,
                  revision: current.revision,
                },
                retry,
              )
            }
          >
            {t("weekControls.applyLink")}
          </button>
        )}
        {current?.error && (
          <button type="button" disabled={disabled} onClick={retry}>
            {t("app.retry")}
          </button>
        )}
        <button
          type="button"
          className="secondary"
          disabled={disabled}
          onClick={onCancel}
        >
          {t("weeklySchedule.move.cancel")}
        </button>
      </div>
    </section>
  );
}

import { useId } from "react";
import { dateTimeFormat } from "./i18n/format.js";
import { useI18n } from "./i18n/index.js";
import { durationShort } from "./plan.js";
import { WINDOW_DAYS, zonedToIso } from "./time.js";

function planningDay(startDate, offset) {
  const day = new Date(`${startDate}T00:00:00Z`);
  day.setUTCDate(day.getUTCDate() + offset);
  return day.toISOString().slice(0, 10);
}

/** Count only future work in the projection, alongside saved remaining effort. */
function project(tasks, sessions, cutoff, now) {
  const minutes = new Map();
  const deadlines = new Map(
    tasks.map((task) => [task.id, Date.parse(task.due)]),
  );
  let planned = 0;
  for (const block of sessions) {
    const start = Date.parse(block.start);
    const end = Date.parse(block.end);
    if (start < now || end > cutoff) continue;
    const duration = (end - start) / 60000;
    planned += duration;
    if (end <= deadlines.get(block.task_id)) {
      minutes.set(block.task_id, (minutes.get(block.task_id) ?? 0) + duration);
    }
  }
  const complete = tasks.filter(
    (task) => task.minutes > 0 && (minutes.get(task.id) ?? 0) >= task.minutes,
  );
  const risk = tasks.filter(
    (task) =>
      task.minutes > 0 &&
      deadlines.get(task.id) < cutoff &&
      !complete.includes(task),
  );
  return { planned, complete, risk };
}

export default function WeekPlayhead({
  startDate,
  timeZone,
  tasks,
  sessions,
  now,
  projection,
  onScrub,
}) {
  const { t } = useI18n();
  const heading = useId();
  const offset = projection?.offset ?? 0;
  const day = projection?.day ?? startDate;
  const summary =
    projection && project(tasks, sessions, projection.cutoff, now.getTime());
  const dayText = dateTimeFormat({
    timeZone: "UTC",
    weekday: "long",
    month: "short",
    day: "numeric",
  }).format(new Date(`${day}T00:00:00Z`));

  function scrub(value) {
    const next = planningDay(startDate, value);
    const through = Date.parse(
      zonedToIso(`${planningDay(startDate, value + 1)}T00:00`, timeZone),
    );
    onScrub({ day: next, cutoff: through, offset: value });
  }

  return (
    <section className="week-playhead" aria-labelledby={heading}>
      <div className="week-playhead__head">
        <h4 id={heading}>{t("weekControls.playhead")}</h4>
        {projection && (
          <button
            type="button"
            className="link"
            onClick={() => {
              onScrub(null);
            }}
          >
            {t("weekControls.reset")}
          </button>
        )}
      </div>
      <label>
        {t("weekControls.through")}
        <input
          type="range"
          min={0}
          max={WINDOW_DAYS - 1}
          value={offset ?? 0}
          aria-valuetext={dayText}
          style={{
            "--playhead": `${(100 * (offset ?? 0)) / (WINDOW_DAYS - 1)}%`,
          }}
          onFocus={() => {
            if (!projection) scrub(0);
          }}
          onChange={(event) => scrub(Number(event.target.value))}
        />
      </label>
      {!summary ? (
        <p className="hint">{t("weekControls.playheadHint")}</p>
      ) : (
        <div role="status" className="week-playhead__summary">
          <strong>{dayText}</strong>
          <span>
            {t("weekControls.projected", {
              time: durationShort(summary.planned),
              count: summary.complete.length,
            })}
          </span>
          {summary.risk.length > 0 ? (
            <div>
              <span>{t("weekControls.risk")}</span>
              <ul>
                {summary.risk.map((task) => (
                  <li key={task.id}>{task.title}</li>
                ))}
              </ul>
            </div>
          ) : (
            <span>{t("weekControls.noRisk")}</span>
          )}
        </div>
      )}
    </section>
  );
}

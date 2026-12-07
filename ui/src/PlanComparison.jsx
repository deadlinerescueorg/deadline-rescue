import { useId, useMemo, useState } from "react";
import { dateTimeFormat } from "./i18n/format.js";
import { useI18n } from "./i18n/index.js";
import {
  clockRange,
  colorSlots,
  durationShort,
  durationWords,
  localDay,
  zoneName,
} from "./plan.js";
import { comparePlans, DAYS_PER_WEEK } from "./planComparison.js";
import useMediaQuery from "./useMediaQuery.js";
import "./PlanComparison.css";

const MINUTE_MS = 60_000;

function dateAt(day) {
  return new Date(`${day}T00:00:00Z`);
}

function sessionTime(block, timeZone) {
  const start = new Date(block.start);
  const end = new Date(block.end);
  if (localDay(start, timeZone) !== localDay(end, timeZone))
    return dateTimeFormat({
      timeZone,
      dateStyle: "medium",
      timeStyle: "short",
    }).formatRange(start, end);
  const day = dateTimeFormat({ timeZone, dateStyle: "medium" }).format(start);
  return `${day} · ${clockRange(start, end, timeZone, true)}`;
}

function PlanDays({
  side,
  days,
  scale,
  timeZone,
  titles,
  colors,
  selected,
  onSelect,
}) {
  const { t } = useI18n();
  const heading = useId();
  const weekday = dateTimeFormat({
    weekday: "short",
    day: "numeric",
    timeZone: "UTC",
  });
  const fullDay = dateTimeFormat({
    weekday: "long",
    month: "long",
    day: "numeric",
    timeZone: "UTC",
  });
  const total = days.reduce((sum, day) => sum + day.minutes, 0);
  return (
    <section
      aria-labelledby={heading}
      className="plan-compare__plan"
      data-side={side}
    >
      <header>
        <h5 id={heading}>{t(`whatIf.compare.${side}`)}</h5>
        <span>{t("whatIf.compare.total", { time: durationShort(total) })}</span>
      </header>
      <ol className="plan-compare__days">
        {days.map(({ day, parts, minutes }) => (
          <li key={day}>
            <time dateTime={day}>
              <span aria-hidden="true">{weekday.format(dateAt(day))}</span>
              <span className="visually-hidden">
                {fullDay.format(dateAt(day))}
              </span>
            </time>
            <div className="plan-compare__track">
              {parts.map((part) => {
                const { change, start, end, taskId } = part;
                const title =
                  titles.get(taskId) ?? t("weeklySchedule.studySession");
                const time = clockRange(start, end, timeZone, true);
                const size = (end - start) / MINUTE_MS;
                const props = {
                  "data-color": colors.get(taskId) ?? 0,
                  className: "plan-compare__block",
                  style: { "--share": `${(100 * size) / scale}%` },
                };
                return change ? (
                  <button
                    {...props}
                    type="button"
                    key={start}
                    data-change={change.kind}
                    aria-pressed={selected === change.id}
                    aria-label={t("whatIf.compare.block", {
                      title,
                      time,
                      change: t(`whatIf.compare.${change.kind}`),
                    })}
                    title={`${title} · ${time}`}
                    onClick={() => onSelect(change.id)}
                  >
                    <span aria-hidden="true">
                      {change.kind === "added"
                        ? "+"
                        : change.kind === "removed"
                          ? "−"
                          : "↔"}
                    </span>
                  </button>
                ) : (
                  <span {...props} key={start} title={`${title} · ${time}`}>
                    <span className="visually-hidden">
                      {title} · {time}
                    </span>
                  </span>
                );
              })}
            </div>
            <span
              className="plan-compare__daily"
              aria-label={t("whatIf.compare.total", {
                time: durationWords(minutes),
              })}
            >
              {minutes ? durationShort(minutes) : "—"}
            </span>
          </li>
        ))}
      </ol>
    </section>
  );
}

function SessionChange({ change, titles, timeZone }) {
  const { t } = useI18n();
  return (
    <div className="plan-compare__selection" role="status">
      {change && (
        <>
          <p>
            <strong>
              {titles.get((change.before ?? change.after).task_id) ??
                t("weeklySchedule.studySession")}
            </strong>
            <span>{t(`whatIf.compare.${change.kind}`)}</span>
          </p>
          <dl>
            {["before", "after"].map((side) => (
              <div key={side}>
                <dt>{t(`whatIf.compare.${side}`)}</dt>
                <dd>
                  {change[side]
                    ? sessionTime(change[side], timeZone)
                    : t("whatIf.compare.unscheduled")}
                </dd>
              </div>
            ))}
          </dl>
        </>
      )}
    </div>
  );
}

function DeadlineChanges({ deadlines, shortfalls, titles }) {
  const { t } = useI18n();
  return (
    <>
      {deadlines.length > 0 && (
        <div className="plan-compare__deadlines">
          <h5>{t("whatIf.compare.tight")}</h5>
          <ul>
            {deadlines.map(({ id, title, before, after }) => (
              <li key={id}>
                <strong>{title}</strong>
                <span>
                  {t("whatIf.compare.buffer", {
                    before: durationShort(before),
                    after: durationShort(after),
                  })}
                </span>
              </li>
            ))}
          </ul>
        </div>
      )}
      {shortfalls.length > 0 && (
        <div className="plan-compare__deadlines">
          <h5>{t("whatIf.compare.shortfalls")}</h5>
          <ul>
            {shortfalls.map(
              ({ task_id, remaining_minutes, planned_minutes }) => (
                <li key={task_id}>
                  <strong>
                    {titles.get(task_id) ?? t("weeklySchedule.studySession")}
                  </strong>
                  <span>
                    {durationWords(remaining_minutes - planned_minutes)}
                  </span>
                </li>
              ),
            )}
          </ul>
        </div>
      )}
    </>
  );
}

/** Compare the plan the solver started from with the plan it just previewed. */
export default function PlanComparison({ result, startDate, timeZone, tasks }) {
  const { t } = useI18n();
  const heading = useId();
  const compact = useMediaQuery("(max-width: 800px)");
  const [mode, setMode] = useState(null);
  const [selected, setSelected] = useState(null);
  const [week, setWeek] = useState(0);
  const { before, after, changes, deadlines } = useMemo(
    () => comparePlans(result, startDate, timeZone, tasks),
    [result, startDate, timeZone, tasks],
  );
  const view =
    compact && mode === "both"
      ? "after"
      : (mode ?? (compact ? "after" : "both"));
  const from = week * DAYS_PER_WEEK;
  const currentDays = before.slice(from, from + DAYS_PER_WEEK);
  const previewDays = after.slice(from, from + DAYS_PER_WEEK);
  const scale = Math.max(
    30,
    ...[...currentDays, ...previewDays].map((day) => day.minutes),
  );
  const colors = colorSlots(tasks);
  const titles = new Map(Object.entries(result.baseline_titles ?? {}));
  for (const task of tasks) titles.set(task.id, task.title);
  const range = dateTimeFormat({
    month: "short",
    day: "numeric",
    timeZone: "UTC",
  }).formatRange(dateAt(currentDays[0].day), dateAt(currentDays.at(-1).day));
  const selectedChange = changes.find((change) => change.id === selected);

  return (
    <section aria-labelledby={heading} className="plan-compare">
      <div className="plan-compare__head">
        <h4 id={heading}>{t("whatIf.compare.title")}</h4>
        <div className="plan-compare__weeks">
          <button
            type="button"
            className="secondary icon"
            disabled={week === 0}
            aria-label={t("weeklySchedule.previousWeek")}
            onClick={() => setWeek(0)}
          >
            ‹
          </button>
          <span>{range}</span>
          <button
            type="button"
            className="secondary icon"
            disabled={week === 1}
            aria-label={t("weeklySchedule.nextWeek")}
            onClick={() => setWeek(1)}
          >
            ›
          </button>
        </div>
      </div>
      <div
        className="plan-compare__modes"
        role="group"
        aria-label={t("whatIf.compare.view")}
      >
        {(compact ? ["before", "after"] : ["both", "before", "after"]).map(
          (item) => (
            <button
              type="button"
              className="secondary"
              key={item}
              aria-pressed={view === item}
              onClick={() => setMode(item)}
            >
              {t(`whatIf.compare.${item}`)}
            </button>
          ),
        )}
      </div>
      <p className="hint">
        {t(changes.length ? "whatIf.compare.hint" : "whatIf.compare.same", {
          zone: zoneName(timeZone),
        })}
      </p>
      <div className="plan-compare__plans" data-view={view}>
        {[
          ["before", currentDays],
          ["after", previewDays],
        ]
          .filter(([side]) => view === "both" || view === side)
          .map(([side, days]) => (
            <PlanDays
              key={side}
              {...{ side, days, scale, timeZone, titles, colors, selected }}
              onSelect={(id) =>
                setSelected((current) => (current === id ? null : id))
              }
            />
          ))}
      </div>
      <SessionChange
        change={selectedChange}
        titles={titles}
        timeZone={timeZone}
      />
      <DeadlineChanges
        deadlines={deadlines}
        shortfalls={result.shortfalls ?? []}
        titles={titles}
      />
    </section>
  );
}

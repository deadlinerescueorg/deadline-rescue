import { useEffect, useId, useMemo, useRef, useState } from "react";
import { json, requestJson } from "./api.js";
import { dateTimeFormat } from "./i18n/format.js";
import { useI18n } from "./i18n/index.js";
import {
  clockRange,
  colorSlots,
  durationShort,
  localDay,
  mergeSessions,
  zoneName,
} from "./plan.js";
import StepLinkPreview from "./StepLinkPreview.jsx";
import { formatInstant, WINDOW_DAYS } from "./time.js";
import "./DeadlineMap.css";

const DAY_MS = 86400000;
const MINUTE_MS = 60000;

function dayDate(day) {
  return new Date(`${day}T00:00:00Z`);
}

function timeRange(block, timeZone) {
  const date = formatInstant(block.start, timeZone);
  if (localDay(block.start, timeZone) !== localDay(block.end, timeZone))
    return `${date} – ${formatInstant(block.end, timeZone)}`;
  const day = dateTimeFormat({ timeZone, dateStyle: "medium" }).format(
    new Date(block.start),
  );
  return `${day} · ${clockRange(block.start, block.end, timeZone, true)}`;
}

function slotKey(option) {
  return `${option.session.start}|${option.relocation?.current.start ?? ""}`;
}

function DeadlineRows({
  tasks,
  blocks,
  startDate,
  timeZone,
  selected,
  onSelect,
  linking,
  linkFrom,
  onDropLink,
  disabled,
}) {
  const { t } = useI18n();
  const dragging = useRef(null);
  const colors = colorSlots(tasks);
  const start = dayDate(startDate).getTime();
  const dayIndex = (time) =>
    Math.floor((dayDate(localDay(time, timeZone)).getTime() - start) / DAY_MS);
  const studyDays = new Map();
  for (const block of blocks) {
    if (!studyDays.has(block.task_id)) studyDays.set(block.task_id, new Set());
    studyDays.get(block.task_id).add(dayIndex(block.start));
  }
  const rows = tasks
    .map((task) => ({
      task,
      due: Number.isFinite(Date.parse(task.due)) ? dayIndex(task.due) : -1,
      study: studyDays.get(task.id) ?? new Set(),
    }))
    .filter(({ due, study }) => study.size || (due >= 0 && due < WINDOW_DAYS))
    .sort((a, b) => (a.task.due ?? "").localeCompare(b.task.due ?? ""));
  const dateLabel = dateTimeFormat({
    month: "short",
    day: "numeric",
    timeZone: "UTC",
  });

  return (
    <div
      className="deadline-map__scroll"
      role="region"
      aria-label={t("deadlineMap.timeline")}
      tabIndex={0}
    >
      <div className="deadline-map__timeline">
        <div
          className="deadline-map__row deadline-map__dates"
          aria-hidden="true"
        >
          <span />
          <div>
            {Array.from({ length: WINDOW_DAYS }, (_, index) => (
              <span key={index}>
                {dateLabel.format(new Date(start + index * DAY_MS))}
              </span>
            ))}
          </div>
        </div>
        {rows.map(({ task, due, study }) => {
          return (
            // The nested button provides keyboard and touch access to linking.
            // eslint-disable-next-line jsx-a11y-x/no-static-element-interactions
            <div
              className="deadline-map__row"
              data-color={colors.get(task.id)}
              key={task.id}
              draggable={linking && !disabled}
              onDragStart={(event) => {
                if (!linking || disabled) return;
                dragging.current = task;
                event.dataTransfer.effectAllowed = "move";
                event.dataTransfer.setData("text/plain", task.title);
              }}
              onDragEnd={() => {
                dragging.current = null;
              }}
              onDragEnter={(event) => {
                if (
                  linking &&
                  dragging.current &&
                  dragging.current.id !== task.id
                )
                  event.preventDefault();
              }}
              onDragOver={(event) => {
                if (
                  !linking ||
                  !dragging.current ||
                  dragging.current.id === task.id
                )
                  return;
                event.preventDefault();
                event.dataTransfer.dropEffect = "move";
              }}
              onDrop={(event) => {
                if (!linking || !dragging.current) return;
                event.preventDefault();
                onDropLink(dragging.current, task);
                dragging.current = null;
              }}
            >
              <button
                type="button"
                className="secondary"
                aria-pressed={
                  linking ? linkFrom?.id === task.id : selected === task.id
                }
                disabled={linking && disabled}
                onClick={() => onSelect(task)}
              >
                {task.title}
              </button>
              <div className="deadline-map__strip" aria-hidden="true">
                {Array.from({ length: WINDOW_DAYS }, (_, index) => (
                  <span
                    key={index}
                    data-study={study.has(index)}
                    data-due={due === index}
                  >
                    {due === index ? "◆" : study.has(index) ? "●" : ""}
                  </span>
                ))}
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}

function SlotPicker({
  versionPath,
  source,
  tasks,
  timeZone,
  disabled,
  onSaved,
  onSaving,
  onClose,
}) {
  const { t } = useI18n();
  const title = useId();
  const [outcome, setOutcome] = useState(null);
  const [attempt, setAttempt] = useState(0);
  const [day, setDay] = useState(null);
  const [selection, setSelection] = useState(null);
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState("");
  const path = `${versionPath}/slot-options`;
  const { block, recover } = source;
  const options = [...(outcome?.options ?? [])].sort(
    (first, second) =>
      Date.parse(first.session.start) - Date.parse(second.session.start),
  );
  const days = [
    ...new Set(options.map(({ session }) => localDay(session.start, timeZone))),
  ].sort();
  const activeDay = days.includes(day) ? day : days[0];
  const chosen = options.find((option) => slotKey(option) === selection);
  const taskTitle = (id) =>
    tasks.find((task) => task.id === id)?.title ??
    t("weeklySchedule.studySession");
  const dayLabel = dateTimeFormat({
    weekday: "short",
    month: "short",
    day: "numeric",
    timeZone: "UTC",
  });

  useEffect(() => {
    const controller = new AbortController();
    requestJson(path, {
      ...json({ task_id: block.task_id, start: block.start, recover }),
      signal: controller.signal,
    }).then(
      (result) => {
        if (!controller.signal.aborted) setOutcome(result);
      },
      (error) => {
        if (!controller.signal.aborted) setOutcome({ error: error.message });
      },
    );
    return () => controller.abort();
  }, [attempt, block, path, recover]);

  function retry() {
    setOutcome(null);
    setSelection(null);
    setSaveError("");
    setAttempt((attempt) => attempt + 1);
  }

  async function save() {
    if (!chosen || saving || disabled) return;
    setSaving(true);
    onSaving(true);
    setSaveError("");
    try {
      const { draft } = await requestJson(
        path,
        json({
          task_id: block.task_id,
          start: block.start,
          recover,
          target: chosen.session.start,
          target_end: chosen.session.end,
          relocated_to: chosen.relocation?.current.start,
        }),
      );
      onSaved(draft, chosen.session.start, block.task_id);
    } catch (error) {
      setSaveError(error.message);
    } finally {
      setSaving(false);
      onSaving(false);
    }
  }

  return (
    <section className="deadline-map__picker" aria-labelledby={title}>
      <h4 id={title}>
        {t(recover ? "deadlineMap.recover" : "deadlineMap.find")}
      </h4>
      <p className="hint">
        {taskTitle(block.task_id)} · {timeRange(block, timeZone)}
      </p>
      {!outcome && <p role="status">{t("deadlineMap.searching")}</p>}
      {outcome?.error && <p role="alert">{outcome.error}</p>}
      {outcome?.options?.length === 0 && (
        <p role="status">{t("deadlineMap.noSlots")}</p>
      )}
      {days.length > 0 && (
        <>
          <div
            className="deadline-map__choices"
            role="group"
            aria-label={t("weeklySchedule.chooseDay")}
          >
            {days.map((date) => (
              <button
                type="button"
                className="secondary"
                aria-pressed={activeDay === date}
                disabled={saving}
                key={date}
                onClick={() => {
                  setDay(date);
                  setSelection(null);
                  setSaveError("");
                }}
              >
                {dayLabel.format(dayDate(date))}
              </button>
            ))}
          </div>
          <div
            className="deadline-map__choices"
            role="group"
            aria-label={t("deadlineMap.available")}
          >
            {options
              .filter(
                ({ session }) =>
                  localDay(session.start, timeZone) === activeDay,
              )
              .map((option) => (
                <button
                  type="button"
                  className="secondary"
                  disabled={saving}
                  key={slotKey(option)}
                  aria-pressed={chosen === option}
                  onClick={() => {
                    setSelection(slotKey(option));
                    setSaveError("");
                  }}
                >
                  {clockRange(
                    option.session.start,
                    option.session.end,
                    timeZone,
                    true,
                  )}
                  {option.relocation && (
                    <small>{t("deadlineMap.shiftsOne")}</small>
                  )}
                </button>
              ))}
          </div>
        </>
      )}
      <div className="deadline-map__slot" role="status">
        {chosen && (
          <>
            <p>
              <strong>{t("deadlineMap.newTime")}</strong>{" "}
              {timeRange(chosen.session, timeZone)}
            </p>
            <p>
              {chosen.relocation
                ? t("deadlineMap.shift", {
                    title: taskTitle(chosen.relocation.previous.task_id),
                    from: timeRange(chosen.relocation.previous, timeZone),
                    to: timeRange(chosen.relocation.current, timeZone),
                  })
                : t("deadlineMap.openSlot")}
            </p>
          </>
        )}
      </div>
      {saveError && <p role="alert">{saveError}</p>}
      <div className="actions">
        {chosen && (
          <button
            type="button"
            disabled={saving || disabled || Boolean(saveError)}
            onClick={save}
          >
            {t(saving ? "deadlineMap.saving" : "deadlineMap.save")}
          </button>
        )}
        {(outcome?.error || saveError) && (
          <button type="button" className="secondary" onClick={retry}>
            {t("deadlineMap.retry")}
          </button>
        )}
        <button
          type="button"
          className="secondary"
          disabled={saving}
          onClick={onClose}
        >
          {t("deadlineMap.close")}
        </button>
      </div>
    </section>
  );
}

/** Link assignment steps and study days to the schedule and its slot options. */
export default function DeadlineMap({
  tasks,
  sessions,
  startDate,
  timeZone,
  now,
  versionPath,
  disabled,
  canFind,
  missed,
  selected,
  onSelect,
  onShow,
  source,
  onSource,
  onSaved,
  onSaving,
  headingRef,
  onApplyLink,
  pins,
}) {
  const { t } = useI18n();
  const heading = useId();
  const [linking, setLinking] = useState(false);
  const [earlier, setEarlier] = useState(null);
  const [link, setLink] = useState(null);
  const linkButton = useRef(null);

  function resetLink() {
    linkButton.current?.focus();
    setLinking(false);
    setEarlier(null);
    setLink(null);
  }

  function proposeLink(first, second) {
    if (disabled || first.id === second.id) return;
    setEarlier(first);
    setLink({ earlier: first, later: second });
  }

  function choose(task) {
    if (!linking) onSelect(task);
    else if (link || !earlier || earlier.id === task.id) {
      setEarlier(task);
      setLink(null);
    } else proposeLink(earlier, task);
  }

  const blocks = useMemo(() => mergeSessions(sessions), [sessions]);
  const selectedTask = tasks.find((task) => task.id === selected);
  const study = blocks.filter((block) => block.task_id === selected);
  const last = study.at(-1);
  const after = tasks.filter((task) => task.prerequisites?.includes(selected));
  const before = tasks.filter((task) =>
    selectedTask?.prerequisites?.includes(task.id),
  );
  const deadline = Date.parse(selectedTask?.due);
  const buffer = last && (deadline - Date.parse(last.end)) / MINUTE_MS;
  const missedBlocks = missed.filter(
    (entry) => Date.parse(entry.end) <= now.getTime(),
  );

  return (
    <section className="deadline-map" aria-labelledby={heading}>
      <h3 ref={headingRef} id={heading} tabIndex={-1}>
        {t("deadlineMap.title")}
      </h3>
      <p className="hint">
        {t("deadlineMap.legend", { zone: zoneName(timeZone) })}
      </p>
      {onApplyLink && versionPath && (
        <div className="week-controls__link">
          <button
            ref={linkButton}
            type="button"
            className="secondary"
            aria-pressed={linking}
            disabled={disabled}
            onClick={() => {
              if (linking) resetLink();
              else setLinking(true);
            }}
          >
            {t("weekControls.link")}
          </button>
          {linking && (
            <p role="status">
              {earlier
                ? t("weekControls.chooseLater", { title: earlier.title })
                : t("weekControls.chooseEarlier")}
            </p>
          )}
        </div>
      )}
      <DeadlineRows
        {...{ tasks, blocks, startDate, timeZone, selected, linking, disabled }}
        onSelect={choose}
        linkFrom={earlier}
        onDropLink={proposeLink}
      />
      {link && linking && versionPath && (
        <StepLinkPreview
          key={`${versionPath}:${link.earlier.id}:${link.later.id}:${JSON.stringify(pins)}`}
          {...{ versionPath, link, tasks, startDate, timeZone, disabled }}
          onApply={onApplyLink}
          onCancel={resetLink}
        />
      )}
      {selectedTask && !linking && (
        <div className="deadline-map__detail">
          <h4>{selectedTask.title}</h4>
          {Number.isFinite(deadline) && (
            <p>
              {t("deadlineMap.due", {
                time: formatInstant(selectedTask.due, timeZone),
              })}
            </p>
          )}
          {Number.isFinite(buffer) && buffer >= 0 && (
            <p className="hint">
              {t("deadlineMap.buffer", { time: durationShort(buffer) })}
            </p>
          )}
          {[
            ["before", before],
            ["after", after],
          ].map(
            ([relation, related]) =>
              related.length > 0 && (
                <div className="deadline-map__relations" key={relation}>
                  <strong>{t(`deadlineMap.${relation}`)}</strong>
                  {related.map((task) => (
                    <button
                      className="link"
                      type="button"
                      key={task.id}
                      onClick={() => onSelect(task)}
                    >
                      {task.title}
                    </button>
                  ))}
                </div>
              ),
          )}
          {study.length ? (
            <ul className="deadline-map__sessions">
              {study.map((block) => (
                <li key={block.start}>
                  <button
                    type="button"
                    className="link"
                    onClick={() => onShow(block.start)}
                  >
                    {timeRange(block, timeZone)}
                  </button>
                  {canFind && Date.parse(block.start) >= now.getTime() && (
                    <button
                      type="button"
                      className="secondary"
                      disabled={disabled}
                      onClick={() => onSource({ block, recover: false })}
                    >
                      {t("deadlineMap.find")}
                    </button>
                  )}
                </li>
              ))}
            </ul>
          ) : (
            <p>{t("deadlineMap.noSessions")}</p>
          )}
        </div>
      )}
      {missedBlocks.length > 0 && (
        <div className="deadline-map__detail">
          <h4>{t("deadlineMap.missed")}</h4>
          <ul className="deadline-map__sessions">
            {missedBlocks.map((block) => (
              <li key={block.session_id}>
                <span>
                  {tasks.find((task) => task.id === block.task_id)?.title ??
                    t("weeklySchedule.studySession")}{" "}
                  · {timeRange(block, timeZone)}
                </span>
                <button
                  type="button"
                  className="secondary"
                  disabled={disabled}
                  onClick={() => onSource({ block, recover: true })}
                >
                  {t("deadlineMap.recover")}
                </button>
              </li>
            ))}
          </ul>
        </div>
      )}
      {source && versionPath && (
        <SlotPicker
          key={JSON.stringify([
            versionPath,
            source.block.task_id,
            source.block.start,
            source.recover,
          ])}
          {...{
            versionPath,
            source,
            tasks,
            timeZone,
            disabled,
            onSaved,
            onSaving,
          }}
          onClose={() => onSource(null)}
        />
      )}
    </section>
  );
}

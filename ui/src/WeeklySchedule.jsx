/**
 * The week calendar: study blocks on a time-of-day grid, around busy times
 * and deadlines.
 *
 * The solver works in 30-minute blocks; back-to-back blocks of the same
 * assignment are merged so a two-hour session reads as one block. Each
 * assignment keeps its own colour. Busy times appear as muted, hatched
 * blocks and deadlines as a marker line, so the student can see why study
 * time landed where it did. Times are shown without a zone on every block;
 * the zone is named once above the grid.
 *
 * On phones (or whenever `compact` is set) the same data is shown one day at
 * a time as an agenda, with day buttons and swipe to move between days.
 *
 * Each day is a list item with a heading, and every block, busy time and
 * deadline is a list item with a full text description, so the calendar
 * reads sensibly without the visual grid.
 */
import { useEffect, useId, useRef, useState } from "react";
import {
  clock,
  checkInKey,
  clockRange,
  colorSlots,
  localDay,
  mergeSessions,
  shortTitle,
  zoneName,
} from "./plan.js";
import { dateTimeFormat } from "./i18n/format.js";
import { t, useI18n } from "./i18n/index.js";
import MoveSessionDialog from "./MoveSessionDialog.jsx";
import { overlapsPin, pinId, pinReasons } from "./planPins.js";
import WeekPlayhead from "./WeekPlayhead.jsx";
import { timeOfDay, zonedToIso } from "./time.js";
import useMediaQuery from "./useMediaQuery.js";
import "./WeeklySchedule.css";

const DAYS_PER_WEEK = 7;
const MINUTES_PER_DAY = 24 * 60;
const SLOT_MINUTES = 30;
const MINUTE_MS = 60000;
/** The grid always shows at least this span of the day. */
const DEFAULT_FIRST_HOUR = 8;
const DEFAULT_LAST_HOUR = 21;

// Formatters follow the current language, so they are looked up at call time
// (`dateTimeFormat` caches them per language).
const dayHeading = () =>
  dateTimeFormat({
    weekday: "short",
    month: "short",
    day: "numeric",
    timeZone: "UTC",
  });
const weekdayShort = () =>
  dateTimeFormat({ weekday: "short", timeZone: "UTC" });
const weekRange = () =>
  dateTimeFormat({
    month: "short",
    day: "numeric",
    year: "numeric",
    timeZone: "UTC",
  });

/** The seven calendar dates of week 0 or 1 of the window. */
function weekDays(startDate, week) {
  return Array.from({ length: DAYS_PER_WEEK }, (_, index) => {
    // UTC arithmetic advances a calendar date through months and clock changes.
    const date = new Date(`${startDate}T00:00:00Z`);
    date.setUTCDate(date.getUTCDate() + week * DAYS_PER_WEEK + index);
    return { date, key: date.toISOString().slice(0, 10) };
  });
}

/** Local midnight of `key` and of the following day, as epoch ms. */
function dayBounds(key, timeZone) {
  const start = Date.parse(zonedToIso(`${key}T00:00`, timeZone));
  const next = new Date(`${key}T00:00:00Z`);
  next.setUTCDate(next.getUTCDate() + 1);
  const end = Date.parse(
    zonedToIso(`${next.toISOString().slice(0, 10)}T00:00`, timeZone),
  );
  return { start, end };
}

function sessionKey(session) {
  return `${session.task_id}@${Date.parse(session.start)}`;
}

function overlapsMove(block, move) {
  const { current } = move;
  return (
    current.task_id === block.task_id &&
    Date.parse(current.start) < Date.parse(block.end) &&
    Date.parse(current.end) > Date.parse(block.start)
  );
}

/** Minutes after local midnight, clamped to the day. */
function minuteOfDay(ms, bounds) {
  const span = (bounds.end - bounds.start) / 60000 || MINUTES_PER_DAY;
  return Math.min(span, Math.max(0, (ms - bounds.start) / 60000));
}

/** "Tue, Dec 1, 1:00 PM" in a zone. */
function dayAndTime(iso, timeZone) {
  const at = new Date(iso);
  const day = dateTimeFormat({
    timeZone,
    weekday: "short",
    month: "short",
    day: "numeric",
  }).format(at);
  const time = clock(at, timeZone);
  return t("weeklySchedule.dayAndTime", { day, time });
}

/**
 * Lay out one week: what falls on each day, and the hours worth showing.
 */
function layout({ days, timeZone, blocks, busy, tasks, changes, awaiting }) {
  const movedFrom = new Map(
    (changes?.moved ?? []).map((m) => [sessionKey(m.current), m.previous]),
  );
  const added = new Set((changes?.added ?? []).map(sessionKey));
  let first = DEFAULT_FIRST_HOUR * 60;
  let last = DEFAULT_LAST_HOUR * 60;
  const columns = days.map((day) => {
    const bounds = dayBounds(day.key, timeZone);
    // Clocks change today: name the zone so repeated times stay distinct.
    const shift = bounds.end - bounds.start !== MINUTES_PER_DAY * 60000;
    const items = [];
    for (const block of blocks) {
      if (localDay(block.start, timeZone) !== day.key) continue;
      const moved = block.parts
        .map((p) => movedFrom.get(sessionKey(p)))
        .filter(Boolean);
      items.push({
        kind: "study",
        shift,
        block,
        from: minuteOfDay(Date.parse(block.start), bounds),
        to: minuteOfDay(Date.parse(block.end), bounds),
        moved,
        isNew: block.parts.some((p) => added.has(sessionKey(p))),
        waiting: awaiting?.has(checkInKey(block.task_id, block.start)) ?? false,
      });
    }
    for (const interval of busy ?? []) {
      const s = Date.parse(interval.start);
      const e = Date.parse(interval.end);
      if (!(s < bounds.end && e > bounds.start)) continue;
      items.push({
        kind: "busy",
        interval,
        from: minuteOfDay(s, bounds),
        to: minuteOfDay(e, bounds),
      });
    }
    for (const task of tasks ?? []) {
      const due = Date.parse(task.due);
      if (Number.isNaN(due) || due < bounds.start || due >= bounds.end)
        continue;
      const at = minuteOfDay(due, bounds);
      items.push({ kind: "due", task, from: at, to: at });
    }
    items.sort((a, b) => a.from - b.from || a.to - b.to);
    for (const item of items) {
      // A whole-day busy entry should not stretch the grid to midnight.
      if (item.kind === "busy" && item.to - item.from >= MINUTES_PER_DAY - 60)
        continue;
      first = Math.min(first, item.from);
      last = Math.max(last, item.to);
    }
    return { ...day, bounds, items };
  });
  return {
    columns,
    firstHour: Math.max(0, Math.floor(first / 60)),
    lastHour: Math.min(24, Math.ceil(last / 60)),
  };
}

/**
 * @param {object} props
 * @param {string} props.startDate First day of the 14-day window.
 * @param {string} props.timeZone IANA zone of the plan.
 * @param {object[]} props.tasks Assignments, for titles, colours and deadlines.
 * @param {object[]} props.sessions Validated sessions (UTC timestamps).
 * @param {object} [props.changes] Difference from the previous version.
 * @param {object[]} [props.replayMoves] Moved runs with solver explanations.
 * @param {string} [props.replayVersion] Plan version that owns those moves.
 * @param {object[]} [props.busy] Saved busy intervals `{source, start, end}`.
 * @param {Set<string>} [props.awaiting] `checkInKey`s of finished sessions
 *   still waiting for a check-in; each gets a gentle "How did it go?" link.
 * @param {boolean} [props.compact] Force the one-day agenda view.
 * @param {Date} [props.now] Current time for identifying future sessions.
 * @param {Function} [props.requestMove] Preview or confirm a move.
 * @param {boolean} [props.moveDisabled] Another planner request is active.
 * @param {Function} [props.onMoveSaved] Adopt the confirmed draft.
 */
export default function WeeklySchedule({
  startDate,
  timeZone,
  tasks,
  sessions,
  changes,
  replayMoves,
  replayVersion,
  busy = [],
  awaiting,
  compact,
  now,
  requestMove,
  moveDisabled,
  onMoveSaved,
  highlightedTask,
  initialDay,
  pins = [],
  pinConflicts,
  onPin,
  playheadTasks,
  checkIns = [],
}) {
  const { t } = useI18n();
  const [week, setWeek] = useState(() =>
    initialDay && weekDays(startDate, 1).some(({ key }) => key === initialDay)
      ? 1
      : 0,
  );
  const [projection, setProjection] = useState(null);
  const [selection, setSelection] = useState(null);
  const [replaySelection, setReplaySelection] = useState(null);
  const [replayDay, setReplayDay] = useState(null);
  const [movedDay, setMovedDay] = useState(null);
  const titleId = useId();
  const heading = useRef(null);
  const replayId = useId();
  const replayButton = useRef(null);
  const replayHeading = useRef(null);
  const narrow = useMediaQuery("(max-width: 700px)");
  const agenda = compact ?? narrow;
  const shownWeek = projection
    ? Number(weekDays(startDate, 1).some(({ key }) => key === projection.day))
    : week;
  const days = weekDays(startDate, shownWeek);
  const byTask = new Map((tasks ?? []).map((task) => [task.id, task]));
  const colors = colorSlots(tasks);
  const checkedKeys = new Set(
    checkIns.map(({ task_id, start }) => checkInKey(task_id, start)),
  );
  const blocks = mergeSessions(sessions);
  const isChecked = ({ task_id, start }) =>
    checkedKeys.has(checkInKey(task_id, start));
  const { columns, firstHour, lastHour } = layout({
    days,
    timeZone,
    blocks,
    busy,
    tasks,
    changes,
    awaiting,
  });
  for (const { items } of columns) {
    for (const item of items) {
      if (item.kind !== "study") continue;
      item.highlighted = item.block.task_id === highlightedTask;
      item.pin = pins.find((pin) => overlapsPin(item.block, pin));
      item.pinConflict =
        item.pin && pinReasons(item.pin, pinConflicts, timeZone).length > 0;
      item.onPin =
        onPin &&
        !moveDisabled &&
        !isChecked(item.block) &&
        (item.pin || Date.parse(item.block.start) >= now?.getTime()) &&
        (() => onPin(item.pin ?? item.block, !item.pin));
      if (item.pinConflict) {
        item.onPin = () => document.getElementById(pinId(item.pin))?.focus();
      }
      item.projected =
        projection &&
        !isChecked(item.block) &&
        Date.parse(item.block.start) >= now?.getTime() &&
        Date.parse(item.block.end) <= projection.cutoff;
    }
  }
  const empty = columns.every(
    (day) => !day.items.some((i) => i.kind === "study"),
  );
  const moves = replayMoves?.length ? replayMoves : (changes?.moved ?? []);
  const activeIndex =
    replaySelection?.version === replayVersion
      ? replaySelection?.index
      : undefined;
  const activeMove = moves[activeIndex];

  function openMove(index, focusHeading = false) {
    const day = localDay(moves[index].current.start, timeZone);
    const secondWeek = weekDays(startDate, 1);
    if (day >= startDate && day <= secondWeek.at(-1).key) {
      setProjection(null);
      setMovedDay(null);
      setWeek(day < secondWeek[0].key ? 0 : 1);
      setReplayDay((current) => ({ day, run: (current?.run ?? 0) + 1 }));
    }
    setReplaySelection((current) => ({
      version: replayVersion,
      index,
      run: (current?.run ?? 0) + 1,
    }));
    if (focusHeading)
      requestAnimationFrame(() => replayHeading.current?.focus());
  }

  function closeReplay() {
    setReplaySelection(null);
    replayButton.current?.focus();
  }

  const replay = moves.length
    ? {
        moves,
        activeIndex,
        run: replaySelection?.run,
        openMove,
        panelId: replayId,
      }
    : null;

  function canMove(block) {
    return Boolean(
      requestMove &&
      !moveDisabled &&
      !isChecked(block) &&
      Date.parse(block.start) >= now?.getTime() &&
      !pins.some((pin) => overlapsPin(block, pin)),
    );
  }

  function beginMove(block, target) {
    if (canMove(block)) setSelection({ block, target });
  }

  function showWeek(index) {
    setProjection(null);
    setMovedDay(null);
    setReplayDay(null);
    setWeek(index);
  }

  function finishMove(draft, target) {
    setProjection(null);
    const day = localDay(target, timeZone);
    setWeek(weekDays(startDate, 0).some(({ key }) => key === day) ? 0 : 1);
    setMovedDay({ day, version: draft.version_id });
    setSelection(null);
    onMoveSaved(draft);
    heading.current?.focus();
  }

  return (
    <section aria-labelledby={titleId} className="weekly-schedule">
      <div className="weekly-schedule__head">
        <h3 id={titleId} ref={heading} tabIndex={-1}>
          {t("weeklySchedule.title")}
        </h3>
        <div className="weekly-schedule__weeks">
          <button
            type="button"
            className="secondary icon"
            aria-label={t("weeklySchedule.previousWeek")}
            disabled={shownWeek === 0}
            onClick={() => showWeek(0)}
          >
            ‹
          </button>
          <span className="weekly-schedule__range">
            {weekRange().formatRange(days[0].date, days.at(-1).date)}
          </span>
          <button
            type="button"
            className="secondary icon"
            aria-label={t("weeklySchedule.nextWeek")}
            disabled={shownWeek === 1}
            onClick={() => showWeek(1)}
          >
            ›
          </button>
        </div>
      </div>
      <div className="weekly-schedule__toolbar">
        <p className="weekly-schedule__zone">
          {t("weeklySchedule.zone", { zone: zoneName(timeZone) })}
        </p>
        {moves.length > 0 && (
          <button
            type="button"
            className="secondary"
            ref={replayButton}
            aria-expanded={Boolean(activeMove)}
            aria-controls={replayId}
            onClick={() => (activeMove ? closeReplay() : openMove(0, true))}
          >
            {t("weeklySchedule.replay.open")}
          </button>
        )}
      </div>
      {moves.length > 0 && (
        <div id={replayId}>
          {activeMove && (
            <MoveReplay
              move={activeMove}
              index={activeIndex}
              count={moves.length}
              run={replaySelection.run}
              title={
                byTask.get(activeMove.current.task_id)?.title ??
                t("weeklySchedule.studySession")
              }
              color={colors.get(activeMove.current.task_id) ?? 0}
              timeZone={timeZone}
              headingRef={replayHeading}
              onSelect={openMove}
              onClose={closeReplay}
            />
          )}
        </div>
      )}
      {requestMove &&
        !agenda &&
        columns.some((day) =>
          day.items.some(
            (item) => item.kind === "study" && canMove(item.block),
          ),
        ) && (
          <p className="weekly-schedule__drag-hint">
            {t("weeklySchedule.move.dragHint")}
          </p>
        )}
      {playheadTasks && (
        <WeekPlayhead
          startDate={startDate}
          timeZone={timeZone}
          tasks={playheadTasks}
          sessions={blocks
            .filter((block) => !isChecked(block))
            .flatMap((block) => block.parts)}
          now={now}
          projection={projection}
          onScrub={setProjection}
        />
      )}
      {agenda ? (
        <Agenda
          key={`${shownWeek}:${projection?.day ?? movedDay?.version ?? ""}:${replayDay?.run ?? ""}`}
          initialDay={
            projection?.day ?? movedDay?.day ?? replayDay?.day ?? initialDay
          }
          columns={columns}
          timeZone={timeZone}
          byTask={byTask}
          colors={colors}
          canMove={canMove}
          onMove={beginMove}
          replay={replay}
        />
      ) : (
        <TimeGrid
          columns={columns}
          playheadDay={projection?.day}
          firstHour={firstHour}
          lastHour={lastHour}
          timeZone={timeZone}
          byTask={byTask}
          colors={colors}
          canMove={canMove}
          onMove={beginMove}
          replay={replay}
        />
      )}
      {empty && <p role="status">{t("weeklySchedule.empty")}</p>}
      <ChangeList changes={changes} byTask={byTask} timeZone={timeZone} />
      {selection && requestMove && (
        <MoveSessionDialog
          source={selection.block}
          initialTarget={selection.target}
          title={
            byTask.get(selection.block.task_id)?.title ??
            t("weeklySchedule.studySession")
          }
          startDate={startDate}
          timeZone={timeZone}
          request={requestMove}
          onCancel={() => setSelection(null)}
          onSaved={finishMove}
        />
      )}
    </section>
  );
}

function MoveReplay({
  move,
  index,
  count,
  run,
  title,
  color,
  timeZone,
  headingRef,
  onSelect,
  onClose,
}) {
  const { t } = useI18n();
  const before = useRef(null);
  const after = useRef(null);
  const reduceMotion = useMediaQuery("(prefers-reduced-motion: reduce)");
  const reason = move.reason ?? move.explanation;

  useEffect(() => {
    const card = after.current;
    if (reduceMotion || !card?.animate) return;
    const from = before.current.getBoundingClientRect();
    const to = card.getBoundingClientRect();
    const slide = card.animate(
      [
        {
          transform: `translate(${from.left - to.left}px, ${from.top - to.top}px)`,
          opacity: 0.75,
        },
        { transform: "translate(0, 0)", opacity: 1 },
      ],
      { duration: 600, easing: "cubic-bezier(0.2, 0.7, 0.25, 1)" },
    );
    return () => slide.cancel();
  }, [run, reduceMotion]);

  return (
    <section
      className="move-replay"
      aria-label={t("weeklySchedule.replay.title")}
    >
      <div className="move-replay__head">
        <h4 ref={headingRef} tabIndex={-1}>
          {t("weeklySchedule.replay.title")}
        </h4>
        <button
          className="secondary move-replay__close"
          type="button"
          onClick={onClose}
        >
          {t("weeklySchedule.replay.close")}
        </button>
      </div>
      <div aria-live="polite">
        <p className="move-replay__caption">
          <strong>{title}</strong>
          {count > 1 && (
            <span>
              {t("weeklySchedule.replay.count", {
                current: index + 1,
                total: count,
              })}
            </span>
          )}
        </p>
        <div className="move-replay__slots">
          <ReplaySlot
            label={t("weeklySchedule.replay.before")}
            session={move.previous}
            timeZone={timeZone}
            slotRef={before}
            color={color}
          />
          <ReplaySlot
            label={t("weeklySchedule.replay.after")}
            session={move.current}
            timeZone={timeZone}
            slotRef={after}
            color={color}
          />
        </div>
        {reason && <p className="move-replay__reason">{reason}</p>}
      </div>
      {(!reduceMotion || count > 1) && (
        <div className="actions">
          {count > 1 && (
            <button
              className="secondary"
              type="button"
              disabled={index === 0}
              onClick={() => onSelect(index - 1)}
            >
              {t("weeklySchedule.replay.previous")}
            </button>
          )}
          {!reduceMotion && (
            <button
              className="secondary"
              type="button"
              onClick={() => onSelect(index)}
            >
              {t("weeklySchedule.replay.again")}
            </button>
          )}
          {count > 1 && (
            <button
              className="secondary"
              type="button"
              disabled={index === count - 1}
              onClick={() => onSelect(index + 1)}
            >
              {t("weeklySchedule.replay.next")}
            </button>
          )}
        </div>
      )}
    </section>
  );
}

function ReplaySlot({ label, session, timeZone, slotRef, color }) {
  const date = localDay(session.start, timeZone);
  // Clocks change today: name the zone so repeated times stay distinct.
  const bounds = dayBounds(date, timeZone);
  const shift = bounds.end - bounds.start !== MINUTES_PER_DAY * 60000;
  return (
    <div className="move-replay__slot">
      <span>{label}</span>
      <div ref={slotRef} className="move-replay__card" data-color={color}>
        <time dateTime={date}>
          {dayHeading().format(new Date(`${date}T00:00:00Z`))}
        </time>
        <strong>
          {clockRange(session.start, session.end, timeZone, shift)}
        </strong>
      </div>
    </div>
  );
}

/** Label for an hour row: "9 AM" in English, "9:00" in Spanish. */
function hourLabel(hour) {
  return timeOfDay(`${hour}:00`);
}

/** Match the old and new time to the calendar's current day and hour scale. */
function gridTravel(move, columns, timeZone, firstHour, lastHour) {
  if (!move) return null;
  const placement = (session) => {
    const day = localDay(session.start, timeZone);
    const column = columns.findIndex(({ key }) => key === day);
    if (column < 0) return null;
    const bounds = dayBounds(day, timeZone);
    const from = minuteOfDay(Date.parse(session.start), bounds);
    const to = minuteOfDay(Date.parse(session.end), bounds);
    return from >= firstHour * 60 && to <= lastHour * 60
      ? { column, from, to }
      : null;
  };
  const from = placement(move.previous);
  const to = placement(move.current);
  return from && to ? { from, to } : null;
}

/** Seven day columns on a shared hour scale. */
function TimeGrid({
  columns,
  playheadDay,
  firstHour,
  lastHour,
  timeZone,
  byTask,
  colors,
  replay,
  canMove,
  onMove,
}) {
  const { t } = useI18n();
  const hours = Math.max(1, lastHour - firstHour);
  const span = hours * 60;
  const position = (from, to) => ({
    top: `${((from - firstHour * 60) / span) * 100}%`,
    height: `${(Math.max(to - from, 0) / span) * 100}%`,
  });
  const move = replay?.moves[replay.activeIndex];
  const travel = gridTravel(move, columns, timeZone, firstHour, lastHour);

  const dragged = useRef(null);
  const [hover, setHover] = useState(null);

  function dragStart(event, item) {
    const { top, height } = event.currentTarget.getBoundingClientRect();
    const offset = ((event.clientY - top) / height) * (item.to - item.from);
    dragged.current = { block: item.block, offset };
    event.dataTransfer.effectAllowed = "move";
    event.dataTransfer.setData("text/plain", "");
  }

  function dragEnd() {
    dragged.current = null;
    setHover(null);
  }

  function dropSlot(event, day) {
    if (!dragged.current) return null;
    const { top, height } = event.currentTarget.getBoundingClientRect();
    const minutes = firstHour * 60 + ((event.clientY - top) / height) * span;
    const nearest =
      Math.round((minutes - dragged.current.offset) / SLOT_MINUTES) *
      SLOT_MINUTES;
    const last = Math.min(
      lastHour * 60,
      (day.bounds.end - day.bounds.start) / MINUTE_MS,
    );
    const minute = Math.min(
      last - SLOT_MINUTES,
      Math.max(firstHour * 60, nearest),
    );
    const { block } = dragged.current;
    const duration =
      (Date.parse(block.end) - Date.parse(block.start)) / MINUTE_MS;
    return {
      minute,
      instant: day.bounds.start + minute * MINUTE_MS,
      end: Math.min(last, minute + duration),
    };
  }

  function dragOver(event, day) {
    const slot = dropSlot(event, day);
    if (!slot) return;
    event.preventDefault();
    event.dataTransfer.dropEffect = "move";
    setHover((current) =>
      current?.day === day.key && current.minute === slot.minute
        ? current
        : { ...slot, day: day.key },
    );
  }

  function drop(event, day) {
    const slot = dropSlot(event, day);
    if (!slot) return;
    event.preventDefault();
    const { block } = dragged.current;
    dragEnd();
    if (slot.instant !== Date.parse(block.start))
      onMove(block, new Date(slot.instant).toISOString());
  }

  return (
    <div
      className="weekly-schedule__scroll"
      role="region"
      aria-label={t("weeklySchedule.calendar")}
      // A scrollable region must be reachable by keyboard to scroll it.
      tabIndex={0}
      style={{ "--hours": hours }}
    >
      <div className="time-grid">
        <ol className="time-grid__hours" aria-hidden="true">
          {Array.from({ length: hours }, (_, i) => (
            <li key={i}>{hourLabel(firstHour + i)}</li>
          ))}
        </ol>
        <ol className="time-grid__days">
          {columns.map((day, index) => (
            <li
              key={day.key}
              className="time-grid__day"
              data-playhead={playheadDay === day.key}
            >
              <h4>
                <time dateTime={day.key}>
                  <span className="visually-hidden">
                    {dayHeading().format(day.date)}
                  </span>
                  <span className="weekday" aria-hidden="true">
                    {weekdayShort().format(day.date)}
                  </span>
                  <span className="date" aria-hidden="true">
                    {day.date.getUTCDate()}
                  </span>
                </time>
              </h4>
              {/* The Move session button and date/time fields provide keyboard access. */}
              {/* eslint-disable-next-line jsx-a11y-x/no-noninteractive-element-interactions */}
              <ol
                className="time-grid__column"
                onDragOver={(event) => dragOver(event, day)}
                onDragLeave={(event) => {
                  if (!event.currentTarget.contains(event.relatedTarget))
                    setHover((current) =>
                      current?.day === day.key ? null : current,
                    );
                }}
                onDrop={(event) => drop(event, day)}
              >
                {day.items.map((item, i) => (
                  <GridItem
                    key={i}
                    item={item}
                    style={position(item.from, item.to)}
                    timeZone={timeZone}
                    byTask={byTask}
                    colors={colors}
                    canMove={canMove}
                    onMove={onMove}
                    onDragStart={(event) => dragStart(event, item)}
                    onDragEnd={dragEnd}
                    replay={replay}
                  />
                ))}
                {travel?.to.column === index && (
                  <li
                    key={`replay-${replay.run}`}
                    className="grid-block grid-replay-flight"
                    aria-hidden="true"
                    data-color={colors.get(move.current.task_id) ?? 0}
                    style={{
                      ...position(travel.to.from, travel.to.to),
                      "--replay-columns": travel.from.column - travel.to.column,
                      "--replay-hours":
                        (travel.from.from - travel.to.from) / 60,
                    }}
                  >
                    {shortTitle(
                      byTask.get(move.current.task_id)?.title ??
                        t("weeklySchedule.studySession"),
                    )}
                  </li>
                )}
                {hover?.day === day.key && (
                  <li
                    aria-hidden="true"
                    className="time-grid__drop-slot"
                    style={position(hover.minute, hover.end)}
                  >
                    {clock(new Date(hover.instant), timeZone)}
                  </li>
                )}
              </ol>
            </li>
          ))}
        </ol>
      </div>
    </div>
  );
}

/** One block, busy time or deadline, positioned on the grid. */
function GridItem({
  item,
  style,
  timeZone,
  byTask,
  colors,
  replay,
  canMove,
  onMove,
  onDragStart,
  onDragEnd,
}) {
  const { t, tRich } = useI18n();
  if (item.kind === "busy") {
    const { start, end } = item.interval;
    return (
      <li className="grid-busy" style={style}>
        <span aria-hidden="true">{t("weeklySchedule.busy")}</span>
        <span className="visually-hidden">
          {t("weeklySchedule.busyAt", {
            range: clockRange(start, end, timeZone),
          })}
        </span>
      </li>
    );
  }
  if (item.kind === "due") {
    const { task } = item;
    return (
      <li
        className={`grid-due${parseFloat(style.top) > 90 ? " above" : ""}`}
        style={{ top: style.top }}
        data-color={colors.get(task.id) ?? 0}
      >
        <span className="due-label">
          {tRich("weeklySchedule.dueAt", {
            title:
              shortTitle(task.title) === task.title ? (
                task.title
              ) : (
                <>
                  <span className="visually-hidden">{task.title}</span>
                  <span aria-hidden="true">{shortTitle(task.title)}</span>
                </>
              ),
            time: clock(task.due, timeZone),
          })}
        </span>
      </li>
    );
  }
  return (
    <StudyBlock
      item={item}
      style={style}
      timeZone={timeZone}
      task={byTask.get(item.block.task_id)}
      color={colors.get(item.block.task_id) ?? 0}
      onMove={canMove(item.block) ? onMove : undefined}
      onDragStart={onDragStart}
      onDragEnd={onDragEnd}
      replay={replay}
    />
  );
}

function StudyBlock({
  item,
  style,
  timeZone,
  task,
  color,
  replay,
  asRow = false,
  onMove,
  onDragStart,
  onDragEnd,
}) {
  const { t } = useI18n();
  const { block, moved, isNew, waiting } = item;
  const title = task?.title ?? t("weeklySchedule.studySession");
  const short = shortTitle(title);
  const time = clockRange(block.start, block.end, timeZone, item.shift);
  const minutes = (Date.parse(block.end) - Date.parse(block.start)) / 60000;
  const when = moved.length ? dayAndTime(moved[0].start, timeZone) : "";
  const movedText =
    moved.length > 1
      ? t("weeklySchedule.movedFromMore", { when, count: moved.length - 1 })
      : moved.length
        ? t("weeklySchedule.movedFrom", { when })
        : "";
  let className = asRow ? "agenda-block" : "grid-block";
  const draggable = Boolean(onMove && !asRow);
  const pinAction = item.pinConflict
    ? "inspectPin"
    : item.pin
      ? "unpin"
      : "pin";
  if (onMove) className += " can-move";
  if (item.highlighted) className += " assignment-highlight";
  if (item.projected) className += " projection-complete";
  if (item.pin) className += " study-pin";
  if (item.pinConflict) className += " study-pin-conflict";
  if (item.onPin) className += " has-pin-action";
  if (minutes <= 30 && !asRow) className += " short";
  if (moved.length) className += " moved";
  else if (isNew) className += " added";
  const activeMove = replay?.moves[replay.activeIndex];
  const selected = Boolean(activeMove && overlapsMove(block, activeMove));
  const moveIndex = moved.length
    ? (replay?.moves.findIndex((move) => overlapsMove(block, move)) ?? -1)
    : -1;
  if (selected) className += " replay-selected";
  return (
    // Keyboard and touch users get the Move session button inside the block.
    // eslint-disable-next-line jsx-a11y-x/no-noninteractive-element-interactions
    <li
      className={className}
      style={style}
      data-color={color}
      draggable={draggable}
      onDragStart={draggable ? onDragStart : undefined}
      onDragEnd={draggable ? onDragEnd : undefined}
      title={`${title}\n${time}${movedText ? `\n${movedText}` : ""}`}
    >
      <strong className="block-title">
        {short === title ? (
          title
        ) : (
          <>
            <span aria-hidden="true">{short}</span>
            <span className="visually-hidden">{title}</span>
          </>
        )}
      </strong>
      <span className="block-time">{time}</span>
      {task?.course && asRow && <small>{task.course}</small>}
      {item.onPin && (
        <button
          type="button"
          className="secondary block-pin"
          aria-pressed={item.pinConflict ? undefined : Boolean(item.pin)}
          aria-label={t(`weekControls.${pinAction}Label`, { title, time })}
          onClick={item.onPin}
        >
          {asRow ? (
            t(`weekControls.${pinAction}`)
          ) : (
            <span aria-hidden="true">
              {item.pinConflict ? "!" : item.pin ? "◆" : "◇"}
            </span>
          )}
        </button>
      )}
      {onMove && (
        <button
          type="button"
          className="secondary block-move"
          aria-label={t("weeklySchedule.move.label", { title, time })}
          title={t("weeklySchedule.move.title")}
          onClick={() => onMove(block)}
        >
          {asRow ? (
            t("weeklySchedule.move.title")
          ) : (
            <span aria-hidden="true">↔</span>
          )}
        </button>
      )}
      {waiting && (
        <a className="tag tag--ask" href="#session-checkins">
          {t("weeklySchedule.howDidItGo")}
        </a>
      )}
      {isNew && !moved.length && (
        <span className="tag">{t("weeklySchedule.new")}</span>
      )}
      {moved.length > 0 && (
        <>
          <span className="tag" aria-hidden="true">
            {t("weeklySchedule.moved")}
          </span>
          <span className="visually-hidden">{movedText}</span>
        </>
      )}
      {moveIndex >= 0 && (
        <button
          className="block-replay"
          type="button"
          aria-label={t("weeklySchedule.replay.inspect", { title })}
          aria-expanded={selected}
          aria-controls={replay.panelId}
          onClick={() =>
            replay.openMove(selected ? replay.activeIndex : moveIndex, true)
          }
        />
      )}
    </li>
  );
}

/** One day at a time, for small screens. */
function Agenda({
  columns,
  timeZone,
  byTask,
  colors,
  initialDay,
  canMove,
  onMove,
  replay,
}) {
  const { t, tRich } = useI18n();
  const firstBusy = columns.findIndex((d) =>
    d.items.some((i) => i.kind === "study"),
  );
  const initialIndex = columns.findIndex((day) => day.key === initialDay);
  const [index, setIndex] = useState(
    initialIndex >= 0 ? initialIndex : Math.max(0, firstBusy),
  );
  const touch = useRef(null);
  const day = columns[index];
  const move = (step) =>
    setIndex(Math.min(columns.length - 1, Math.max(0, index + step)));
  return (
    <div
      className="agenda"
      onTouchStart={(e) => {
        touch.current = e.touches[0]?.clientX ?? null;
      }}
      onTouchEnd={(e) => {
        const start = touch.current;
        const end = e.changedTouches[0]?.clientX;
        touch.current = null;
        if (start == null || end == null || Math.abs(end - start) < 50) return;
        move(end < start ? 1 : -1);
      }}
    >
      <div
        className="agenda__days"
        role="group"
        aria-label={t("weeklySchedule.chooseDay")}
      >
        {columns.map((d, i) => (
          <button
            type="button"
            key={d.key}
            aria-pressed={i === index}
            className={
              d.items.some((x) => x.kind === "study") ? "has-work" : ""
            }
            onClick={() => setIndex(i)}
          >
            <span>{weekdayShort().format(d.date)}</span>
            <strong>{d.date.getUTCDate()}</strong>
          </button>
        ))}
      </div>
      <h4 className="agenda__title">
        <time dateTime={day.key}>{dayHeading().format(day.date)}</time>
      </h4>
      {day.items.length === 0 ? (
        <p className="hint">{t("weeklySchedule.freeDay")}</p>
      ) : (
        <ol className="agenda__list">
          {day.items.map((item, i) =>
            item.kind === "study" ? (
              <StudyBlock
                key={i}
                item={item}
                timeZone={timeZone}
                task={byTask.get(item.block.task_id)}
                color={colors.get(item.block.task_id) ?? 0}
                onMove={canMove(item.block) ? onMove : undefined}
                replay={replay}
                asRow
              />
            ) : item.kind === "busy" ? (
              <li key={i} className="agenda-busy">
                <span className="block-time">
                  {clockRange(item.interval.start, item.interval.end, timeZone)}
                </span>
                <span>{t("weeklySchedule.busy")}</span>
              </li>
            ) : (
              <li
                key={i}
                className="agenda-due"
                data-color={colors.get(item.task.id) ?? 0}
              >
                <span className="block-time">
                  {clock(item.task.due, timeZone)}
                </span>
                <span>
                  {tRich("weeklySchedule.due", {
                    title: shortTitle(item.task.title),
                  })}
                </span>
              </li>
            ),
          )}
        </ol>
      )}
      <div className="agenda__nav">
        <button
          type="button"
          className="secondary"
          disabled={index === 0}
          onClick={() => move(-1)}
        >
          {t("weeklySchedule.previousDay")}
        </button>
        <button
          type="button"
          className="secondary"
          disabled={index === columns.length - 1}
          onClick={() => move(1)}
        >
          {t("weeklySchedule.nextDay")}
        </button>
      </div>
    </div>
  );
}

/**
 * List the blocks a replan added and removed, in words.
 *
 * Removed blocks are no longer in the calendar, so this is the only place the
 * student can see what was taken out. Moved blocks are marked on the block.
 */
function ChangeList({ changes, byTask, timeZone }) {
  const { t } = useI18n();
  // Each row is [kind, session]; `kind` is also the catalog key suffix.
  const rows = [
    ...(changes?.removed ?? []).map((session) => ["removed", session]),
    ...(changes?.added ?? []).map((session) => ["added", session]),
  ];
  if (!rows.length) return null;
  return (
    <details className="weekly-schedule__changes">
      <summary>{t("weeklySchedule.changes")}</summary>
      <ul>
        {rows.map(([kind, session]) => (
          <li key={`${kind}:${sessionKey(session)}`}>
            <strong>{t(`weeklySchedule.${kind}`)}</strong>{" "}
            {byTask.get(session.task_id)?.title ??
              t("weeklySchedule.studySession")}
            ,{" "}
            <time dateTime={session.start}>
              {dayAndTime(session.start, timeZone)}
            </time>
          </li>
        ))}
      </ul>
    </details>
  );
}

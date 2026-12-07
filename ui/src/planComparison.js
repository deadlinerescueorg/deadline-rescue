import { mergeSessions } from "./plan.js";
import { WINDOW_DAYS, zonedToIso } from "./time.js";

export const DAYS_PER_WEEK = 7;
const MINUTE_MS = 60_000;

function blockKey({ task_id, start }) {
  return `${task_id}@${Date.parse(start)}`;
}

function adjacent(first, second) {
  return (
    first.task_id === second.task_id &&
    Date.parse(first.end) === Date.parse(second.start)
  );
}

/** Group the solver's half-hour moves when both sides form the same run. */
export function mergeMoves(moves) {
  const groups = [];
  for (const { previous, current } of [...moves].sort(
    (first, second) =>
      Date.parse(first.previous.start) - Date.parse(second.previous.start),
  )) {
    const last = groups.at(-1);
    if (
      last &&
      adjacent(last.before, previous) &&
      adjacent(last.after, current)
    ) {
      last.before.end = previous.end;
      last.after.end = current.end;
    } else {
      groups.push({
        kind: "moved",
        before: { ...previous },
        after: { ...current },
      });
    }
  }
  return groups;
}

function planDays(startDate, timeZone) {
  const date = new Date(`${startDate}T00:00:00Z`);
  const dates = Array.from({ length: WINDOW_DAYS + 1 }, () => {
    const key = date.toISOString().slice(0, 10);
    date.setUTCDate(date.getUTCDate() + 1);
    return key;
  });
  const midnights = dates.map((day) =>
    Date.parse(zonedToIso(`${day}T00:00`, timeZone)),
  );
  return dates.slice(0, -1).map((day, index) => ({
    day,
    start: midnights[index],
    end: midnights[index + 1],
  }));
}

function dayWork(days, sessions, changes, side, changedSlots) {
  const unchanged = mergeSessions(
    sessions.filter((session) => !changedSlots.has(blockKey(session))),
  );
  const blocks = [
    ...unchanged.map((block) => ({ block, change: null })),
    ...changes
      .filter((change) => change[side])
      .map((change) => ({ block: change[side], change })),
  ];
  return days.map(({ day, start, end }) => {
    const parts = blocks
      .map(({ block, change }) => ({
        change,
        taskId: block.task_id,
        start: Math.max(start, Date.parse(block.start)),
        end: Math.min(end, Date.parse(block.end)),
      }))
      .filter((part) => part.end > part.start)
      .sort((a, b) => a.start - b.start);
    return {
      day,
      parts,
      minutes: parts.reduce(
        (sum, part) => sum + (part.end - part.start) / MINUTE_MS,
        0,
      ),
    };
  });
}

function workByTask(sessions) {
  const work = new Map();
  for (const session of sessions) {
    const end = Date.parse(session.end);
    const minutes = (end - Date.parse(session.start)) / MINUTE_MS;
    const prior = work.get(session.task_id) ?? { end: 0, minutes: 0 };
    work.set(session.task_id, {
      end: Math.max(prior.end, end),
      minutes: prior.minutes + minutes,
    });
  }
  return work;
}

/** Compare deadline buffers only when both plans cover the remaining work. */
function deadlineChanges(tasks, before, after, days) {
  const currentWork = workByTask(before);
  const proposedWork = workByTask(after);
  return tasks
    .flatMap(({ id, title, due, minutes }) => {
      const current = currentWork.get(id);
      const preview = proposedWork.get(id);
      const deadline = Date.parse(due);
      if (
        !current ||
        !preview ||
        !Number.isFinite(deadline) ||
        minutes <= 0 ||
        !Number.isFinite(minutes) ||
        deadline < days[0].start ||
        deadline > days.at(-1).end ||
        current.minutes < minutes ||
        preview.minutes < minutes ||
        preview.end <= current.end ||
        preview.end > deadline
      )
        return [];
      return [
        {
          id,
          title,
          before: Math.floor((deadline - current.end) / MINUTE_MS),
          after: Math.floor((deadline - preview.end) / MINUTE_MS),
        },
      ];
    })
    .sort((a, b) => a.after - b.after);
}

/** Keep both sides on the same local days and link each changed study block. */
export function comparePlans(result, startDate, timeZone, tasks) {
  const { moved = [], added = [], removed = [] } = result.changes ?? {};
  const before = result.baseline_sessions ?? [];
  const after = result.sessions ?? [];
  const changes = [
    ...mergeMoves(moved),
    ...mergeSessions(removed).map((block) => ({
      kind: "removed",
      before: block,
    })),
    ...mergeSessions(added).map((block) => ({ kind: "added", after: block })),
  ].map((change) => ({
    ...change,
    id: [
      change.kind,
      change.before && blockKey(change.before),
      change.after && blockKey(change.after),
    ].join(":"),
  }));
  const days = planDays(startDate, timeZone);
  const beforeKeys = new Set(
    [...removed, ...moved.map(({ previous }) => previous)].map(blockKey),
  );
  const afterKeys = new Set(
    [...added, ...moved.map(({ current }) => current)].map(blockKey),
  );
  return {
    before: dayWork(days, before, changes, "before", beforeKeys),
    after: dayWork(days, after, changes, "after", afterKeys),
    deadlines: deadlineChanges(tasks, before, after, days),
    changes,
  };
}

import { localDay } from "./plan.js";

export const PINS = "/api/scheduling/pins";

export function overlapsPin(block, pin) {
  return (
    block.task_id === pin.task_id &&
    Date.parse(block.start) < Date.parse(pin.end) &&
    Date.parse(pin.start) < Date.parse(block.end)
  );
}

export function pinId(pin) {
  return `pinned-${pin.task_id}-${Date.parse(pin.start)}`;
}

export function pinReasons(pin, conflicts, timeZone) {
  const firstDay = localDay(pin.start, timeZone);
  const lastDay = localDay(new Date(Date.parse(pin.end) - 1), timeZone);
  return [
    ...new Set(
      (conflicts?.violations ?? [])
        .filter((issue) =>
          issue.session
            ? overlapsPin(pin, issue.session)
            : issue.task_id === pin.task_id ||
              issue.prerequisite_id === pin.task_id ||
              (issue.day >= firstDay && issue.day <= lastDay),
        )
        .map((issue) => issue.code),
    ),
  ];
}

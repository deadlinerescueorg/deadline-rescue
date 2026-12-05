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
  const day = localDay(pin.start, timeZone);
  return [
    ...new Set(
      (conflicts?.violations ?? [])
        .filter((issue) => issue.task_id === pin.task_id || issue.day === day)
        .map((issue) => issue.code),
    ),
  ];
}

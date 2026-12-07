import { mergeSessions } from "./plan.js";
import { zonedToIso } from "./time.js";

const DAYS = 7;
const DAY_MS = 86_400_000;
const SESSION_COLORS = [
  "#9cf5c8",
  "#9cd8ff",
  "#dac8ff",
  "#ffd68f",
  "#ffb5b0",
  "#92f3eb",
];

export const VISUAL_WIDTH = 440;
export const VISUAL_HEIGHT = 200;
export const INTRO_MS = 950;

/** Split merged sessions at local midnight so the chart and day details agree. */
export function studyWeek(sessions, colors, startDay, timeZone) {
  const firstDay = Date.parse(`${startDay}T00:00:00Z`);
  const dates = Array.from(
    { length: DAYS + 1 },
    (_, offset) => new Date(firstDay + offset * DAY_MS),
  );
  const days = dates.slice(0, DAYS).map((date) => ({
    date,
    key: date.toISOString().slice(0, 10),
    totals: new Map(),
    blocks: [],
  }));
  if (sessions?.length) {
    const boundaries = dates.map((date) =>
      Date.parse(
        zonedToIso(`${date.toISOString().slice(0, 10)}T00:00`, timeZone),
      ),
    );
    for (const session of mergeSessions(sessions)) {
      const start = Date.parse(session.start);
      const end = Date.parse(session.end);
      const color = colors.get(session.task_id) ?? 0;
      for (const [day, { totals, blocks }] of days.entries()) {
        // A clock-change day repeats or skips an hour: HeroVisual names the zone.
        const shift = boundaries[day + 1] - boundaries[day] !== DAY_MS;
        const from = Math.max(start, boundaries[day]);
        const to = Math.min(end, boundaries[day + 1]);
        if (to > from) {
          totals.set(color, (totals.get(color) ?? 0) + (to - from) / 60_000);
          blocks.push({ taskId: session.task_id, from, to, color, shift });
        }
      }
    }
  }
  return days.map(({ date, key, totals, blocks }) => ({
    date,
    key,
    blocks,
    segments: Array.from(totals, ([color, minutes]) => ({ color, minutes })),
  }));
}

function line(ctx, x1, y1, x2, y2) {
  ctx.beginPath();
  ctx.moveTo(x1, y1);
  ctx.lineTo(x2, y2);
  ctx.stroke();
}

function dot(ctx, x, y, radius) {
  ctx.beginPath();
  ctx.arc(x, y, radius, 0, Math.PI * 2);
  ctx.fill();
}

function roundRect(ctx, x, y, width, height, radius) {
  ctx.beginPath();
  ctx.roundRect(x, y, width, height, radius);
}

/** The banner shows one column per day. A blank week has an unfilled grid. */
export function paintWeek(ctx, week, ink, elapsed, pointer) {
  const width = VISUAL_WIDTH;
  const height = VISUAL_HEIGHT;
  const total = Math.max(
    ...week.map(({ segments }) =>
      segments.reduce((sum, item) => sum + item.minutes, 0),
    ),
  );
  const progress = Math.min(elapsed / INTRO_MS, 1);
  const left = 34;
  const top = 28;
  const plotWidth = 372;
  const baseline = 163;
  const step = plotWidth / DAYS;
  const spotlightX = width / 2 + (pointer.x * width) / 2;
  const spotlightY = height / 2 + (pointer.y * height) / 2;
  const focus = Math.floor((spotlightX - left) / step);

  ctx.clearRect(0, 0, width, height);
  ctx.save();
  ctx.translate(width / 2 + pointer.x * 5, height / 2 + pointer.y * 4);
  ctx.rotate(-0.075 + pointer.x * 0.045);
  ctx.translate(-width / 2, -height / 2);
  ctx.strokeStyle = ink;
  ctx.fillStyle = ink;

  // Three fine layers give the plot depth without hiding the banner behind it.
  for (let depth = 2; depth >= 0; depth -= 1) {
    ctx.globalAlpha = depth === 0 ? 0.48 : 0.15 - depth * 0.035;
    roundRect(ctx, left + depth * 5, top + depth * 6, plotWidth, 151, 12);
    ctx.stroke();
  }
  const glow = ctx.createRadialGradient(
    spotlightX,
    spotlightY,
    0,
    spotlightX,
    spotlightY,
    112,
  );
  glow.addColorStop(0, ink);
  glow.addColorStop(1, "transparent");
  ctx.globalAlpha = 0.12 + pointer.strength * 0.17;
  ctx.fillStyle = glow;
  roundRect(ctx, left, top, plotWidth, 151, 12);
  ctx.fill();

  ctx.globalAlpha = 0.16;
  for (let y = 55; y <= 163; y += 27) line(ctx, left, y, left + plotWidth, y);
  for (let day = 1; day < DAYS; day += 1) {
    const x = left + day * step;
    line(ctx, x, top, x, baseline);
  }

  for (const [day, { segments }] of week.entries()) {
    const x = left + (day + 0.5) * step;
    const highlighted = day === focus ? pointer.strength : 0;
    const rise =
      1 - (1 - Math.max(0, Math.min((elapsed - day * 40) / 710, 1))) ** 3;
    ctx.fillStyle = ink;
    ctx.globalAlpha = 0.28 + highlighted * 0.65;
    dot(ctx, x, baseline + 8, 1.8 + highlighted);
    let y = baseline - 4;
    for (const segment of segments) {
      const segmentHeight = Math.max(
        0,
        (segment.minutes / total) * 102 * rise - 2,
      );
      if (segmentHeight < 1) continue;
      const color = SESSION_COLORS[segment.color];
      ctx.globalAlpha = 0.78 + highlighted * 0.22;
      ctx.fillStyle = color;
      ctx.shadowColor = color;
      ctx.shadowBlur = 8 + highlighted * 12;
      y -= segmentHeight;
      roundRect(ctx, x - 14, y, 28, segmentHeight, 3);
      ctx.fill();
      ctx.shadowBlur = 0;
      y -= 2;
    }
  }

  if (!total) {
    // An empty grid gets a trace through it instead of made-up study sessions.
    const trace = ctx.createLinearGradient(left, 0, left + plotWidth, 0);
    trace.addColorStop(0, "transparent");
    trace.addColorStop(0.62, ink);
    trace.addColorStop(1, "transparent");
    ctx.globalAlpha = progress * 0.82;
    ctx.strokeStyle = trace;
    ctx.lineWidth = 1.5;
    ctx.beginPath();
    ctx.moveTo(left, 135);
    ctx.bezierCurveTo(139, 135, 124, 79, 211, 100);
    ctx.bezierCurveTo(270, 115, 309, 55, left + plotWidth, 57);
    ctx.stroke();
    ctx.fillStyle = ink;
    ctx.shadowColor = ink;
    ctx.shadowBlur = 13;
    dot(ctx, 211, 100, 3.2);
  }

  ctx.restore();
}

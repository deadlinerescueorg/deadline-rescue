import { useEffect, useId, useMemo, useRef, useState } from "react";
import { dateTimeFormat } from "./i18n/format.js";
import { useI18n } from "./i18n/index.js";
import { cleanTitle, clockRange, colorSlots } from "./plan.js";
import {
  INTRO_MS,
  VISUAL_HEIGHT,
  VISUAL_WIDTH,
  paintWeek,
  studyWeek,
} from "./heroVisual.js";
import useMediaQuery from "./useMediaQuery.js";

const REST = { x: 0, y: 0, strength: 0 };

export default function HeroVisual({ sessions, tasks, startDay, timeZone }) {
  const { t } = useI18n();
  const ref = useRef(null);
  const detailsId = useId();
  const [selectedDay, setSelectedDay] = useState(null);
  const reducedMotion = useMediaQuery("(prefers-reduced-motion: reduce)");
  const week = useMemo(
    () => studyWeek(sessions, colorSlots(tasks), startDay, timeZone),
    [sessions, tasks, startDay, timeZone],
  );
  const canExplore = Boolean(sessions?.length);
  const selected = canExplore && week.find((day) => day.key === selectedDay);
  const shortDay = dateTimeFormat({ weekday: "short", timeZone: "UTC" });
  const longDay = dateTimeFormat({
    weekday: "long",
    month: "long",
    day: "numeric",
    timeZone: "UTC",
  });

  useEffect(() => {
    const canvas = ref.current;
    if (!canvas || typeof ResizeObserver === "undefined") return;
    const context = canvas.getContext("2d");
    if (!context) return;
    const plot = canvas.parentElement;

    let frame = 0;
    let visible = false;
    let ink;
    let target = REST;
    let pointer = REST;
    const start = performance.now();

    function queueDraw() {
      if (!frame && visible) frame = requestAnimationFrame(draw);
    }

    function draw(now) {
      frame = 0;
      if (!visible) return;

      const elapsed = reducedMotion ? INTRO_MS : Math.max(0, now - start);
      const moving =
        Math.abs(target.x - pointer.x) +
          Math.abs(target.y - pointer.y) +
          Math.abs(target.strength - pointer.strength) >
        0.015;
      pointer = moving
        ? {
            x: pointer.x + (target.x - pointer.x) * 0.18,
            y: pointer.y + (target.y - pointer.y) * 0.18,
            strength:
              pointer.strength + (target.strength - pointer.strength) * 0.18,
          }
        : target;

      paintWeek(context, week, ink, elapsed, pointer);
      if (moving || elapsed < INTRO_MS) queueDraw();
    }

    function restyle() {
      ink = getComputedStyle(canvas).color;
      queueDraw();
    }

    function resize() {
      const { width, height } = canvas.getBoundingClientRect();
      visible = width > 0 && height > 0;
      if (!visible) return;

      const density = Math.min(window.devicePixelRatio || 1, 2);
      canvas.width = Math.round(width * density);
      canvas.height = Math.round(height * density);
      context.setTransform(
        canvas.width / VISUAL_WIDTH,
        0,
        0,
        canvas.height / VISUAL_HEIGHT,
        0,
        0,
      );
      restyle();
    }

    function move(event) {
      if (reducedMotion || event.pointerType === "touch") return;
      const rect = canvas.getBoundingClientRect();
      if (!rect.width || !rect.height) return;
      target = {
        x: (2 * (event.clientX - rect.left)) / rect.width - 1,
        y: (2 * (event.clientY - rect.top)) / rect.height - 1,
        strength: 1,
      };
      queueDraw();
    }

    function leave() {
      target = REST;
      queueDraw();
    }

    const size = new ResizeObserver(resize);
    size.observe(canvas);
    const theme = new MutationObserver(restyle);
    theme.observe(document.documentElement, {
      attributes: true,
      attributeFilter: ["data-theme", "data-palette"],
    });
    const systemTheme = window.matchMedia("(prefers-color-scheme: dark)");
    systemTheme.addEventListener("change", restyle);
    plot.addEventListener("pointermove", move);
    plot.addEventListener("pointerleave", leave);
    resize();

    return () => {
      cancelAnimationFrame(frame);
      size.disconnect();
      theme.disconnect();
      systemTheme.removeEventListener("change", restyle);
      plot.removeEventListener("pointermove", move);
      plot.removeEventListener("pointerleave", leave);
    };
  }, [reducedMotion, week]);

  return (
    <div className="hero-visual">
      <div className="hero-visual__plot">
        <canvas
          aria-hidden="true"
          ref={ref}
          width={VISUAL_WIDTH}
          height={VISUAL_HEIGHT}
        />
        {canExplore && (
          <div
            className="hero-visual__days"
            role="group"
            aria-label={t("hero.exploreDays")}
          >
            {week.map(({ date, key }) => (
              <button
                key={key}
                type="button"
                aria-label={longDay.format(date)}
                aria-expanded={selectedDay === key}
                aria-controls={detailsId}
                onClick={() => setSelectedDay(selectedDay === key ? null : key)}
                onKeyDown={(event) => {
                  if (event.key === "Escape") setSelectedDay(null);
                }}
              >
                <span>{shortDay.format(date)}</span>
              </button>
            ))}
          </div>
        )}
      </div>
      <div id={detailsId} aria-live="polite">
        {selected && (
          <section
            className="hero-visual__details"
            aria-label={longDay.format(selected.date)}
          >
            <h2>{longDay.format(selected.date)}</h2>
            {selected.blocks.length ? (
              <ul>
                {selected.blocks.map(({ taskId, from, to, color, shift }) => (
                  <li key={`${taskId}-${from}`} data-color={color}>
                    <span>
                      {cleanTitle(
                        tasks.find((task) => task.id === taskId)?.title,
                      ) || t("hero.studySession")}
                    </span>
                    <span>
                      {clockRange(
                        new Date(from),
                        new Date(to),
                        timeZone,
                        shift,
                      )}
                    </span>
                  </li>
                ))}
              </ul>
            ) : (
              <p>{t("weeklySchedule.freeDay")}</p>
            )}
          </section>
        )}
      </div>
    </div>
  );
}

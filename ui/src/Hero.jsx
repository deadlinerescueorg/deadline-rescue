/**
 * The sentence at the top of the page: where the student stands, in one
 * calm line, and the single most useful next step.
 *
 * It reads the saved assignments, the review list and what the schedule
 * panel reports (`planState`), and picks one of a handful of states, from
 * "Let's get you a plan." on an empty workspace to "You're on track." once
 * a plan is approved. When a plan exists it also names the next session.
 */
import { useI18n } from "./i18n/index.js";
import HeroVisual from "./HeroVisual.jsx";
import useNow from "./useNow.js";
import {
  cleanTitle,
  clockRange,
  colorSlots,
  localDay,
  nextBlock,
  relativeDay,
} from "./plan.js";
import { summary } from "./summary.js";

/**
 * @param {object} props
 * @param {boolean} props.ready Workspace loaded.
 * @param {object[]} props.tasks Saved assignments.
 * @param {object[]} props.drafts Assignments waiting for review.
 * @param {object} props.planState Reported by the schedule panel.
 * @param {string} props.timeZone Planning zone.
 * @param {() => void} props.onPlan Make a plan now.
 * @param {() => void} props.onAdd Go to the add-work step.
 * @param {() => void} props.onReview Go to the review step.
 * @param {boolean} props.canPlan Whether planning is possible right now.
 * @param {boolean} [props.addVisible] The add-work form is already open, so
 *   no button is needed to reach it.
 */
export default function Hero({
  ready,
  tasks,
  drafts,
  planState,
  timeZone,
  onPlan,
  onAdd,
  onReview,
  canPlan,
  addVisible = false,
}) {
  const { t, tRich } = useI18n();
  const now = useNow();
  const { title, detail, action } = summary({
    ready,
    tasks,
    drafts,
    planState,
    timeZone,
    now,
  });
  const phase = planState?.phase;
  const sessions =
    phase === "approved" || phase === "draft" || phase === "triage"
      ? planState.sessions
      : null;
  const next = nextBlock(sessions, now);
  const nextTask = next && tasks.find((task) => task.id === next.task_id);
  const color = next ? (colorSlots(tasks).get(next.task_id) ?? 0) : 0;
  return (
    <div className="hero">
      <div className="hero-content">
        {/* Keyed so the sentence settles in again when it changes. */}
        <div className="hero-text" key={title}>
          <h1>{title}</h1>
          {detail && <p className="hero-sub">{detail}</p>}
        </div>
        {next && (
          <p className="next-up">
            <span
              className="swatch"
              data-color={color}
              style={{ background: "var(--c0-edge)" }}
              aria-hidden="true"
            />
            <span>
              {tRich("hero.next", {
                title: (
                  <strong>
                    {cleanTitle(nextTask?.title) || t("hero.studySession")}
                  </strong>
                ),
                day: relativeDay(next.start, timeZone, now),
                time: clockRange(next.start, next.end, timeZone),
              })}
            </span>
          </p>
        )}
        {action && !(action === "add" && addVisible) && (
          <div className="hero-actions">
            {action === "plan" && (
              <button
                type="button"
                className="primary-large"
                disabled={!canPlan}
                onClick={onPlan}
              >
                {phase === "stale" ? t("hero.replan") : t("hero.makePlan")}
              </button>
            )}
            {action === "add" && !addVisible && (
              <button type="button" className="primary-large" onClick={onAdd}>
                {t("hero.addAssignment")}
              </button>
            )}
            {action === "review" && (
              <button
                type="button"
                className="primary-large"
                onClick={onReview}
              >
                {t("hero.checkDetails")}
              </button>
            )}
          </div>
        )}
      </div>
      <HeroVisual
        sessions={sessions}
        tasks={tasks}
        startDay={localDay(now, timeZone)}
        timeZone={timeZone}
      />
    </div>
  );
}

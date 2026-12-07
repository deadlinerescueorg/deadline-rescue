import { useId } from "react";
import { useI18n } from "./i18n/index.js";
import { pinId, pinReasons } from "./planPins.js";
import { formatInstant } from "./time.js";

/** Keep pin controls reachable when a replan cannot show a new calendar. */
export default function PlanPins({
  pins,
  tasks,
  timeZone,
  error,
  disabled,
  onUnpin,
  onShow,
}) {
  const { t } = useI18n();
  const heading = useId();
  if (!pins.length) return null;
  const titles = new Map(tasks.map((task) => [task.id, task.title]));
  return (
    <section className="plan-pins" aria-labelledby={heading}>
      <h3 id={heading}>{t("weekControls.pins")}</h3>
      {error?.pinConflict && (
        <p role="status">{t("weekControls.pinConflict")}</p>
      )}
      <ul>
        {pins.map((pin) => {
          const reasons = pinReasons(pin, error, timeZone);
          return (
            <li key={`${pin.task_id}@${pin.start}`}>
              <details open={reasons.length > 0}>
                <summary id={pinId(pin)}>
                  {titles.get(pin.task_id) ?? t("weeklySchedule.studySession")}{" "}
                  · {formatInstant(pin.start, timeZone)}
                </summary>
                {reasons.length > 0 && (
                  <ul>
                    {reasons.map((code) => (
                      <li key={code}>
                        {t(`weeklySchedule.move.conflict.${code}`)}
                      </li>
                    ))}
                  </ul>
                )}
                <div className="actions">
                  {onShow && (
                    <button
                      className="secondary"
                      type="button"
                      onClick={() => onShow(pin.start)}
                    >
                      {t("weekControls.show")}
                    </button>
                  )}
                  <button
                    className="secondary"
                    type="button"
                    disabled={disabled}
                    onClick={() => onUnpin(pin)}
                  >
                    {t("weekControls.unpin")}
                  </button>
                </div>
              </details>
            </li>
          );
        })}
      </ul>
    </section>
  );
}

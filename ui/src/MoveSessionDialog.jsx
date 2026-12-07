import { useEffect, useId, useRef, useState } from "react";
import { useI18n } from "./i18n/index.js";
import { durationWords } from "./plan.js";
import {
  formatInstant,
  isoToZonedLocal,
  WINDOW_DAYS,
  zonedToIso,
} from "./time.js";

function moveBody(source, target, confirm = false) {
  return {
    task_id: source.task_id,
    source_start: source.start,
    source_end: source.end,
    target_start: target,
    confirm,
  };
}

/** Preview both dropped blocks and times entered in the picker. */
export default function MoveSessionDialog({
  source,
  initialTarget,
  title,
  startDate,
  timeZone,
  request,
  onCancel,
  onSaved,
}) {
  const { t } = useI18n();
  const dialog = useRef(null);
  const saving = useRef(null);
  const heading = useId();
  const [local, setLocal] = useState(() =>
    isoToZonedLocal(initialTarget ?? source.start, timeZone),
  );
  // Both a drop and the source can name the second copy of a clock hour.
  const [exactTarget, setExactTarget] = useState(initialTarget ?? source.start);
  const [checked, setChecked] = useState(null);
  const [submitting, setSubmitting] = useState(false);
  const target = exactTarget ?? zonedToIso(local, timeZone);
  const changed = target && Date.parse(target) !== Date.parse(source.start);
  const result = checked?.target === target ? checked : null;
  const fits = result?.conflicts?.length === 0;
  const last = new Date(`${startDate}T00:00:00Z`);
  last.setUTCDate(last.getUTCDate() + WINDOW_DAYS - 1);
  const lastDay = last.toISOString().slice(0, 10);
  const duration = durationWords(
    (Date.parse(source.end) - Date.parse(source.start)) / 60000,
  );

  useEffect(() => {
    const element = dialog.current;
    element.showModal();
    return () => {
      saving.current?.abort();
      element.close();
    };
  }, []);

  useEffect(() => {
    if (!changed) return;
    const controller = new AbortController();
    const timer = setTimeout(
      async () => {
        try {
          const { conflicts } = await request(
            moveBody(source, target),
            controller.signal,
          );
          if (!controller.signal.aborted) setChecked({ target, conflicts });
        } catch (error) {
          if (!controller.signal.aborted)
            setChecked({ target, message: error.message });
        }
      },
      exactTarget ? 0 : 250,
    );
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [changed, exactTarget, local, request, source, target]);

  function edit(day, time) {
    setExactTarget(null);
    setLocal(`${day}T${time}`);
    setChecked(null);
  }

  function cancel() {
    if (saving.current) return;
    dialog.current.close();
    onCancel();
  }

  async function confirm(event) {
    event.preventDefault();
    if (!fits || saving.current) return;
    const controller = new AbortController();
    saving.current = controller;
    setSubmitting(true);
    try {
      const { conflicts, draft } = await request(
        moveBody(source, target, true),
        controller.signal,
      );
      if (controller.signal.aborted) return;
      if (draft) {
        dialog.current.close();
        onSaved(draft, target);
      } else setChecked({ target, conflicts });
    } catch (error) {
      if (!controller.signal.aborted)
        setChecked({ target, message: error.message });
    } finally {
      saving.current = null;
      if (!controller.signal.aborted) setSubmitting(false);
    }
  }

  const [day, time] = local.split("T");
  return (
    <dialog
      ref={dialog}
      aria-labelledby={heading}
      className="move-session"
      onCancel={(event) => {
        event.preventDefault();
        cancel();
      }}
    >
      <form onSubmit={confirm}>
        <h4 id={heading}>{t("weeklySchedule.move.title")}</h4>
        <p className="move-session__task">
          <strong>{title}</strong>
          <span>{duration}</span>
        </p>
        <p className="hint">
          {t("weeklySchedule.move.from", {
            when: formatInstant(source.start, timeZone),
          })}
        </p>
        <div className="move-session__fields">
          <label>
            {t("weeklySchedule.move.date")}
            <input
              type="date"
              value={day}
              min={startDate}
              max={lastDay}
              required
              disabled={submitting}
              onChange={(event) => edit(event.target.value, time)}
            />
          </label>
          <label>
            {t("weeklySchedule.move.time")}
            <input
              type="time"
              value={time}
              step="1800"
              required
              disabled={submitting}
              onChange={(event) => edit(day, event.target.value)}
            />
          </label>
        </div>
        <div className="move-session__result" role="status">
          {submitting ? (
            <p>{t("weeklySchedule.move.saving")}</p>
          ) : result?.message ? (
            <p>{result.message}</p>
          ) : result?.conflicts?.length ? (
            <ul>
              {result.conflicts.map((code) => (
                <li key={code}>{t(`weeklySchedule.move.conflict.${code}`)}</li>
              ))}
            </ul>
          ) : fits ? (
            <>
              <p>
                <strong>
                  {t("weeklySchedule.move.fits", {
                    when: formatInstant(target, timeZone),
                  })}
                </strong>
              </p>
              <p>{t("weeklySchedule.move.approveHint")}</p>
            </>
          ) : (
            <p>
              {t(
                changed
                  ? "weeklySchedule.move.checking"
                  : "weeklySchedule.move.choose",
              )}
            </p>
          )}
        </div>
        <div className="actions">
          <button type="submit" disabled={!fits || submitting}>
            {t("weeklySchedule.move.confirm")}
          </button>
          <button
            type="button"
            className="secondary"
            disabled={submitting}
            onClick={cancel}
          >
            {t("weeklySchedule.move.cancel")}
          </button>
        </div>
      </form>
    </dialog>
  );
}

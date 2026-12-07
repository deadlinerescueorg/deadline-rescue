import { describe, expect, it } from "vitest";
import { studyWeek } from "./heroVisual.js";

const zone = "America/New_York";

describe("studyWeek", () => {
  it("splits a session crossing local midnight and combines work for the same assignment", () => {
    const sessions = [
      { task_id: "lab", start: "2026-12-09T04:30Z", end: "2026-12-09T05:30Z" },
      { task_id: "lab", start: "2026-12-09T15:00Z", end: "2026-12-09T15:30Z" },
      { task_id: "exam", start: "2026-12-09T15:30Z", end: "2026-12-09T16:00Z" },
      { task_id: "exam", start: "2026-12-14T15:00Z", end: "2026-12-14T16:00Z" },
    ];
    const colors = new Map([
      ["lab", 2],
      ["exam", 4],
    ]);

    const week = studyWeek(sessions, colors, "2026-12-07", zone);
    expect(week.map((day) => day.segments)).toEqual([
      [],
      [{ color: 2, minutes: 30 }],
      [
        { color: 2, minutes: 60 },
        { color: 4, minutes: 30 },
      ],
      [],
      [],
      [],
      [],
    ]);
    expect(week[1].blocks[0].to).toBe(Date.parse("2026-12-09T05:00Z"));
    expect(week[2].blocks[0].from).toBe(Date.parse("2026-12-09T05:00Z"));
  });

  it("counts elapsed study time on a daylight saving day", () => {
    const sessions = [
      { task_id: "lab", start: "2026-03-08T06:30Z", end: "2026-03-08T07:30Z" },
    ];

    expect(
      studyWeek(sessions, new Map(), "2026-03-08", zone)[0].segments,
    ).toEqual([{ color: 0, minutes: 60 }]);
  });

  it("flags blocks on a clock-change day so repeated hours stay distinct", () => {
    const sessions = [
      { task_id: "lab", start: "2026-11-01T05:00Z", end: "2026-11-01T05:30Z" },
      { task_id: "lab", start: "2026-11-02T15:00Z", end: "2026-11-02T15:30Z" },
    ];
    const week = studyWeek(sessions, new Map(), "2026-11-01", zone);
    expect(week[0].blocks[0].shift).toBe(true);
    expect(week[1].blocks[0].shift).toBe(false);
  });
});

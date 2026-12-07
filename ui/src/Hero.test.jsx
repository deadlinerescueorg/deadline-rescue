// @vitest-environment jsdom
/** The hero's study-week chart must follow the clock past local midnight. */
import { act, cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import Hero from "./Hero.jsx";

// The canvas chart needs browser APIs jsdom lacks; only its start day matters.
vi.mock("./HeroVisual.jsx", () => ({
  default: ({ startDay }) => <p data-testid="start-day">{startDay}</p>,
}));

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

it("moves the chart's first day forward after midnight without a re-render from props", () => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date("2026-12-07T04:30:00Z")); // 11:30 PM on Dec 6, New York
  render(
    <Hero
      ready
      tasks={[]}
      drafts={[]}
      planState={null}
      timeZone="America/New_York"
      onPlan={() => {}}
      onAdd={() => {}}
      onReview={() => {}}
      canPlan={false}
    />,
  );
  expect(screen.getByTestId("start-day").textContent).toBe("2026-12-06");

  act(() => {
    vi.advanceTimersByTime(2 * 60 * 60 * 1000);
  });
  expect(screen.getByTestId("start-day").textContent).toBe("2026-12-07");
});

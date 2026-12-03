import { useMemo } from "react";

function levelFor(count) {
  if (!count) return "sc-l0";
  if (count === 1) return "sc-l1";
  if (count <= 2) return "sc-l2";
  if (count <= 4) return "sc-l3";
  return "sc-l4";
}

/**
 * GitHub-style contribution calendar built from real per-day attempt counts
 * (`days`: [{date: "YYYY-MM-DD", count}], oldest first -- see
 * `build_dashboard`'s `activity_calendar`). Cells outside the supplied
 * range (before its start, or after today) render empty rather than as a
 * fabricated zero.
 */
export default function StreakCalendar({ days, weeksToShow = 10 }) {
  const { columns, totalActive } = useMemo(() => {
    if (!days?.length) return { columns: [], totalActive: 0 };
    const byDate = new Map(days.map((d) => [d.date, d.count]));
    const last = new Date(days[days.length - 1].date + "T00:00:00");
    const alignedEnd = new Date(last);
    alignedEnd.setDate(last.getDate() + (6 - last.getDay())); // extend to the week's Saturday

    const totalDays = weeksToShow * 7;
    const cells = [];
    for (let i = totalDays - 1; i >= 0; i--) {
      const d = new Date(alignedEnd);
      d.setDate(alignedEnd.getDate() - i);
      const iso = d.toISOString().slice(0, 10);
      cells.push({ date: iso, count: byDate.has(iso) ? byDate.get(iso) : null });
    }
    const cols = [];
    for (let w = 0; w < weeksToShow; w++) cols.push(cells.slice(w * 7, w * 7 + 7));
    return { columns: cols, totalActive: days.filter((d) => d.count > 0).length };
  }, [days, weeksToShow]);

  if (!columns.length) return null;

  return (
    <div className="streak-cal">
      <div className="streak-cal-grid" role="img" aria-label={`Activity calendar: ${totalActive} active days in the shown range`}>
        {columns.map((col, ci) => (
          <div className="streak-cal-col" key={ci} style={{ "--i": ci }}>
            {col.map((cell, ri) => {
              const empty = cell.count === null;
              return (
                <span
                  key={ri}
                  className={`streak-cal-cell ${empty ? "sc-empty" : levelFor(cell.count)}`}
                  title={empty ? undefined : `${cell.date}: ${cell.count} answer${cell.count === 1 ? "" : "s"}`}
                />
              );
            })}
          </div>
        ))}
      </div>
      <div className="streak-cal-legend">
        <span>Less</span>
        <span className="streak-cal-cell sc-l0" /><span className="streak-cal-cell sc-l1" /><span className="streak-cal-cell sc-l2" /><span className="streak-cal-cell sc-l3" /><span className="streak-cal-cell sc-l4" />
        <span>More</span>
        <span className="small faint" style={{ marginLeft: "auto" }}>{totalActive} active day{totalActive === 1 ? "" : "s"}</span>
      </div>
    </div>
  );
}

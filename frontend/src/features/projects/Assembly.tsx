import { useState, useEffect } from "react";
import { runtimeApi, isRunFinished, type Run } from "../../lib/api/runtime";

export function Assembly({ id, starter }: { id?: string; starter?: boolean }) {
  const [run, setRun] = useState<Run>(),
    [error, fail] = useState(false);
  useEffect(() => {
    if (!id) return;
    let active = true,
      timer: number;
    async function update() {
      try {
        const r = await runtimeApi.run(id!);
        if (!active) return;
        setRun(r);
        fail(false);
        if (!isRunFinished(r.status))
          timer = window.setTimeout(
            update,
            r.status === "input_required" ? 5000 : 2000,
          );
      } catch {
        if (active) {
          fail(true);
          timer = window.setTimeout(update, 6000);
        }
      }
    }
    void update();
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [id]);
  const current = run?.run_id === id ? run : undefined;
  const plan = current?.route.find((r) => r.decision === "Assembly line")
    ?.detail.stations;
  if (id && !Array.isArray(plan))
    return (
      <div className="lineCard">
        {error
          ? "Reconnecting…"
          : current?.error || current?.status || "Routing…"}{" "}
        <a href={"/workbench/runs/" + id}>Inspect run</a>
      </div>
    );
  const names = starter
    ? ["Brief", "Render", "Check HTML", "Verify ZIP", "Inbox"]
    : Array.isArray(plan)
      ? plan.map(String)
      : [
          "System Designer",
          "Full-stack Builder",
          "Test Engineer",
          "Verifier",
          "Personal Assistant",
        ];
  const tasks = current?.tasks.filter((t) => names.includes(t.agent)) ?? [];
  const active = tasks.at(-1);
  const latest = active ? names.indexOf(active.agent) : -1;
  const stopped =
    current?.status === "failed" || current?.status === "canceled";
  return (
    <div className="lineCard" aria-live="polite">
      <div className="lineTitle">
        <small>
          {starter
            ? "OFFLINE STARTER"
            : id
              ? "ASSEMBLY LINE"
              : "BUILD ROUTE PREVIEW"}
        </small>
        <strong>
          {starter
            ? "Delivered"
            : error
              ? "Reconnecting…"
              : current?.status === "input_required"
                ? "Approval needed"
                : (current?.status ?? "Engineering")}
        </strong>
      </div>
      <ol>
        {names.map((n, i) => {
          const done = starter || i < latest || current?.status === "completed";
          const state = done
            ? "done"
            : latest === i
              ? stopped
                ? "stop"
                : "current"
              : "queued";
          return (
            <li key={n} data-state={state}>
              <span>{done ? "✓" : state === "stop" ? "!" : i + 1}</span>
              {n}
            </li>
          );
        })}
      </ol>
      {current && (
        <div className="actions">
          <p>
            {current.error ||
              (current.route.some((r) => r.decision === "Rework")
                ? "Rework · "
                : "") + (active?.agent || "Starting")}
          </p>
          <a href={"/workbench/runs/" + id}>
            {current.status === "input_required"
              ? "Review approval"
              : "Open run"}{" "}
            →
          </a>
        </div>
      )}
    </div>
  );
}

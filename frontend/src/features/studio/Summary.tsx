import { useState } from "react";
import { Link, useParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { api } from "../../lib/api";
import { runtimeApi } from "../../lib/api/runtime";
import { useSession } from "../../lib/session";
import { formatPaise } from "../../lib/i18n/format";
import { jobKey } from "../projects/job";

const card = "rounded-2xl border border-slate-200 bg-white p-5 space-y-3";
const link = "font-semibold text-emerald-800 underline underline-offset-4";
const money = (n: number) => formatPaise(n, "en");

export function Summary() {
  const { businessId = "" } = useParams();
  return <Board key={businessId} id={businessId} />;
}

function Board({ id }: { id: string }) {
  const session = useSession();
  const key = "buniyaad.view." + session.founderId + "." + id;
  const [software, setSoftware] = useState(
    () => localStorage.getItem(key) === "software",
  );
  const shop = useQuery({
    queryKey: ["operations", id],
    queryFn: () => api.operations(id),
    refetchInterval: 5000,
    enabled: !software,
  });
  const runs = useQuery({
    queryKey: ["summary-runs", session.founderId, id],
    queryFn: () => runtimeApi.businessRuns(id),
    refetchInterval: 5000,
  });
  const b = shop.data;
  const orders = "/studio/" + id + "/orders";
  const job = localStorage.getItem(jobKey(session.founderId, id));
  const active = session.businessId === id;
  const tiles = b
    ? [
        ["Delivered today", money(b.sales)],
        ["Net receipts today", money(b.receipts.cash + b.receipts.UPI)],
        ["Unpaid · all days", money(b.due)],
        [
          "Awaiting handover",
          String(b.orders.filter((o) => o.status === "reserved").length),
        ],
      ]
    : [];
  return (
    <div className="mx-auto max-w-6xl space-y-5 py-5 text-slate-900">
      <div className="flex flex-wrap items-center justify-between gap-4 rounded-2xl bg-slate-900 p-6 text-white">
        <div>
          <h1 className="text-3xl font-bold">Business summary</h1>
          <p className="mt-2 text-sm text-slate-200">
            Checks for updates every 5 seconds while open
          </p>
        </div>
        <div className="flex gap-1 rounded-xl bg-slate-800 p-1">
          {["Sales & orders", "Software"].map((title, i) => (
            <button
              key={title}
              aria-pressed={software === !!i}
              className={
                "rounded-lg px-3 py-2 font-semibold " +
                (software === !!i
                  ? "bg-emerald-300 text-slate-950"
                  : "text-white")
              }
              onClick={() => {
                setSoftware(!!i);
                localStorage.setItem(key, i ? "software" : "sales");
              }}
            >
              {title}
            </button>
          ))}
        </div>
      </div>
      {!software && (
        <>
          {shop.isError && (
            <p role="alert">
              Orders unavailable. Any figures shown may be stale.{" "}
              <button className={link} onClick={() => void shop.refetch()}>
                Retry
              </button>
            </p>
          )}
          {shop.isLoading && <p>Checking orders…</p>}
          {b && (
            <>
              <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
                {tiles.map(([title, value]) => (
                  <div key={title} className={card}>
                    <p className="text-sm text-slate-600">{title}</p>
                    <strong className="block text-2xl">{value}</strong>
                  </div>
                ))}
              </div>
              <div className="grid gap-4 md:grid-cols-2">
                <section className={card}>
                  <h2 className="text-xl font-bold">Orders & collections</h2>
                  <p>
                    {b.day} · Cash {money(b.receipts.cash)} · UPI{" "}
                    {money(b.receipts.UPI)}
                  </p>
                  <p className="text-sm">
                    Receipts include advances and earlier balances, less
                    refunds. A sale counts on delivery.
                  </p>
                  {b.orders.slice(0, 4).map((o) => (
                    <Link
                      key={o.key}
                      to={orders + "#ticket-" + o.key}
                      className="flex justify-between gap-2 border-t pt-2 hover:underline"
                    >
                      <span>
                        {o.customer} · {o.qty} × {o.label}
                      </span>
                      <strong>
                        {o.status === "reserved"
                          ? "Reserved"
                          : money(o.total - o.paid) + " due"}
                      </strong>
                    </Link>
                  ))}
                  {!b.orders.length && <p>No open orders.</p>}
                  <Link className={link + " block"} to={orders}>
                    Manage all orders & payments →
                  </Link>
                </section>
                <section className={card}>
                  <h2 className="text-xl font-bold">
                    Stock & promotion limits
                  </h2>
                  {b.products.map((p) => {
                    const gap =
                      p.target == null
                        ? null
                        : Math.max(0, p.target - p.sold - p.reserved);
                    return (
                      <div key={p.product}>
                        <strong>{p.label}</strong>
                        <p>
                          {p.sold} delivered · {p.reserved} reserved ·{" "}
                          {p.available} available
                        </p>
                        <p className="text-sm text-slate-600">
                          {gap === null
                            ? "No daily target set."
                            : gap === 0
                              ? "Daily target covered."
                              : `Stock covers ${Math.min(gap, p.available)} of ${gap} units left to target. Shortfall ${p.short}.`}
                        </p>
                      </div>
                    );
                  })}
                  {!b.products.length && <p>No products configured.</p>}
                  <p className="text-sm">
                    Check staff and delivery capacity before offering more.
                  </p>
                </section>
              </div>
            </>
          )}
        </>
      )}
      {software && (
        <section className={card}>
          <h2 className="text-xl font-bold">Engineering workspace</h2>
          <p>
            Send a brief to Engineering for a tracked office run. For local code
            changes, open a trusted folder in Desktop, pick a CLI and review the
            task before running it.
          </p>
          <p>
            Latest desktop task on this device · {job || "No recorded result"}
          </p>
          <Link className={link} to={active ? "/projects" : "/launch"}>
            {active
              ? "Open Projects →"
              : "Select this business in My businesses →"}
          </Link>
        </section>
      )}
      <section className={card}>
        <h2 className="text-xl font-bold">Recent office work</h2>
        {runs.isError && (
          <p role="alert">
            Cannot refresh office work. Any listed runs may be stale.
          </p>
        )}
        {runs.isLoading && <p>Checking assignments…</p>}
        {runs.isSuccess && !runs.data.length && (
          <p>No assignments for this business yet.</p>
        )}
        {runs.data?.map((r) => (
          <Link
            key={r.run_id}
            className="flex flex-wrap justify-between gap-2 border-t pt-3 hover:underline"
            to={"/workbench/runs/" + r.run_id}
          >
            <span className="min-w-0 flex-1 truncate">
              {r.text.split("\n")[0]}
            </span>
            <strong>{r.status.replaceAll("_", " ")}</strong>
          </Link>
        ))}
      </section>
    </div>
  );
}

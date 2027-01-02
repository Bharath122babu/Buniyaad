import { useEffect, useRef, useState } from "react";
import { useParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, ApiError } from "../../lib/api";
import type { Item, Ticket } from "../../lib/api/shop";
import { formatPaise, rupeesToPaise } from "../../lib/i18n/format";

const money = (value: number) => formatPaise(value, "en");
const btn =
  "rounded-lg border border-gray-300 bg-white px-3 py-2 text-sm font-semibold hover:bg-gray-50 disabled:opacity-50";
const primary =
  "rounded-lg bg-green-800 px-4 py-2 font-semibold text-white hover:bg-green-900 disabled:opacity-50";
const field =
  "mt-1 block w-full rounded-lg border border-gray-300 bg-white p-2 text-base";
const card = "rounded-2xl border border-gray-200 p-5 space-y-4 bg-white";
const titles: Record<string, string> = {
  add: "Added",
  waste: "Removed",
  order: "Reserved",
  deliver: "Delivered",
  payment: "Received",
  refund: "Returned",
  cancel: "Cancelled",
  expense: "Spent",
};

function useRequestKey() {
  const last = useRef({ data: "", key: "" });
  return (data: object) => {
    const payload = JSON.stringify(data);
    if (last.current.data !== payload)
      last.current = { data: payload, key: crypto.randomUUID() };
    return { ...data, key: last.current.key };
  };
}

function NewOrder({
  products,
  busy,
  submit,
}: {
  products: Item[];
  busy: boolean;
  submit: (cmd: object) => void;
}) {
  const [product, choose] = useState(products[0]?.product);
  const [qty, setQty] = useState("1");
  const [customer, setName] = useState("");
  const p = products.find((item) => item.product === product);
  if (!products.length) return <p>No products available right now.</p>;
  return (
    <form
      className="space-y-3"
      onSubmit={(e) => {
        e.preventDefault();
        if (p?.price && customer.trim())
          submit({
            kind: "order",
            customer: customer.trim(),
            product,
            qty: Number(qty),
            price: p.price,
          });
      }}
    >
      <label className="block">
        Name for pickup
        <input
          required
          maxLength={80}
          className={field}
          value={customer}
          onChange={(e) => setName(e.target.value)}
        />
      </label>
      <label className="block">
        Item
        <select
          className={field}
          value={product}
          onChange={(e) => choose(e.target.value)}
        >
          {products.map((i) => (
            <option key={i.product} value={i.product}>
              {i.label} · {money(i.price!)}
            </option>
          ))}
        </select>
      </label>
      <label className="block">
        Quantity
        <input
          className={field}
          type="number"
          required
          min="1"
          max="100000"
          value={qty}
          onChange={(e) => setQty(e.target.value)}
        />
      </label>
      <button
        className={primary}
        disabled={
          busy ||
          !customer.trim() ||
          !p?.price ||
          !Number.isInteger(+qty) ||
          +qty < 1
        }
      >
        Place order ·{" "}
        {money(
          Number.isInteger(+qty) && +qty > 0 && +qty <= 100000
            ? (p?.price || 0) * Number(qty)
            : 0,
        )}
      </button>
    </form>
  );
}

export function Checkout() {
  const [token] = useState(() => location.hash.slice(1));
  const request = useRequestKey();
  async function shop(body?: object) {
    const res = await fetch("/v1/shop", {
      method: "POST",
      credentials: "omit",
      headers: { "X-Invite": token, "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "Order unavailable.");
    return data;
  }
  const menu = useQuery<Item[]>({
    queryKey: ["pickup", token],
    queryFn: () => shop(),
    retry: false,
    gcTime: 0,
    refetchOnWindowFocus: false,
  });
  const order = useMutation({
    mutationFn: (data: object) => shop(request(data)),
  });
  return (
    <main className="min-h-dvh bg-green-50 px-4 py-12">
      <section className={card + " mx-auto max-w-md"}>
        <p className="text-sm font-bold text-green-800">Buniyaad</p>
        <h1 className="text-2xl font-bold">Pickup order</h1>
        {order.isSuccess ? (
          <p role="status">
            Order received. Pay the seller directly at pickup.
          </p>
        ) : menu.data ? (
          <NewOrder
            products={menu.data}
            busy={order.isPending}
            submit={order.mutate}
          />
        ) : menu.error ? (
          <p role="alert">{menu.error.message}</p>
        ) : (
          <p>Opening menu…</p>
        )}
        {order.error && <p role="alert">{order.error.message}</p>}
      </section>
    </main>
  );
}

function Collection({
  ticket,
  refund,
  busy,
  submit,
}: {
  ticket: Ticket;
  refund: boolean;
  busy: boolean;
  submit: (cmd: object) => void;
}) {
  const limit = refund ? ticket.paid : ticket.total - ticket.paid;
  const [sum, setSum] = useState(String(limit / 100));
  const amount = rupeesToPaise(sum);
  return (
    <div className="flex flex-wrap items-end gap-2 rounded-xl bg-gray-50 p-3">
      <label>
        {refund ? "Already returned" : "Already received"} (₹)
        <input
          className={field}
          inputMode="decimal"
          value={sum}
          onChange={(e) => setSum(e.target.value)}
        />
      </label>
      {["cash", "UPI"].map((method) => (
        <button
          key={method}
          className={btn}
          disabled={busy || !amount || amount > limit}
          onClick={() =>
            submit({
              kind: refund ? "refund" : "payment",
              order: ticket.key,
              method,
              amount,
            })
          }
        >
          Record {method}
        </button>
      ))}
      <p className="w-full text-xs">
        Only record money that has actually changed hands.
      </p>
    </div>
  );
}

function TicketCard({
  ticket: t,
  busy,
  submit,
}: {
  ticket: Ticket;
  busy: boolean;
  submit: (data: object) => void;
}) {
  const [mode, show] = useState("");
  const reserved = t.status === "reserved";
  const due = t.total - t.paid;
  return (
    <article id={"ticket-" + t.key} className="space-y-3 border-t pt-4 target:bg-emerald-50">
      <div className="flex justify-between gap-3">
        <div className="break-words">
          <strong>{t.customer}</strong> · {t.qty} × {t.label}
          <p className="text-sm text-gray-600">
            {reserved ? "Awaiting pickup" : "Delivered"} · {t.day} · #
            {t.key.slice(-6)}
          </p>
        </div>
        <div className="text-right">
          <strong>{money(t.total)}</strong>
          <p className="text-sm">{due ? money(due) + " left" : "Paid"}</p>
        </div>
      </div>
      <div className="flex flex-wrap gap-2">
        {reserved && (
          <button
            className={primary}
            disabled={busy}
            onClick={() => show("deliver")}
          >
            Hand over
          </button>
        )}
        {!!due && (
          <button className={btn} onClick={() => show("payment")}>
            Record payment
          </button>
        )}
        {reserved &&
          (t.paid ? (
            <button className={btn} onClick={() => show("refund")}>
              Record refund
            </button>
          ) : (
            <button className={btn} onClick={() => show("cancel")}>
              Cancel order
            </button>
          ))}
        {mode && (
          <button className={btn} onClick={() => show("")}>
            Back
          </button>
        )}
      </div>
      {!reserved && due > 0 && (
        <details className="text-sm">
          <summary className="cursor-pointer text-green-800">
            Payment reminder draft
          </summary>
          <p className="mt-2 rounded-lg bg-green-50 p-3">
            Hi {t.customer}, your order for {t.qty} × {t.label} came to{" "}
            {money(t.total)}. Our records show {money(due)} remaining. Please
            let us know if you’ve already paid. Thank you!
          </p>
        </details>
      )}
      {(mode === "refund" || mode === "payment") && (
        <Collection
          key={mode + t.paid}
          ticket={t}
          busy={busy}
          refund={mode === "refund"}
          submit={submit}
        />
      )}
      {(mode === "deliver" || mode === "cancel") && (
        <button
          className={btn}
          disabled={busy}
          onClick={() => submit({ kind: mode, order: t.key })}
        >
          {mode === "deliver"
            ? "Confirm delivery and book " + money(t.total)
            : "Confirm cancellation and release stock"}
        </button>
      )}
    </article>
  );
}

export function Orders() {
  const { businessId = "" } = useParams();
  return <Shop key={businessId} id={businessId} />;
}

function Shop({ id }: { id: string }) {
  const cache = useQueryClient();
  const request = useRequestKey();
  const board = useQuery({
    queryKey: ["operations", id],
    queryFn: () => api.operations(id),
    refetchInterval: 5000,
    retry: 1,
  });
  const [mode, setMode] = useState("order");
  const [feedback, report] = useState("");
  const [seq, reset] = useState(0);
  const invite = useMutation({ mutationFn: () => api.invite(id) });
  const link = invite.data
    ? location.origin + "/order#" + invite.data.token
    : "";
  const save = useMutation({
    mutationFn: (body: object) => api.transact(id, request(body)),
    onSuccess: async () => {
      request({});
      reset((n) => n + 1);
      report("Recorded. Totals updated.");
      await cache.invalidateQueries({
        predicate: (q) => q.queryKey.includes(id),
      });
    },
  });
  const submit = (cmd: object) => {
    report("");
    save.mutate(cmd);
  };
  const b = board.data;
  useEffect(() => {
    if (b && location.hash.startsWith("#ticket-"))
      document.getElementById(location.hash.slice(1))?.scrollIntoView({ block: "center" });
  }, [!!b]);
  if (!b) return <p>{board.error?.message || "Loading orders…"}</p>;
  const received = b.receipts.cash + b.receipts.UPI;
  const busy = save.isPending;
  return (
    <div className="mx-auto max-w-6xl space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <p className="text-sm font-semibold text-green-800">
            {b.day} · Orders & cash
          </p>
          <h1 className="text-3xl font-bold">Today’s business</h1>
        </div>
        <button
          className={btn}
          disabled={invite.isPending}
          onClick={() => invite.mutate()}
        >
          Create pickup link
        </button>
      </div>
      {link && (
        <section className={card}>
          <p>
            One order · expires in one hour.{" "}
            {["localhost", "127.0.0.1"].includes(location.hostname)
              ? "This local link works only on this computer."
              : "Send privately to one customer."}
          </p>
          <a
            className="font-semibold text-green-800 underline"
            href={link}
            target="_blank"
            rel="noreferrer"
          >
            Open customer menu
          </a>
          <button
            className={btn + " ml-3"}
            onClick={() =>
              navigator.clipboard.writeText(link).then(
                () => report("Link copied."),
                () => report("Copy the customer menu link manually."),
              )
            }
          >
            Copy link
          </button>
        </section>
      )}
      <section className="grid grid-cols-2 gap-4 rounded-2xl bg-slate-900 p-5 text-white md:grid-cols-4">
        {(
          [
            ["Delivered sales", b.sales],
            ["Money received", received],
            ["Expenses paid", b.spent],
            ["Still owed · all days", b.due],
          ] as const
        ).map(([title, value]) => (
          <div key={title}>
            <p className="text-sm text-slate-200">{title}</p>
            <strong className="text-2xl">{money(value)}</strong>
          </div>
        ))}
        <p className="col-span-full border-t border-slate-600 pt-3 text-sm">
          Cash {money(b.receipts.cash)} · UPI {money(b.receipts.UPI)} · After
          refunds and expenses <strong>{money(received - b.spent)}</strong>
        </p>
        <p className="col-span-full text-sm text-slate-200">
          Estimated sales less planned unit costs{" "}
          {b.margin === null ? "unavailable" : money(b.margin)} · excludes
          overhead. Only transactions from this page and pickup links.
        </p>
      </section>
      {(board.error || save.error || invite.error) && (
        <p role="alert" className="rounded-xl bg-red-50 p-3 text-red-900">
          {board.error
            ? "Refresh failed. Figures may be stale."
            : save.error instanceof ApiError
              ? save.error.message
              : invite.error?.message ||
                "Could not verify the result. Retry the same action or check activity."}
        </p>
      )}
      <p role="status" className="text-green-800">
        {feedback}
      </p>
      <div className="grid items-start gap-5 lg:grid-cols-5">
        <section className={card + " lg:col-span-3"}>
          <h2 className="text-xl font-bold">
            To fulfil or collect · {b.orders.length}
          </h2>
          {b.products.some((p) => p.reserved > 0) && (
            <div className="rounded-xl bg-green-50 p-3">
              <strong>Pack for pickup</strong>
              {b.products
                .filter((p) => p.reserved > 0)
                .map((p) => (
                  <p key={p.product}>
                    {p.reserved} × {p.label}
                  </p>
                ))}
            </div>
          )}
          {!b.orders.length && (
            <p>
              No open orders. Add available stock, then open a pickup link or
              enter a counter sale.
            </p>
          )}
          {b.orders.map((t) => (
            <TicketCard
              key={t.key + t.status + t.paid}
              ticket={t}
              busy={busy}
              submit={submit}
            />
          ))}
        </section>
        <section className={card + " lg:col-span-2"}>
          <h2 className="text-xl font-bold">Available to sell</h2>
          {!b.products.length && (
            <p>Add products in your business plan first.</p>
          )}
          {b.products.map((p) => (
            <div key={p.product}>
              <strong>
                {p.available} × {p.label}
              </strong>{" "}
              · {p.price ? money(p.price) : "Price needed"}
              <p className="text-sm text-gray-600">
                {p.sold} delivered today · {p.reserved} reserved
              </p>
              {p.short > 0 && (
                <p className="text-sm text-amber-900">
                  {p.short} more units would cover today’s target of {p.target}.
                </p>
              )}
              {p.cost != null && p.price != null && p.price <= p.cost && (
                <p className="text-sm text-red-800">
                  Check pricing. Planned cost is {money(p.cost)} per unit before
                  overhead.
                </p>
              )}
            </div>
          ))}
          <div className="flex flex-wrap gap-2">
            {["order", "add", "waste", "expense"].map((k, i) => (
              <button
                key={k}
                className={mode === k ? primary : btn}
                onClick={() => setMode(k)}
              >
                {["Counter sale", "Add stock", "Remove stock", "Expense"][i]}
              </button>
            ))}
          </div>
          {mode === "order" ? (
            <NewOrder
              key={seq}
              products={b.products.filter((p) => p.price && p.available)}
              busy={busy}
              submit={submit}
            />
          ) : (
            <form
              key={mode + seq}
              className="space-y-3"
              onSubmit={(e) => {
                e.preventDefault();
                const data = new FormData(e.currentTarget);
                if (mode === "expense")
                  submit({
                    kind: mode,
                    note: data.get("note"),
                    amount: rupeesToPaise(String(data.get("amount"))),
                  });
                else
                  submit({
                    kind: mode,
                    product: data.get("product"),
                    qty: Number(data.get("qty")),
                  });
              }}
            >
              {mode === "expense" ? (
                <>
                  <label className="block">
                    Paid for
                    <input
                      className={field}
                      name="note"
                      required
                      maxLength={80}
                    />
                  </label>
                  <label className="block">
                    Amount (₹)
                    <input
                      className={field}
                      name="amount"
                      type="number"
                      min="0.01"
                      step="0.01"
                      required
                    />
                  </label>
                </>
              ) : (
                <>
                  <label className="block">
                    Product
                    <select className={field} name="product" required>
                      {b.products.map((p) => (
                        <option key={p.product} value={p.product}>
                          {p.label}
                        </option>
                      ))}
                    </select>
                  </label>
                  <label className="block">
                    Units
                    <input
                      className={field}
                      name="qty"
                      type="number"
                      required
                      min="1"
                      max="100000"
                    />
                  </label>
                </>
              )}
              <button disabled={busy} className={primary}>
                {mode === "expense"
                  ? "Record expense"
                  : mode === "add"
                    ? "Add units"
                    : "Remove units"}
              </button>
            </form>
          )}
        </section>
      </div>
      {b.week.length > 0 && (
        <section className={card + " overflow-auto"}>
          <h2 className="text-xl font-bold">Daily totals · last 7 days</h2>
          <table className="w-full text-right text-sm">
            <thead>
              <tr>
                {[
                  "Active day",
                  "Sales",
                  "Received after refunds",
                  "Spent",
                  "Money in less money out",
                ].map((t) => (
                  <th key={t} className="p-2 first:text-left">
                    {t}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {b.week.map((d) => (
                <tr key={d.day} className="border-t">
                  <th className="whitespace-nowrap p-2 text-left">{d.day}</th>
                  {[d.sales, d.received, d.spent, d.received - d.spent].map(
                    (n, i) => (
                      <td key={i} className="p-2">
                        {money(n)}
                      </td>
                    ),
                  )}
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      )}
      <section className={card}>
        <h2 className="text-xl font-bold">Recent activity</h2>
        {b.activity.map((a) => (
          <div
            key={a.key}
            className="flex flex-wrap justify-between gap-2 border-t pt-2 text-sm"
          >
            <span>
              {a.day} · {titles[a.kind]} {a.qty} {a.label} {a.customer}{" "}
              {a.method}
            </span>
            <strong>{a.amount ? money(a.amount) : ""}</strong>
          </div>
        ))}
      </section>
    </div>
  );
}

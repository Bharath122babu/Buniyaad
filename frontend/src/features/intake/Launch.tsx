import { useRef, useState } from "react";
import { Link } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../../lib/api";
import { useSession } from "../../lib/session";
import { useConfig } from "../../lib/api/queries";
import { MicButton } from "../../components/MicButton";
import { runtimeApi } from "../../lib/api/runtime";
import { formatPaise, rupeesToPaise } from "../../lib/i18n/format";

const primary =
  "rounded-xl bg-green-800 px-5 py-3 font-semibold text-white hover:bg-green-900 disabled:opacity-50";
const alt =
  "rounded-xl border border-gray-300 bg-white px-4 py-3 text-sm font-semibold hover:bg-green-50";
const input =
  "mt-2 block w-full rounded-xl border border-gray-300 bg-white p-3 text-base font-normal";
const panel =
  "space-y-5 rounded-3xl border border-gray-200 bg-white p-6 shadow-sm";
type Mode = "new" | "running";
export function Launch() {
  const session = useSession();
  const lang = session.language;
  const t = (en: string, hi: string) => (lang === "hi" ? hi : en);
  const cache = useQueryClient();
  const portfolio = useQuery({
    queryKey: ["portfolio", session.founderId],
    queryFn: api.portfolio,
  });
  const config = useConfig().data;
  const plugins = config?.plan_plugins ?? [];
  const enabled = plugins.length > 0 || config?.plan_assistant;
  const [selection, select] = useState<string>();
  const plugin = selection === "gateway" ? undefined : selection ?? plugins[0];
  const providerName = plugin === "claude" ? "Claude Code" : plugin === "codex" ? "Codex" : "FreeLLMAPI";
  const [mode, choose] = useState<Mode>("new");
  const [idea, describe] = useState("");
  const [brief, write] = useState("");
  const [stage, setStage] = useState(0);
  const [opened, setOpened] = useState("");
  const slot = useRef("");
  const form = useRef<HTMLFormElement>(null);
  const coach = useMutation({
    mutationFn: () => api.coach({ description: idea, language: lang, mode, plugin }),
    onSuccess: (r) =>
      write(
        r
          .map((x) => x.text)
          .join("\n\n")
          .slice(0, 2400),
      ),
  });
  function changeIdea(text: string) {
    describe(text);
    write("");
    coach.reset();
  }
  function switchTo(id: string) {
    session.signIn(session.founderId!, session.token!, id);
    setOpened(id);
    setStage(3);
  }
  const preview = useMutation({
    mutationFn: async () => {
      if (!slot.current)
        slot.current =
          portfolio.data?.find((b) => !b.version)?.id ||
          (await api.createBusiness({ language: lang })).business_id;
      const data: Record<string, unknown> = {
        ...Object.fromEntries(new FormData(form.current!)),
        description: idea,
        language: lang,
        mode,
        brief,
      };
      for (const k of ["savings", "setup", "fixed", "price", "cost"])
        data[k] = rupeesToPaise(String(data[k]));
      for (const k of ["hours", "days", "minutes", "target", "stock"])
        data[k] = Number(data[k]);
      const result = await api.launchPreview(slot.current, data);
      return { data, result };
    },
    onSuccess: () => setStage(2),
  });
  const save = useMutation({
    mutationFn: () => api.launch(slot.current, preview.data!.data),
    onSuccess: async (result) => {
      await cache.invalidateQueries({ queryKey: ["portfolio"] });
      switchTo(result.business_id);
      slot.current = "";
    },
  });
  const money = (v: number) => formatPaise(v, lang);
  const active = portfolio.data?.find((b) => b.id === opened);
  const text = (name: string, label: string, limit = 80) => (
    <label>
      {label}
      <input name={name} className={input} required maxLength={limit} />
    </label>
  );
  const num = (
    name: string,
    label: string,
    min = 0,
    max = 20000000,
    step = 1,
  ) => (
    <label>
      {label}
      <input
        className={input}
        type="number"
        name={name}
        min={min}
        max={max}
        step={step}
        required
      />
    </label>
  );
  const drop = (name: string, label: string, opts: Record<string, string>) => (
    <label>
      {label}
      <select className={input} name={name}>
        {Object.entries(opts).map(([key, v]) => (
          <option key={key} value={key}>
            {v}
          </option>
        ))}
      </select>
    </label>
  );
  const failure = portfolio.error || coach.error || preview.error || save.error;
  return (
    <main className="min-h-dvh bg-stone-50 px-4 py-8 text-slate-900">
      <div className="mx-auto max-w-4xl space-y-6">
        <header className="flex flex-wrap items-center justify-between gap-4">
          <strong className="text-2xl text-green-900">Buniyaad</strong>
          <div className="flex gap-2">
            <Link className={alt} to="/talk">
              {t("Guided interview", "एक-एक सवाल")}
            </Link>
            <a className={alt} href="/shift-replay.html">{t("Watch a sample business","एक उदाहरण देखें")}</a>
            <Link className={alt} to="/office">
              {t("3D office", "ऑफिस")}
            </Link>
          </div>
        </header>
        {stage === 0 && (
          <section className={panel}>
            <h1 className="text-3xl font-bold">
              {t("Where are you starting?", "आप कहाँ से शुरू कर रहे हैं?")}
            </h1>
            <div className="grid gap-3 sm:grid-cols-2">
              {(["new", "running"] as const).map((m) => (
                <button
                  key={m}
                  disabled={coach.isPending}
                  aria-pressed={mode === m}
                  className={mode === m ? primary : alt}
                  onClick={() => {
                    choose(m);
                    changeIdea(idea);
                  }}
                >
                  {m === "new"
                    ? t("I have an idea", "मेरे पास एक विचार है")
                    : t("I already sell", "मैं पहले से बेचता हूँ")}
                </button>
              ))}
            </div>
            <label className="block font-medium">
              {mode === "new"
                ? t(
                    "What could you make, and who might buy it?",
                    "आप क्या बना सकते हैं और किसके लिए?",
                  )
                : t(
                    "What do you sell and what is slowing you down?",
                    "आप क्या बेचते हैं और कहाँ दिक्कत है?",
                  )}
              <textarea
                className={input}
                rows={3}
                maxLength={500}
                value={idea}
                disabled={coach.isPending}
                onChange={(e) => changeIdea(e.target.value)}
                placeholder={t(
                  "I cook lunch for students near my college in Gwalior.",
                  "मैं ग्वालियर में कॉलेज के छात्रों के लिए खाना बनाती हूँ।",
                )}
              />
            </label>
            {!coach.isPending && (
              <MicButton
                onClip={async (clip) => {
                  const r = await runtimeApi.transcribe(clip, lang);
                  changeIdea(r.text.trim().slice(0, 500));
                }}
              />
            )}
            {enabled ? (
              <>
                {plugins.length + Number(config?.plan_assistant) > 1 && (
                  <label className="block font-medium">
                    {t("Draft with", "मसौदा बनाने का सहायक")}
                    <select
                      className={input}
                      value={plugin ?? "gateway"}
                      disabled={coach.isPending}
                      onChange={(event) => {
                        select(event.target.value);
                        changeIdea(idea);
                      }}
                    >
                      {plugins.map((name) => (
                        <option key={name} value={name}>
                          {name === "claude" ? "Claude Code" : "Codex"}
                        </option>
                      ))}
                      {config?.plan_assistant && <option value="gateway">FreeLLMAPI</option>}
                    </select>
                  </label>
                )}
                <p className="text-sm">
                  {t(
                    `This sends your description to ${providerName}. Leave out private details.`,
                    `यह विवरण ${providerName} को भेजा जाएगा। निजी जानकारी न दें।`,
                  )}
                </p>
                <button
                  className={alt}
                  disabled={idea.trim().length < 3 || coach.isPending}
                  onClick={() => coach.mutate()}
                >
                  {coach.isPending
                    ? t("Researcher → planner…", "शोध और योजना जारी…")
                    : t(
                        "Ask AI for a first offer",
                        "AI से पहला प्रस्ताव बनाएँ",
                      )}
                </button>
              </>
            ) : (
              <p className="text-sm">
                {t(
                  "Live AI is off. Describe the offer in your own words.",
                  "लाइव AI बंद है। अपना प्रस्ताव खुद लिखें।",
                )}
              </p>
            )}
            {coach.data?.map((x) => (
              <article key={x.role} className="rounded-xl bg-green-50 p-4">
                <strong>{x.role}</strong>
                <p className="whitespace-pre-wrap">{x.text}</p>
                <p className="mt-2 text-xs text-gray-700">
                  {x.model} · {t("Input tokens", "इनपुट टोकन")} {x.input} · {t("Output tokens", "आउटपुट टोकन")} {x.output}
                </p>
              </article>
            ))}
            <div>
              <button
                className={primary}
                disabled={
                  idea.trim().length < 3 || coach.isPending || !portfolio.data
                }
                onClick={() => {
                  coach.reset();
                  setStage(1);
                }}
              >
                {t("Set up my business", "व्यवसाय की जानकारी भरें")} →
              </button>
            </div>
          </section>
        )}
        {stage === 0 && portfolio.data?.some((b) => b.version > 0) && (
          <section className={panel}>
            <h2 className="text-xl font-bold">
              {t("My businesses", "मेरे व्यवसाय")}
            </h2>
            {portfolio.data
              .filter((b) => b.version > 0)
              .map((b) => (
                <button
                  key={b.id}
                  className={alt + " block w-full text-left"}
                  onClick={() => switchTo(b.id)}
                >
                  {b.name} · {b.description} →
                </button>
              ))}
          </section>
        )}
        <form
          ref={form}
          hidden={stage !== 1}
          className={panel}
          onSubmit={(e) => {
            e.preventDefault();
            preview.mutate();
          }}
        >
          <h1 className="text-2xl font-semibold">
            {mode === "running"
              ? t("Bring over your current numbers", "आज के असली आँकड़े")
              : t("Plan your first offer", "पहले प्रस्ताव की योजना")}
          </h1>
          <p>{idea}</p>
          <label className="block">
            {t(
              "Launch notes and draft post · editable, private",
              "योजना और पोस्ट का मसौदा · निजी",
            )}
            <textarea
              rows={brief ? 6 : 2}
              className={input}
              maxLength={2400}
              value={brief}
              onChange={(e) => write(e.target.value)}
            />
          </label>
          <div className="grid gap-4 sm:grid-cols-3">
            {text("name", t("Business name", "व्यवसाय का नाम"), 60)}
            {text("district", t("District", "ज़िला"))}
            {text("state", t("State", "राज्य"))}
            {drop("area", t("Area", "क्षेत्र"), {
              urban: t("City", "शहर"),
              semi_urban: t("Town", "कस्बा"),
              rural: t("Village", "गाँव"),
            })}
            {drop("channel", t("Based at", "जगह"), {
              home: t("Home", "घर"),
              shop: t("Shop", "दुकान"),
              stall: t("Stall", "ठेला"),
              online: t("Online", "ऑनलाइन"),
            })}
            {drop("category", t("Category", "श्रेणी"), {
              OTHER: t("Other", "अन्य"),
              FOOD_TIFFIN: t("Meals", "टिफ़िन"),
              FOOD_SNACKS: t("Snacks", "नाश्ता"),
              HANDICRAFT: t("Craft", "हस्तशिल्प"),
              TAILORING: t("Tailoring", "सिलाई"),
              RETAIL_KIRANA: t("Grocery", "किराना"),
              BEAUTY: t("Beauty", "सौंदर्य"),
            })}
          </div>
          <h2 className="text-lg font-semibold">
            {t(
              "Start with one product or service",
              "एक उत्पाद या सेवा से शुरू करें",
            )}
          </h2>
          <div className="grid gap-4 sm:grid-cols-3">
            {text("item", t("Item or service", "उत्पाद या सेवा"))}
            {num(
              "price",
              t("Selling price ₹", "बिक्री मूल्य ₹"),
              0.01,
              1000000,
              0.01,
            )}
            {num(
              "cost",
              t("Cost per unit ₹", "प्रति इकाई लागत ₹"),
              0,
              1000000,
              0.01,
            )}
            {num(
              "stock",
              t("Available units or slots now", "उपलब्ध इकाइयाँ या स्लॉट"),
              0,
              100000,
            )}
            {num(
              "target",
              t("Daily sales target in units", "दैनिक लक्ष्य (इकाइयाँ)"),
              1,
              10000,
            )}
            {num("minutes", t("Minutes per unit", "प्रति इकाई मिनट"), 0, 600)}
            {num(
              "hours",
              t("Work hours per day", "रोज़ के घंटे"),
              0.5,
              16,
              0.5,
            )}
            {num("days", t("Work days per month", "महीने में दिन"), 1, 31)}
            {drop("loan", t("Loan plans", "ऋण"), {
              none: t("None", "नहीं"),
              small: t("Small loan", "छोटा ऋण"),
              scheme: t("Scheme", "योजना"),
            })}
            {num(
              "savings",
              t("Cash available ₹", "उपलब्ध राशि ₹"),
              0,
              20000000,
              0.01,
            )}
            {num(
              "setup",
              t("Setup still to pay ₹", "बाकी शुरुआती लागत ₹"),
              0,
              20000000,
              0.01,
            )}
            {num(
              "fixed",
              t("Monthly overhead ₹", "मासिक खर्च ₹"),
              0,
              20000000,
              0.01,
            )}
          </div>
          <div className="flex gap-3">
            <button type="button" className={alt} onClick={() => setStage(0)}>
              {t("Back", "पीछे")}
            </button>
            <button className={primary} disabled={preview.isPending}>
              {t("Review numbers", "आँकड़े जाँचें")}
            </button>
          </div>
        </form>
        {stage === 2 && preview.data && (
          <section className={panel}>
            <h1 className="text-2xl font-bold">
              {String(preview.data.data.name)} ·{" "}
              {t("Check before opening", "शुरू करने से पहले जाँचें")}
            </h1>
            <p>
              {String(preview.data.data.item)} ·{" "}
              {money(Number(preview.data.data.price))} ×{" "}
              {String(preview.data.data.target)} {t("per day", "प्रतिदिन")} ·{" "}
              {String(preview.data.data.stock)}{" "}
              {t("available now", "अभी उपलब्ध")}
            </p>
            <p>
              {t("Cash after setup", "शुरुआत के बाद राशि")}{" "}
              <strong>{money(preview.data.result.remaining)}</strong>
            </p>
            <p>
              {t(
                "Monthly estimate at target, after entered costs",
                "लक्ष्य पर दर्ज लागत के बाद मासिक अनुमान",
              )}{" "}
              <strong>{money(preview.data.result.monthly)}</strong>
            </p>
            {preview.data.result.warnings.map((w) => (
              <p key={w} role="alert" className="rounded-xl bg-amber-50 p-3">
                {w}
              </p>
            ))}
            <p>
              {t(
                "Creates a local workspace. No registration, payment or public post.",
                "स्थानीय कार्यक्षेत्र बनेगा। कोई पंजीकरण, भुगतान या प्रकाशन नहीं।",
              )}
            </p>
            <div className="flex gap-3">
              <button
                className={alt}
                disabled={save.isPending}
                onClick={() => setStage(1)}
              >
                {t("Edit", "बदलें")}
              </button>
              <button
                className={primary}
                disabled={save.isPending}
                onClick={() => save.mutate()}
              >
                {t("Confirm and open business", "पुष्टि करके व्यवसाय खोलें")}
              </button>
            </div>
          </section>
        )}
        {stage === 3 && (
          <section className={panel}>
            <h1 className="text-3xl font-bold">{active?.name}</h1>
            <p>{active?.description}</p>
            {save.data && save.data.status !== "done" && (
              <p role="alert">Plan build incomplete. Open the plan to retry.</p>
            )}
            <div className="flex flex-wrap gap-3">
              <Link className={primary} to={`/studio/${opened}/summary`}>{t("Summary", "सारांश")}</Link>
              <Link className={alt} to={`/studio/${opened}/orders`}>
                {t("Orders & cash", "ऑर्डर और नकद")}
              </Link>
              <Link className={alt} to="/home">
                {t("Open launch kit", "बिज़नेस किट")}
              </Link>
              <Link className={alt} to={`/studio/${opened}`}>
                {t("Business plan", "व्यवसाय योजना")}
              </Link>
              <Link className={alt} to="/checks">
                {t("Compare sales to plan", "लक्ष्य से तुलना")}
              </Link>
              <Link className={alt} to="/whatif">
                {t("Test a change", "बदलाव आज़माएँ")}
              </Link>
            </div>
            <p className="whitespace-pre-wrap">{active?.brief}</p>
            <button className={alt} onClick={() => location.reload()}>
              {t("My businesses", "मेरे व्यवसाय")}
            </button>
          </section>
        )}
        {failure && (
          <p className="rounded-xl bg-red-50 p-4 text-red-900" role="alert">
            {failure.message}
          </p>
        )}
      </div>
    </main>
  );
}

import { useState } from "react";
import { MicButton } from "../../components/MicButton";
import { runtimeApi } from "../../lib/api/runtime";
import { useQuery, useMutation } from "@tanstack/react-query";
import { useSession } from "../../lib/session";
import { Link } from "react-router-dom";
import { useConfig } from "../../lib/api/queries";
import { api } from "../../lib/api";
import type { Business, PatchView } from "../../lib/api/types";
import { formatPaise } from "../../lib/i18n/format";
import { readChange, type Field } from "./changeIntent";

const action = "rounded-lg bg-green-700 px-4 py-3 font-semibold text-white disabled:opacity-50 hover:bg-green-800";
const secondary = "rounded-lg border border-gray-300 bg-white px-3 py-2 text-sm font-medium hover:bg-green-50 disabled:opacity-50";
type Preview = ReturnType<typeof readChange> & {patch: PatchView};
const money = (n: number) => formatPaise(n, "en");

export function PlanAssistant({business: b, busy, failed, rebuild, technical}: {
  business: Business; busy: boolean; failed: boolean; rebuild: () => Promise<void>; technical: () => void;
}) {
  const [askAI, setAskAI] = useState(false);
  const available = useConfig().data?.plan_assistant;
  const voice = useQuery({queryKey:["office","voice"],queryFn:runtimeApi.voice,staleTime:Infinity,retry:false});
  const language = useSession(s=>s.language);
  const active = useSession(s => s.businessId);
  const [text, setText] = useState("");
  const [field, setField] = useState<Field>();
  const [index, setIndex] = useState(0);
  const [preview, setPreview] = useState<Preview>();
  const [last, setLast] = useState<{change: Preview; version: number; cash?: number}>();
  const [warningOK, setWarningOK] = useState(false);
  const [error, setError] = useState("");
  const state = b.state;
  const current = b.latest_build?.version === b.version && !b.latest_build.stats.superseded ? b.latest_build : null;
  const cash = current?.derived.runway?.cash_after_start;
  const cost = current?.derived.startup_budget?.total;
  const savings = state.money.savings?.value;
  const projected = preview?.field === "savings" && cost != null ? preview.value - cost : undefined;
  const product = state.products[index];
  const items = [["savings","Savings"],["price","Selling price"],["daily","Daily target"]] as const;
  const stale = preview && preview.patch.base_version !== b.version;
  const prepare = useMutation({
    mutationFn: async () => {
      let category = field;
      if (!category && askAI && available) {
        const sanitized = text.replace(/[0-9०-९][0-9०-९,.]*/g, "AMOUNT");
        if (sanitized.split("AMOUNT").length !== 2) throw Error("Give one amount at a time.");
        const {field: result} = await api.planIntent(b.business_id, sanitized);
        if (result === "unknown") throw Error("I couldn’t tell which figure you meant. Choose a topic above.");
        category = result;
      }
      const change = readChange(text, state, index, category);
      const patch = await api.proposePatch(b.business_id, {base_version:b.version, ops:[change.op], source:"form", rationale:"Business plan assistant"});
      return {...change, patch};
    },
    onSuccess: p => { setPreview(p); setWarningOK(false); setError(""); },
    onError: e => setError(e instanceof Error && e.name === "Error" && !("status" in e) ? e.message : "I couldn’t prepare that change. Check the amount and try again."),
  });
  const decide = useMutation({
    mutationFn: async (yes: boolean) => {
      const change = preview!;
      const result = await api.decide(change.patch.patch_id, {decision: yes ? "approve" : "reject", confirm_warnings:warningOK});
      setPreview(undefined);
      setError("");
      if (!yes) return;
      setLast({change, version:result.new_version!, cash});
      setText(""); setField(undefined); setAskAI(false);
      await rebuild();
    },
    onError: () => setError("I couldn’t confirm the update. Reload the plan to check the latest amounts before trying again."),
  });
  const locked = busy || prepare.isPending || decide.isPending;
  const done = last && last.version === b.version && current && !locked;
  return <section className="mx-auto max-w-6xl text-slate-900">
    <div className="mb-5 flex flex-wrap items-center justify-between gap-3">
      <h1 className="text-2xl font-bold">{state.founder.alias ? state.founder.alias + "’s business plan" : "Your business plan"}</h1>
      <button className={secondary} disabled={locked || !!preview} onClick={technical}>Technical details</button>
    </div>
    <div className="mb-5 flex flex-wrap justify-between gap-5 rounded-xl bg-slate-900 p-5 text-white">
      <div>Available savings<strong className="block text-2xl">{savings == null ? "Not set" : money(savings)}</strong></div>
      <div>Startup costs<strong className="block text-2xl">{cost == null ? "—" : money(cost)}</strong></div>
      <div>{cash != null && cash < 0 ? "Funding gap" : "Cash left after setup"}<strong className={cash != null && cash < 0 ? "block text-2xl text-amber-300" : "block text-2xl text-teal-300"}>{cash == null ? "—" : money(Math.abs(cash))}</strong></div>
    </div>
    <div className="grid gap-5 lg:grid-cols-[1.2fr_1fr]">
      <div className="rounded-xl border border-green-200 bg-green-50 p-6">
        <h2 className="text-xl font-bold">Plan assistant</h2>
        {!preview ? <form onSubmit={e=>{e.preventDefault(); if (!locked && text.trim()) prepare.mutate();}}>
          <p className="mt-2">Tell me one change, or pick a topic and enter just the new number.</p>
          <div className="my-4 flex flex-wrap gap-2">{items.map(([id,label])=>
            <button type="button" key={id} className={secondary + " aria-pressed:ring-2 aria-pressed:ring-green-700"} aria-pressed={field===id} disabled={locked || (id!=="savings" && !product)}
              onClick={()=>{setField(field===id?undefined:id);setText("");setError("");}}>{label}</button>)}</div>
          {state.products.length > 1 && field!=="savings" && <label>Product<select className="mb-3 block w-full rounded border bg-white p-2" value={index} disabled={locked} onChange={e=>setIndex(Number(e.target.value))}>
            {state.products.map((p,i)=><option key={p.id} value={i}>{p.name.en || p.name.hi || p.id}</option>)}</select></label>}
          <label className="block font-semibold">{field==="daily"?"New daily target in units":field==="price"?"New selling price in ₹":field==="savings"?"New savings total in ₹":"What changed?"}
            <input className="my-2 block w-full rounded-lg border border-gray-300 bg-white p-3 font-normal" value={text} maxLength={240} disabled={locked}
              inputMode={field==="daily"?"numeric":field?"decimal":"text"} placeholder={field?"Enter a number":"My savings are now ₹25,000"} onChange={e=>{setText(e.target.value);setError("");}}/>
          </label>
          {!field && <p className="mb-4 text-sm text-gray-600">Try “Reduce savings by ₹5,000” or “मेरी बचत अब 25000 है”.</p>}
          {!field && available && <label className="mb-3 block text-sm">
            <input type="checkbox" disabled={locked} checked={askAI} onChange={e=>setAskAI(e.target.checked)}/> Use AI to understand my wording
            <span className="block text-gray-600">Sends this sentence to Kilo through FreeLLMAPI with digits hidden. Leave out names and private details.</span>
          </label>}
          <button className={action} disabled={locked || !text.trim()}>{prepare.isPending?"Checking…":"Preview change"}</button>
          <p className="mt-3 text-sm">Your plan stays the same until you confirm.</p>
        </form> : <div className="mt-4" aria-live="polite">
          <p className="font-semibold">{preview.label}</p>
          <p className="my-3 text-2xl">{preview.before} → <strong>{preview.after}</strong></p>
          {projected != null && <p>{projected < 0 ? "You would be short by " : "After setup you would have "}<strong>{money(Math.abs(projected))}</strong>{projected<0?".":" left."}</p>}
          {preview.patch.warnings.length>0 && <div className="my-3 rounded bg-amber-100 p-3">
            {preview.patch.warnings.map(w=><p key={w.path+w.code}>{w.message}</p>)}
            <label><input type="checkbox" checked={warningOK} onChange={e=>setWarningOK(e.target.checked)}/> I’ve reviewed these warnings</label></div>}
          {stale && <p role="alert">The plan changed. Review the latest figures first.</p>}
          <div className="mt-4 flex flex-wrap gap-3">
            <button className={action} disabled={locked || stale || (!!preview.patch.warnings.length && !warningOK)} onClick={()=>decide.mutate(true)}>Confirm and update</button>
            <button className={secondary} disabled={locked} onClick={()=>decide.mutate(false)}>Cancel</button>
          </div>
        </div>}
        {!preview && !locked && voice.data?.whisper_available && typeof MediaRecorder !== "undefined" && (
          <div className="mt-4 flex items-center gap-4 border-t border-green-200 pt-4">
            <MicButton onClip={async clip=>{
              const heard = await runtimeApi.transcribe(clip, language);
              if (!heard.text.trim()) throw Error("No speech detected");
              setField(undefined); setAskAI(false); setText(heard.text.trim()); setError("");
            }}/>
            <p className="flex-1 text-sm">Or speak in {language==="hi"?"Hindi":"English"}. Check the words above before you preview. Audio stays on this computer.</p>
          </div>
        )}
        {error && <p className="mt-3 text-red-800" role="alert">{error}</p>}
      </div>
      <div aria-live="polite" className="rounded-xl border border-gray-200 p-6">
        <h2 className="mb-4 text-xl font-bold">{locked?"Checking your plan…":done?"Plan updated":"Your plan at a glance"}</h2>
        {done && <p className="mb-4 rounded-lg bg-green-50 p-3">{last.change.label} changed from {last.change.before} to <strong>{last.change.after}</strong>.</p>}
        {cash!=null && cost!=null && savings!=null && <>
          <p className="mb-3">{money(savings)} in savings − {money(cost)} for setup = <strong>{money(Math.abs(cash))} {cash<0?"short":"left"}</strong>.</p>
          {done && last.cash!=null && last.cash!==cash && <p className="mb-3">Your cash after setup {cash<last.cash?"fell":"rose"} by {money(Math.abs(last.cash-cash))}.</p>}
          <p>{cash<0?"Your savings do not cover the setup costs. Review your equipment budget before committing.":"Your savings cover the listed setup costs. The amount left is cash you can use for running expenses."}</p>
        </>}
        {product && <p className="mt-4 font-semibold">{product.name.en || product.name.hi || product.id}</p>}
        {product?.price && <p>Selling price: {money(product.price.value)}</p>}
        {product && state.plan.daily_units[product.id] && <p>Daily target: {state.plan.daily_units[product.id]?.value} units</p>}
        {failed && <p role="alert">The calculation failed. Check your saved values and retry.</p>}
        {!locked && (!current || failed) && <button className={secondary+" mt-4"} disabled={!!preview} onClick={()=>void rebuild()}>Calculate plan</button>}
        {!locked && cash==null && b.missing_fields.length>0 && <p className="mt-4">Some business details are missing. {active===b.business_id && <Link className="underline" to="/talk">Complete your plan</Link>}</p>}
        {done && <p className="mt-4 text-sm text-gray-600">Rechecked {current.stats.rebuilt} steps and reused {current.stats.reused} unchanged results.</p>}
      </div>
    </div>
  </section>;
}


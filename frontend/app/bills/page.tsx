"use client";
import { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { BillSources } from "@/components/BillSources";
import { CalendarDays, Check, ChevronLeft, ChevronRight, Plus, Pencil, RotateCcw, Trash2 } from "lucide-react";
import { api, type BillDraft, type BillFrequency, type BillOccurrence, type BillsPage, type TrackedTransaction } from "@/lib/api";
import { formatMoney as money } from "@/lib/money-presentation";

const frequencies: BillFrequency[] = ["once", "weekly", "monthly", "yearly"];
const input = "w-full min-w-0 rounded-xl border border-line bg-white px-3 py-2.5 text-sm text-ink focus:border-accent focus:outline-none focus:ring-2 focus:ring-accent-soft";
const action = "inline-flex items-center justify-center gap-2 rounded-full bg-dark px-4 py-2.5 text-sm font-semibold text-white disabled:opacity-50";
const secondary = "inline-flex items-center justify-center gap-1.5 rounded-full border border-line px-3 py-2 text-xs font-medium hover:bg-bg disabled:opacity-50";
const localDay = (dayOffset = 0) => {
  const d = new Date(); d.setDate(d.getDate() + dayOffset);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2,"0")}-${String(d.getDate()).padStart(2,"0")}`;
};
const dateLabel = (d: string) => new Date(d + "T12:00:00").toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric" });
const defaultDraft = (): BillDraft => ({payee: "", amount: "", currency: "USD", first_due_date: localDay(7), frequency: "monthly", notes: ""});
const statusName: Record<BillOccurrence["status"], string> = { overdue: "Overdue", due_today: "Due today", upcoming: "Upcoming", paid: "Paid", skipped: "Skipped" };
const tone = (state: BillOccurrence["status"]) => state === "overdue" ? "text-act bg-act-soft" : state === "paid" ? "text-good bg-good-soft" : "text-muted bg-bg";

type LoadResult = { key: string; data: BillsPage | null; error: string };
function BillFields({ value, setValue }: { value: BillDraft; setValue: (v: BillDraft) => void }) {
  const set = <K extends keyof BillDraft>(key: K, val: BillDraft[K]) => setValue({ ...value, [key]: val });
  return <div className="grid gap-3 sm:grid-cols-2">
    <label className="text-xs font-semibold">Payee<input required maxLength={120} value={value.payee} onChange={e => set("payee", e.target.value)} className={input + " mt-1"} placeholder="Rent, utilities, internet…" /></label>
    <label className="text-xs font-semibold">Expected amount (no sign)
      <span className="mt-1 flex items-stretch"><span aria-hidden="true" className="flex w-11 shrink-0 items-center justify-center rounded-l-xl border border-r-0 border-line bg-act-soft text-lg font-bold text-act">−</span><input required inputMode="decimal" pattern="[0-9]+(\.[0-9]{1,2})?" value={value.amount} onChange={e => set("amount", e.target.value)} className={input + " rounded-l-none"} placeholder="125.00" aria-label="Expected amount (no sign)" /></span>
    </label>
    <label className="text-xs font-semibold">First due date<input required type="date" value={value.first_due_date} onChange={e => set("first_due_date", e.target.value)} className={input + " mt-1"} /></label>
    <label className="text-xs font-semibold">Repeat<select className={input + " mt-1"} value={value.frequency} onChange={e => set("frequency",e.target.value as BillFrequency)}>{frequencies.map(f=><option key={f} value={f}>{f === "once" ? "One time" : f[0].toUpperCase()+f.slice(1)}</option>)}</select></label>
    <label className="text-xs font-semibold">Currency<input maxLength={3} pattern="[A-Z]{3}" required className={input + " mt-1"} value={value.currency} onChange={e => set("currency",e.target.value.toUpperCase())} /></label>
    <label className="text-xs font-semibold">Notes (optional)<input maxLength={500} className={input + " mt-1"} value={value.notes} onChange={e => set("notes",e.target.value)} placeholder="Payment website, invoice details…" /></label>
  </div>;
}

type BillView = "confirmed" | "predicted" | "history" | "manual";

export default function BillsPage() {
  const [view, setView] = useState<BillView>("confirmed");
  const [draft,setDraft] = useState<BillDraft>(defaultDraft);
  const [editId,setEditId] = useState<string | null>(null);
  const [editDraft,setEditDraft] = useState<BillDraft>(defaultDraft);
  const [showArchived,setShowArchived] = useState(false);
  const [start,setStart] = useState(() => localDay(-60));
  const [end,setEnd] = useState(() => localDay(90));
  const [offset,setOffset] = useState(0);
  const [asOf] = useState(() => localDay());
  const [reload,setReload] = useState(0);
  const [loaded,setLoaded] = useState<LoadResult | null>(null);
  const [error,setError] = useState("");
  const [success,setSuccess] = useState("");
  const [busy,setBusy] = useState(false);
  const [paying,setPaying] = useState<BillOccurrence | null>(null);
  const [payAmount,setPayAmount] = useState("");
  const [txKey,setTxKey] = useState("");
  const [transactions,setTransactions] = useState<TrackedTransaction[]>([]);
  const [loadingTransactions,setLoadingTransactions] = useState(false);
  const params = useMemo(() => ({ from_date: start, through_date: end, include_archived: showArchived, as_of: asOf, limit: 100, offset }), [start,end,showArchived,offset,asOf]);
  const requestKey = JSON.stringify(params) + ":" + reload;
  useEffect(() => {
    let alive = true;
    api.bills(params).then(data => { if (alive) setLoaded({key: requestKey,data,error:""}); })
      .catch(e => { if (alive) setLoaded({key:requestKey,data:null,error:e instanceof Error ? e.message : "Unable to load bills"}); });
    return () => { alive = false; };
  },[params,requestKey]);
  const fetching = loaded?.key !== requestKey;
  const page = fetching ? null : loaded?.data;
  const loadError = fetching ? "" : loaded?.error;
  const indexed = useMemo(() => new Map(page?.bills.map(b=>[b.id,b]) ?? []),[page]);
  const pending = page?.occurrences.filter(o=>o.status==="overdue"||o.status==="due_today"||o.status==="upcoming") ?? [];
  const overdue = pending.filter(o=>o.status==="overdue");

  async function mutate(op: () => Promise<unknown>, message: string, after?: () => void) {
    setBusy(true); setError(""); setSuccess("");
    try { await op(); setReload(v=>v+1); setSuccess(message); after?.(); }
    catch(e) { setError(e instanceof Error ? e.message : "Unable to save changes"); }
    finally { setBusy(false); }
  }
  function startPaying(occurrence: BillOccurrence) {
    setPaying(occurrence); setPayAmount(occurrence.amount); setTxKey("");
    setLoadingTransactions(true);
    void api.trackedTransactions({limit:100}).then(result=>setTransactions(result.transactions))
      .catch(()=>setTransactions([])).finally(()=>setLoadingTransactions(false));
  }
  const matches = paying ? transactions.filter(t=>!t.pending && t.amount.startsWith("-") && t.currency === paying.currency) : [];

  return <div className="space-y-6">
    <div className="flex flex-wrap items-start justify-between gap-3">
      <div><p className="text-xs font-medium text-muted">Phase 1 · Milestone 2</p><h1 className="text-[28px] font-bold">Bills & due dates</h1><p className="mt-1 text-sm text-muted">See provider-reported obligations separately from predictions and manually tracked schedules.</p></div>
      <Link href="/activity" className={secondary}>View Activity</Link>
    </div>
    <p className="rounded-xl border border-line bg-bg p-3 text-xs text-muted">Bill tracking is informational. Marking paid does <strong>not</strong> send money, create an expense, or change your bank balance. Link an existing transaction if you already recorded a payment. There are no push or email reminders yet.</p>
    {error && <p role="alert" className="rounded-xl bg-act-soft p-3 text-sm text-act">{error}</p>}
    {success && <p role="status" className="rounded-xl bg-good-soft p-3 text-sm text-good">{success}</p>}
    <nav aria-label="Bill view" className="flex flex-wrap gap-2" role="tablist">
      {([ ["confirmed", "Confirmed bills"], ["predicted", "Predicted charges"], ["history", "Utility history"], ["manual", "Manual bills"] ] as const).map(([id,title]) =>
        <button key={id} type="button" role="tab" aria-selected={view===id}
          className={view===id ? action : secondary} onClick={()=>setView(id)}>{title}</button>)}
    </nav>
    {view!=="manual" && <BillSources view={view} />}
    {view==="manual" && <>
    <section className="card space-y-4 p-5 sm:p-6" aria-label="Create manual bill">
      <div className="flex items-center gap-2"><Plus size={20} /><h2 className="text-lg font-bold">Add a manually tracked bill</h2></div>
      <form onSubmit={e=>{e.preventDefault();void mutate(()=>api.createBill(draft),"Bill added.",()=>setDraft(defaultDraft()));}} className="space-y-3">
        <BillFields value={draft} setValue={setDraft}/>
        <button type="submit" disabled={busy} className={action}><Plus size={16}/> Add bill</button>
      </form>
    </section>
    <section className="card space-y-4 p-5 sm:p-6" aria-label="Bill schedules">
      <div className="flex flex-wrap items-center justify-between gap-2"><h2 className="text-lg font-bold">Manually tracked bill schedules</h2><label className="flex items-center gap-2 text-xs text-muted"><input type="checkbox" checked={showArchived} onChange={e=>{setShowArchived(e.target.checked);setOffset(0);}}/> Show archived</label></div>
      {fetching && <p role="status" className="text-sm text-muted">Loading bill schedules…</p>}
      {loadError && <p role="alert" className="text-sm text-act">{loadError}</p>}
      {page && page.bills.length===0 && <div className="rounded-xl border border-dashed border-line p-6 text-sm text-muted">No bill schedules yet. Add rent, utilities, or another payment obligation above.</div>}
      {page && <div className="space-y-3">{page.bills.map(b=><div key={b.id} className="rounded-xl border border-line p-4">
        <div className="flex flex-wrap items-start justify-between gap-3"><div><p className="font-semibold">{b.payee}</p><p className="text-xs text-muted">{b.frequency === "once" ? "One-time" : b.frequency} · Starts {dateLabel(b.first_due_date)} · {b.status}{b.notes ? ` · ${b.notes}` : ""}</p></div><p className="font-bold tabular-nums text-act">{money("-"+b.amount,b.currency,true)}</p></div>
        <div className="mt-3 flex flex-wrap gap-2"><button type="button" className={secondary} disabled={busy} onClick={()=>{setEditId(editId===b.id?null:b.id);setEditDraft({payee:b.payee,amount:b.amount,currency:b.currency,first_due_date:b.first_due_date,frequency:b.frequency,notes:b.notes});}}><Pencil size={14}/> {editId===b.id?"Cancel edit":"Edit"}</button>
          <button type="button" className={secondary} disabled={busy} onClick={()=>void mutate(()=>api.updateBill(b.id,{status:b.status==="archived"?"active":"archived"}),b.status==="archived"?"Bill restored.":"Bill archived.")}>{b.status==="archived"?"Restore":"Archive"}</button>
          <button type="button" className={secondary+" text-act"} disabled={busy} onClick={()=>{if(window.confirm("Delete this bill schedule? Bills with payment history must be archived instead."))void mutate(()=>api.deleteBill(b.id),"Bill removed.");}}><Trash2 size={14}/> Delete</button></div>
        {editId===b.id && <form className="mt-4 space-y-3 rounded-xl bg-bg p-3" onSubmit={e=>{e.preventDefault();void mutate(()=>api.updateBill(b.id,editDraft),"Bill updated.",()=>setEditId(null));}}><BillFields value={editDraft} setValue={setEditDraft}/><p className="text-xs text-muted">After a bill has confirmation history, its recurrence and currency cannot be changed. Archive it and add a new schedule instead.</p><button type="submit" className={action} disabled={busy}><Check size={15}/> Save changes</button></form>}
      </div>)}</div>}
      {page && <div className="flex items-center justify-between gap-3"><button type="button" className={secondary} disabled={offset===0} onClick={()=>setOffset(Math.max(0,offset-100))}><ChevronLeft size={14}/> Previous</button><p className="text-xs text-muted">Bills {offset+1}–{offset+page.bills.length}</p><button type="button" className={secondary} disabled={page.next_offset===null} onClick={()=>setOffset(page.next_offset ?? offset)} >Next <ChevronRight size={14}/></button></div>}
    </section>
    <section className="card space-y-4 p-5 sm:p-6" aria-label="Bill due dates">
      <div className="flex items-center gap-2"><CalendarDays size={20}/><h2 className="text-lg font-bold">Manual due dates & payment status</h2></div>
      <div className="grid gap-3 sm:grid-cols-2"><label className="text-xs font-semibold">From<input type="date" className={input+" mt-1"} value={start} onChange={e=>{setStart(e.target.value);setOffset(0);}} /></label><label className="text-xs font-semibold">Through<input type="date" className={input+" mt-1"} value={end} onChange={e=>{setEnd(e.target.value);setOffset(0);}} /></label></div>
      {page && <><div className="flex flex-wrap gap-3 text-xs text-muted"><span><strong className="text-act">{overdue.length} overdue</strong> in selected window</span><span>{pending.length} unpaid in selected window</span><span>{page.occurrences.filter(o=>o.status==="paid").length} marked paid</span></div>
        {page.occurrences.length===0 && <p className="text-sm text-muted">No due dates in this window. Adjust dates or add a bill.</p>}
        <div className="divide-y divide-line">{page.occurrences.map(o=><div key={o.bill_id+":"+o.due_date} className="py-3">
          <div className="flex flex-wrap items-center justify-between gap-3"><div><p className="font-semibold">{o.payee}</p><p className="text-xs text-muted">{dateLabel(o.due_date)} · <span className={`rounded-full px-2 py-0.5 ${tone(o.status)}`}>{statusName[o.status]}</span>{o.transaction_key ? (o.link_missing ? " · Linked transaction no longer exists" : " · Linked to Activity") : ""}</p></div>
            <div className="flex items-center gap-3"><p className="font-semibold tabular-nums text-act">{money("-"+(o.paid_amount??o.amount),o.currency,true)}</p>
              {indexed.get(o.bill_id)?.status==="active" && (o.status==="paid"||o.status==="skipped" ? <button type="button" className={secondary} disabled={busy} onClick={()=>void mutate(()=>api.setBillOccurrence(o.bill_id,o.due_date,{status:"unpaid"}),"Confirmation removed.")}><RotateCcw size={14}/> Undo</button> : <><button type="button" className={secondary} disabled={busy} onClick={()=>startPaying(o)}><Check size={14}/> Mark paid</button><button type="button" className={secondary} disabled={busy} onClick={()=>void mutate(()=>api.setBillOccurrence(o.bill_id,o.due_date,{status:"skipped"}),"Due date skipped.")}>Skip</button></>)}
            </div></div>
          {paying?.bill_id===o.bill_id && paying.due_date===o.due_date && <form className="mt-3 space-y-3 rounded-xl bg-bg p-4" onSubmit={e=>{e.preventDefault();void mutate(()=>api.setBillOccurrence(o.bill_id,o.due_date,{status:"paid",paid_amount:payAmount,transaction_key:txKey||null}),"Marked as paid (no money was moved).",()=>setPaying(null));}}>
            <p className="text-sm font-semibold">Confirm payment for {o.payee}</p>
            <label className="block text-xs font-semibold">Amount paid<input className={input+" mt-1"} required inputMode="decimal" pattern="[0-9]+(\.[0-9]{1,2})?" value={payAmount} onChange={e=>setPayAmount(e.target.value)} /></label>
            <label className="block text-xs font-semibold">Link existing outgoing transaction (optional)
              <select className={input+" mt-1"} value={txKey} onChange={e=>{setTxKey(e.target.value);const found=matches.find(t=>`${t.source}:${t.id}`===e.target.value);if(found)setPayAmount(found.amount.substring(1));}}>
                <option value="">No transaction link — confirmation only</option>{matches.map(t=><option key={t.source+":"+t.id} value={t.source+":"+t.id}>{t.date} · {t.name} · {money(t.amount,t.currency,true)} · {t.account_name}</option>)}
              </select>
            </label>
            <p className="text-xs text-muted">{loadingTransactions?"Loading recent outgoing transactions…":"Showing up to 100 recent transactions. If a payment isn't listed, you can still confirm it without a link."} This does not record a new expense.</p>
            <div className="flex gap-2"><button type="submit" disabled={busy} className={action}>Confirm paid</button><button type="button" className={secondary} onClick={()=>setPaying(null)}>Cancel</button></div>
          </form>}
        </div>)}</div>
      </>}
    </section>
    </>}
  </div>;
}

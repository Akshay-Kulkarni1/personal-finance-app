"use client";
import Script from "next/script";
import { useCallback, useEffect, useState } from "react";
import { api, type BillsSourceFeed, type BillsSourceOverview, type SourceBill } from "@/lib/api";
import { formatMoney } from "@/lib/money-presentation";

const secondary = "rounded-full border border-line px-3 py-2 text-xs font-semibold disabled:opacity-50";
const primary = "rounded-full bg-dark px-4 py-2 text-xs font-semibold text-white disabled:opacity-50";
const field = "w-full rounded-xl border border-line bg-white px-3 py-2 text-sm";
const sourceName: Record<SourceBill["provider"], string> = {
  plaid_liabilities: "Plaid Liabilities", plaid_recurring: "Plaid Recurring",
  utilityapi: "UtilityAPI", spinwheel: "Spinwheel",
};
function sourceDate(timestamp: number | null) {
  return timestamp ? new Date(timestamp * 1000).toLocaleString() : "Not yet synced";
}
function RecordList({items,kind,checkedAt}: {items:SourceBill[];kind:SourceBill["kind"];checkedAt:number|null}) {
  if (!items.length) return <p className="rounded-xl border border-dashed border-line p-4 text-sm text-muted">{kind === "confirmed" ? "No provider-reported amounts and due dates yet. Connect a provider or refresh an existing source." : kind === "predicted" ? "No recurring-charge predictions yet. Discover them from an eligible Plaid connection." : "No incomplete provider records."}</p>;
  return <div className="divide-y divide-line">
    {items.map(item => <article key={item.id} className="flex flex-wrap items-start justify-between gap-4 py-4">
      <div className="min-w-0 flex-1">
        <p className="font-semibold">{item.payee}</p>
        <p className="text-xs text-muted">{sourceName[item.provider]} · {item.sandbox ? "Sandbox / test data" : "Provider-reported data"}</p>
        <p className="mt-1 text-xs text-muted">{kind === "predicted" ? "Predicted next charge" : "Provider due date"}: {item.due_date ?? "Not supplied"} · {item.amount_role.replaceAll("_"," ")}</p>
        {item.statement_date && <p className="text-xs text-muted">Statement {item.statement_date}</p>}
        <p className="text-xs text-muted">Last retrieved {sourceDate(item.last_success_at)}</p>
        {item.last_success_at !== null && checkedAt !== null && checkedAt - item.last_success_at > 48*3600 && <p className="text-xs text-act">Data may be stale; refresh the connection before relying on it.</p>}
      </div>
      <div className="text-right">
        <p className="font-bold tabular-nums text-act">{item.amount === null ? "Amount unavailable" : `${kind === "predicted" ? "~" : ""}${formatMoney("-"+item.amount,item.currency || "USD",true)}`}</p>
        <p className="text-xs text-muted">{kind === "predicted" ? "Estimate, not an actual bill" : kind === "confirmed" ? "Reported obligation" : "Missing provider data"}</p>
      </div>
    </article>)}
  </div>;
}
export function BillSources({view}: {view:"confirmed"|"predicted"}) {
  const [overview,setOverview] = useState<BillsSourceOverview|null>(null);
  const [feed,setFeed] = useState<BillsSourceFeed|null>(null);
  const [checkedAt,setCheckedAt] = useState<number|null>(null);
  const [bankId,setBankId] = useState("");
  const [sdkReady,setSdkReady] = useState(false);
  const [phone,setPhone] = useState("");
  const [dob,setDob] = useState("");
  const [consent,setConsent] = useState(false);
  const [smsCode,setSmsCode] = useState("");
  const [verifying,setVerifying] = useState<string|null>(null);
  const [busy,setBusy] = useState(false);
  const [error,setError] = useState("");
  const [notice,setNotice] = useState("");
  const [formUrl,setFormUrl] = useState("");
  const refresh = useCallback(async () => {
    const [o, f] = await Promise.all([api.billSources(),api.billSourcesFeed()]);
    setOverview(o);setFeed(f);setCheckedAt(Math.floor(Date.now()/1000));setBankId(old=>old || o.bank_connections[0]?.id || "");
  },[]);
  useEffect(()=>{ let alive=true;
    Promise.all([api.billSources(),api.billSourcesFeed()]).then(([o,f])=>{
      if(alive){setOverview(o);setFeed(f);setCheckedAt(Math.floor(Date.now()/1000));setBankId(o.bank_connections[0]?.id||"");}
    }).catch(()=>{if(alive)setError("Unable to load provider billing data.");});
    return ()=>{alive=false;};
  },[]);
  // Clock access belongs in effects/callbacks, never in React render.
  // Refresh once a minute so an open tab can recognize a newly stale provider feed.
  useEffect(() => {
    const interval = window.setInterval(() => setCheckedAt(Math.floor(Date.now()/1000)), 60_000);
    return () => window.clearInterval(interval);
  }, []);
  async function run(action:()=>Promise<unknown>,success:string){
    setBusy(true);setError("");setNotice("");
    try {await action();await refresh();setNotice(success);}catch(e){setError(e instanceof Error?e.message:"Provider operation failed");}
    finally {setBusy(false);}
  }
  async function plaidConsent(){
    if(!sdkReady || !bankId || !window.Plaid){setError("Plaid Link is not ready or no bank is selected.");return;}
    setBusy(true);setError("");
    try {
      const {link_token}=await api.plaidLiabilitiesConsent(bankId);
      const link=window.Plaid.create({token:link_token,
        onSuccess:()=>{void run(()=>api.plaidLiabilitiesSync(bankId),"Liabilities synced with your consent.");link.destroy?.();},
        onExit:()=>{setBusy(false);link.destroy?.();},
      });
      link.open();
    } catch(e){setError(e instanceof Error?e.message:"Unable to request Liabilities access");setBusy(false);}
  }
  async function createUtilityForm(){
    await run(async()=>{const r=await api.utilityAuthorizationForm();setFormUrl(r.authorization_url);},"Open the UtilityAPI authorization form and finish authorization with your utility provider.");
  }
  async function connectSpinwheel(){
    await run(async()=>{const result=await api.spinwheelConnect(phone,dob,consent);setVerifying(result.connection_id);setPhone("");setDob("");setConsent(false);},"Check your phone for the Spinwheel verification code.");
  }
  const utilityLinks=overview?.connections.filter(c=>c.provider==="utilityapi")||[];
  const spinwheelLinks=overview?.connections.filter(c=>c.provider==="spinwheel")||[];
  return <div className="space-y-5">
    <Script src="https://cdn.plaid.com/link/v2/stable/link-initialize.js" strategy="afterInteractive" onReady={()=>setSdkReady(true)}/>
    {error&&<p role="alert" className="rounded-xl bg-act-soft p-3 text-sm text-act">{error}</p>}
    {notice&&<p role="status" className="rounded-xl bg-good-soft p-3 text-sm text-good">{notice}</p>}
    <section className="card space-y-4 p-5 sm:p-6" aria-label="Connect bill providers">
      <h2 className="text-xl font-bold">Connect billing data</h2>
      <p className="text-sm text-muted">Provider credentials stay on the backend. Nothing here initiates or schedules a payment. Connecting a data provider requires your permission.</p>
      <div className="grid gap-4 md:grid-cols-2">
        <div className="space-y-3 rounded-xl border border-line p-4">
          <h3 className="font-semibold">Plaid · Bank and debt data</h3>
          <p className="text-xs text-muted">Discover predicted recurring charges; separately request credit/loan due dates through Liabilities. Additional Plaid product access may be required.</p>
          <label className="block text-xs font-semibold">Connected bank
            <select aria-label="Connected bank" className={field+" mt-1"} value={bankId} onChange={e=>setBankId(e.target.value)}>
              {(overview?.bank_connections||[]).map(c=><option key={c.id} value={c.id}>{c.institution_name||"Bank connection"}</option>)}
            </select>
          </label>
          <div className="flex flex-wrap gap-2">
            <button className={secondary} disabled={busy||!bankId||!overview?.configured.plaid} onClick={()=>void run(()=>api.plaidRecurringSync(bankId),"Recurring predictions refreshed.")}>Find recurring charges</button>
            <button className={secondary} disabled={busy||!bankId||!overview?.configured.plaid||!sdkReady} onClick={()=>void plaidConsent()}>Grant Liabilities access</button>
            <button className={secondary} disabled={busy||!bankId||!overview?.configured.plaid} onClick={()=>void run(()=>api.plaidLiabilitiesSync(bankId),"Plaid obligations refreshed.")}>Refresh Liabilities</button>
          </div>
        </div>
        <div className="space-y-3 rounded-xl border border-line p-4">
          <h3 className="font-semibold">UtilityAPI · Utility statements</h3>
          <p className="text-xs text-muted">Authorize supported utility accounts on UtilityAPI’s site. Only actual amounts due and dates returned by its Accounting API are classified as provider-reported obligations.</p>
          <button className={primary} disabled={busy||!overview?.configured.utilityapi} onClick={()=>void createUtilityForm()}>Create utility authorization</button>
          {formUrl&&<a className="block text-sm font-semibold text-accent underline" href={formUrl} target="_blank" rel="noopener noreferrer">Continue to UtilityAPI authorization</a>}
          {utilityLinks.map(c=><div key={c.id} className="flex flex-wrap gap-2 items-center border-t border-line pt-2"><span className="text-xs text-muted">{c.state} · {sourceDate(c.last_success_at)}</span>
            <button className={secondary} disabled={busy} onClick={()=>void run(()=>api.utilitySync(c.id),"Utility billing data refreshed.")}>Check authorization & sync</button>
            <button className={secondary} disabled={busy} onClick={()=>{if(window.confirm("Revoke this UtilityAPI data authorization and remove its records?"))void run(()=>api.removeBillSource(c.id),"UtilityAPI authorization revoked.");}}>Disconnect</button>
          </div>)}
          {!overview?.configured.utilityapi&&<p className="text-xs text-muted">Administrator setup needed: UTILITYAPI_TOKEN.</p>}
        </div>
        <div className="space-y-3 rounded-xl border border-line p-4 md:col-span-2">
          <h3 className="font-semibold">Spinwheel · Debt profile</h3>
          <p className="text-xs text-muted">For eligible credit and loan accounts. Spinwheel requires separate identity verification and explicit authorization to obtain a credit profile. Enter details only in an authorized test or production environment.</p>
          {!verifying&&<form className="grid gap-3 sm:grid-cols-2" onSubmit={e=>{e.preventDefault();void connectSpinwheel();}}>
            <label className="text-xs font-semibold">Mobile number (E.164)
              <input className={field+" mt-1"} autoComplete="tel" placeholder="+1…" value={phone} onChange={e=>setPhone(e.target.value)} required pattern="\\+[1-9][0-9]{7,14}"/>
            </label>
            <label className="text-xs font-semibold">Date of birth
              <input type="date" className={field+" mt-1"} value={dob} onChange={e=>setDob(e.target.value)} required/>
            </label>
            <label className="text-xs text-muted sm:col-span-2 flex items-start gap-2">
              <input type="checkbox" checked={consent} onChange={e=>setConsent(e.target.checked)} required/>
              <span>By continuing you agree to the <a href="https://spinwheel.io/legal/end-user-agreement" target="_blank" rel="noopener noreferrer" className="underline">Spinwheel End User Agreement</a>. Further, you are providing written instructions to Spinwheel Solutions, Inc. authorizing it to obtain your credit profile from a consumer reporting agency.</span>
            </label>
            <button className={primary} type="submit" disabled={busy||!consent||!overview?.configured.spinwheel}>Send verification code</button>
          </form>}
          {verifying&&<form className="flex flex-wrap items-end gap-3" onSubmit={e=>{e.preventDefault();void run(async()=>{await api.spinwheelVerify(verifying,smsCode);setVerifying(null);setSmsCode("");},"Spinwheel verified. Sync your profile below.");}}>
            <label className="text-xs font-semibold">6-digit verification code<input className={field+" mt-1"} value={smsCode} inputMode="numeric" pattern="[0-9]{6}" onChange={e=>setSmsCode(e.target.value)} required/></label>
            <button className={primary} disabled={busy} type="submit">Verify code</button><button type="button" className={secondary} onClick={()=>{setVerifying(null);setSmsCode("");}}>Cancel</button>
          </form>}
          {spinwheelLinks.map(c=><div key={c.id} className="flex flex-wrap items-center gap-2 border-t border-line pt-2"><span className="text-xs text-muted">{c.state} · {sourceDate(c.last_success_at)}</span>
            {c.state==="connected"&&<><button className={secondary} disabled={busy} onClick={()=>{if(window.confirm("Request a fresh Spinwheel credit bureau debt profile? This is a sensitive, potentially billable request, permitted at most once per day."))void run(()=>api.spinwheelProfile(c.id),"Spinwheel debt profile requested.");}}>Request credit profile</button>
            <button className={secondary} disabled={busy} onClick={()=>void run(()=>api.spinwheelSync(c.id),"Spinwheel cached debt details refreshed.")}>Refresh cached profile</button></>}
            <button className={secondary} disabled={busy} onClick={()=>{if(window.confirm("Delete your Spinwheel connection and profile at the provider?"))void run(()=>api.removeBillSource(c.id),"Spinwheel connection deleted.");}}>Disconnect & delete profile</button>
          </div>)}
          {!overview?.configured.spinwheel&&<p className="text-xs text-muted">Administrator setup needed: SPINWHEEL_API_KEY. Spinwheel data access requires provider onboarding.</p>}
        </div>
      </div>
    </section>
    {view==="confirmed" && <section className="card space-y-3 p-5 sm:p-6" aria-label="Confirmed bills">
      <h2 className="text-xl font-bold">Provider-reported bills</h2>
      <p className="text-sm text-muted">Only provider-supplied payable amounts and due dates appear here. No estimated charges or manually entered schedules are included. A minimum payment is not the same as a full balance.</p>
      {!feed?<p className="text-sm text-muted">Loading provider data…</p>:<RecordList items={feed.confirmed} kind="confirmed" checkedAt={checkedAt}/>}
    </section>}
    {view==="predicted" && <section className="card space-y-3 p-5 sm:p-6" aria-label="Predicted bills">
      <h2 className="text-xl font-bold">Predicted recurring charges</h2>
      <p className="text-sm text-muted">These are estimates from bank activity, not issued bills or contractual due dates. They are never added to provider-reported totals.</p>
      {!feed?<p className="text-sm text-muted">Loading predictions…</p>:<RecordList items={feed.predicted} kind="predicted" checkedAt={checkedAt}/>}
    </section>}
    {view==="confirmed" && feed && feed.incomplete.length>0&&<section className="card space-y-3 p-5 sm:p-6" aria-label="Incomplete bill details">
      <h2 className="text-lg font-bold">Bills needing more details</h2><p className="text-sm text-muted">The provider has not supplied a usable amount and due date. These are not counted as confirmed.</p>
      <RecordList items={feed.incomplete} kind="incomplete" checkedAt={checkedAt}/>
    </section>}
    <p className="text-xs text-muted">Providers can overlap: an account may appear in both Plaid and Spinwheel. We do not sum or automatically settle overlapping obligations. Sync timestamps and sandbox labels are shown for transparency.</p>
  </div>;
}

"use client";
import Script from "next/script";
import { useCallback, useEffect, useState } from "react";
import { api, type BillsSourceFeed, type BillsSourceOverview, type SourceBill, type UtilityStatus } from "@/lib/api";
import { formatMoney } from "@/lib/money-presentation";
import { E164_PHONE_PATTERN } from "@/lib/spinwheel-phone";
import { utilityMeterMessage, providerObservationWarning } from "@/lib/bill-source-state";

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
  if (!items.length) return <p className="rounded-xl border border-dashed border-line p-4 text-sm text-muted">{kind === "confirmed" ? "No provider-reported amounts and due dates yet. Connect a provider or refresh an existing source." : kind === "predicted" ? "No recurring-charge predictions yet. Discover them from an eligible Plaid connection." : kind === "history" ? "No historical utility bills imported yet. UtilityAPI may still be collecting data; once bills are available, click Check authorization & sync." : "No incomplete provider records."}</p>;
  return <div className="divide-y divide-line">
    {items.map(item => <article key={item.id} className="flex flex-wrap items-start justify-between gap-4 py-4">
      <div className="min-w-0 flex-1">
        <p className="font-semibold">{item.payee}</p>
        <p className="text-xs text-muted">{item.mock ? "Spinwheel local mock" : sourceName[item.provider]} · {item.mock ? "Synthetic test data" : item.sandbox ? "Sandbox / test data" : "Provider-reported data"}</p>
        <p className="mt-1 text-xs text-muted">{kind === "history" ? `Billing period ended: ${item.statement_date ?? "Unavailable"}` : `${kind === "predicted" ? "Predicted next charge" : "Provider due date"}: ${item.due_date ?? "Not supplied"}`} · {item.amount_role.replaceAll("_"," ")}</p>
        {item.statement_date && kind !== "history" && <p className="text-xs text-muted">Statement {item.statement_date}</p>}
        <p className="text-xs text-muted">Observation retrieved {sourceDate(item.observed_at)}</p>
        {providerObservationWarning(kind, item.observed_at, checkedAt, item.source_state, item.last_error) &&
          <p className="text-xs text-act">{providerObservationWarning(kind, item.observed_at, checkedAt, item.source_state, item.last_error)}</p>}
      </div>
      <div className="text-right">
        <p className={`font-bold tabular-nums ${kind === "history" ? "text-ink" : "text-act"}`}>{item.amount === null ? "Amount unavailable" : kind === "history" ? formatMoney(item.amount,item.currency || "USD",false) : `${kind === "predicted" ? "~" : ""}${formatMoney("-"+item.amount,item.currency || "USD",true)}`}</p>
        <p className="text-xs text-muted">{item.mock ? "Simulated amount, not a real bill" : kind === "predicted" ? "Estimate, not an actual bill" : kind === "confirmed" ? "Reported obligation" : kind === "history" ? "Historical charge; not a current amount due" : "Missing provider data"}</p>
      </div>
    </article>)}
  </div>;
}
export function BillSources({view}: {view:"confirmed"|"predicted"|"history"}) {
  const [overview,setOverview] = useState<BillsSourceOverview|null>(null);
  const [feed,setFeed] = useState<BillsSourceFeed|null>(null);
  const [checkedAt,setCheckedAt] = useState<number|null>(null);
  const [bankId,setBankId] = useState("");
  const [sdkReady,setSdkReady] = useState(false);
  const [phone,setPhone] = useState("");
  const [dob,setDob] = useState("");
  const [consent,setConsent] = useState(false);
  const [smsCode,setSmsCode] = useState("");
  const [spinwheelSending,setSpinwheelSending] = useState(false);
  const [spinwheelFeedback,setSpinwheelFeedback] = useState<{kind:"error"|"success";message:string}|null>(null);
  const [verifying,setVerifying] = useState<string|null>(null);
  const [busy,setBusy] = useState(false);
  const [error,setError] = useState("");
  const [notice,setNotice] = useState("");
  const [formUrl,setFormUrl] = useState("");
  const [utilityStatuses,setUtilityStatuses] = useState<Record<string,UtilityStatus>>({});
  const [utilityStatusErrors,setUtilityStatusErrors] = useState<Record<string,string>>({});
  const [utilityConsent,setUtilityConsent] = useState<Record<string,boolean>>({});
  const loadUtilityStatuses = useCallback(async (o: BillsSourceOverview) => {
    const links = o.connections.filter(c=>c.provider==="utilityapi");
    const results = await Promise.all(links.map(async c => {
      try {return {id:c.id,status:await api.utilityStatus(c.id),error:""};}
      catch(e) {return {id:c.id,status:null,error:e instanceof Error?e.message:"Unable to read meter status"};}
    }));
    const statuses:Record<string,UtilityStatus>={};
    const errors:Record<string,string>={};
    for(const r of results){if(r.status)statuses[r.id]=r.status;if(r.error)errors[r.id]=r.error;}
    setUtilityStatuses(statuses);setUtilityStatusErrors(errors);
  },[]);
  const refresh = useCallback(async () => {
    const [o, f] = await Promise.all([api.billSources(),api.billSourcesFeed()]);
    setOverview(o);setFeed(f);setCheckedAt(Math.floor(Date.now()/1000));setBankId(old=>old || o.bank_connections[0]?.id || "");
    await loadUtilityStatuses(o);
  },[loadUtilityStatuses]);
  useEffect(()=>{ let alive=true;
    Promise.all([api.billSources(),api.billSourcesFeed()]).then(([o,f])=>{
      if(alive){setOverview(o);setFeed(f);setCheckedAt(Math.floor(Date.now()/1000));setBankId(o.bank_connections[0]?.id||"");void loadUtilityStatuses(o);}
    }).catch(()=>{if(alive)setError("Unable to load provider billing data.");});
    return ()=>{alive=false;};
  },[loadUtilityStatuses]);
  // Clock access belongs in effects/callbacks, never in React render.
  // Refresh once a minute so an open tab can recognize a newly stale provider feed.
  useEffect(() => {
    const interval = window.setInterval(() => setCheckedAt(Math.floor(Date.now()/1000)), 60_000);
    return () => window.clearInterval(interval);
  }, []);
  async function run<T>(action:()=>Promise<T>,success:string|((result:T)=>string)){
    setBusy(true);setError("");setNotice("");
    try {const result=await action();await refresh();setNotice(typeof success === "string" ? success : success(result));}catch(e){setError(e instanceof Error?e.message:"Provider operation failed");}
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
  async function collectUtilityHistory(connection_id:string,meter_id:string,demo:boolean){
    if(!utilityConsent[connection_id+":"+meter_id]) {setError("Consent is required to collect utility history.");return;}
    if(!demo&&!window.confirm("Real utility historical collection may incur provider charges for 12 months of data. Ahead cannot quote the exact price. Confirm that you authorize this one-time collection?"))return;
    await run(()=>api.utilityCollectHistory(connection_id,meter_id,true),"Historical collection accepted. Use Refresh meter status to check progress, then sync when bills are ready.");
    setUtilityConsent(old=>({...old,[connection_id+":"+meter_id]:false}));
  }
  async function connectSpinwheel(){
    setBusy(true);setSpinwheelSending(true);setSpinwheelFeedback(null);setError("");setNotice("");
    try {
      // Mock mode never accepts or submits real personal details. The backend
      // simulates the same authenticated consent -> OTP -> profile flow.
      const mock=overview?.spinwheel_mock === true;
      const result=await api.spinwheelConnect(mock?"+15555550123":phone.trim(),mock?"1990-01-01":dob,consent);
      setVerifying(result.connection_id);
      setPhone("");setDob("");setConsent(false);
      setSpinwheelFeedback({kind:"success",message:mock?"Mock verification ready. Enter code 000000 (no SMS sent).":"Verification requested. Check your phone and enter the 6-digit code below."});
      // A successful request must not appear to fail just because refreshing
      // the provider overview encounters a separate transient error.
      try { await refresh(); } catch { /* Retry source refresh later. */ }
    } catch(e) {
      setSpinwheelFeedback({kind:"error",message:e instanceof Error?e.message:"Unable to request the verification code."});
    } finally {setSpinwheelSending(false);setBusy(false);}
  }
  const spinwheelMock=overview?.spinwheel_mock === true;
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
          <p className="text-xs text-muted">First authorize a utility account. Then review each meter and explicitly request historical collection. An authorization alone does not collect bills. DEMO collection is free; real collection may incur provider charges. Collected statements appear in Utility History, never as confirmed amounts due.</p>
          <button className={primary} disabled={busy||!overview?.configured.utilityapi} onClick={()=>{if(utilityLinks.length&&!window.confirm("Create another separate UtilityAPI authorization? Your existing connections will remain unchanged."))return;void createUtilityForm();}}>{utilityLinks.length?"Create another utility authorization":"Create utility authorization"}</button>
          {formUrl&&<a className="block text-sm font-semibold text-accent underline" href={formUrl} target="_blank" rel="noopener noreferrer">Continue to UtilityAPI authorization</a>}
          {utilityLinks.map(c=><div key={c.id} className="space-y-3 border-t border-line pt-3">
            <div className="flex flex-wrap gap-2 items-center">
              <span className="text-xs text-muted">{c.state} · {sourceDate(c.last_success_at)}</span>
              <button className={secondary} disabled={busy} onClick={()=>void run(()=>api.utilityStatus(c.id),"Meter status refreshed.")}>Refresh meter status</button>
              <button className={secondary} disabled={busy} onClick={()=>void run(()=>api.utilitySync(c.id),r=>`UtilityAPI synchronized: ${r.confirmed} confirmed, ${r.incomplete} incomplete and ${r.history} historical bills. ${r.synced===0?"No bill records available yet; check the meter collection status.":"See the corresponding Bills tab."}`)}>Check authorization &amp; sync</button>
              <button className={secondary} disabled={busy} onClick={()=>{if(window.confirm("Revoke this UtilityAPI data authorization and remove its records?"))void run(()=>api.removeBillSource(c.id),"UtilityAPI authorization revoked.");}}>Disconnect</button>
            </div>
            {utilityStatusErrors[c.id]&&<p role="alert" className="text-xs text-act">Unable to verify meters: {utilityStatusErrors[c.id]}</p>}
            {utilityStatuses[c.id]&&!utilityStatuses[c.id].authorized&&<p className="text-xs text-muted">Awaiting authorization. Complete the UtilityAPI form, then refresh meter status.</p>}
            {utilityStatuses[c.id]?.authorized&&utilityStatuses[c.id].meters.length===0&&<p className="text-xs text-muted">Authorized, but UtilityAPI has not supplied any meters yet. Refresh status later.</p>}
            {utilityStatuses[c.id]?.meters.map((m,index)=>{
              const key=c.id+":"+m.meter_id;
              return <div key={m.meter_id} className="rounded-xl border border-line p-3 space-y-2">
                <p className="text-sm font-semibold">{m.utility} · Meter {index+1} {m.demo?"(DEMO / test)":"(real utility)"}</p>
                <p className="text-xs text-muted">{utilityMeterMessage(m.state,m.bill_count)}</p>
                {m.state==="needs_collection"&&(m.can_collect?<>
                  <label className="text-xs text-muted flex items-start gap-2">
                    <input type="checkbox" checked={utilityConsent[key]===true} onChange={e=>setUtilityConsent(old=>({...old,[key]:e.target.checked}))}/>
                    <span>{m.demo?"I authorize one-time collection of 12 months of free, synthetic DEMO utility history.":"I authorize one-time collection of 12 months of real utility history. This may incur provider charges; the final price is not shown by Ahead."}</span>
                  </label>
                  <button className={secondary} disabled={busy||utilityConsent[key]!==true} onClick={()=>void collectUtilityHistory(c.id,m.meter_id,m.demo)}>Collect 12 months of history</button>
                </>:<p className="text-xs text-muted">Real-meter collection requires operator billing approval and two independent deployment flags before user consent is accepted.</p>)}
              </div>;
            })}
          </div>)}
          {!overview?.configured.utilityapi&&<p className="text-xs text-muted">Administrator setup needed: UTILITYAPI_TOKEN.</p>}
        </div>
        <div role="region" aria-label="Spinwheel connection" className="space-y-3 rounded-xl border border-line p-4 md:col-span-2">
          <h3 className="font-semibold">Spinwheel · Debt profile</h3>
          {spinwheelMock ? <p className="rounded-xl bg-good-soft p-3 text-sm text-good">Spinwheel local mock enabled. No SMS or external Spinwheel requests are sent. Use code <strong>000000</strong> to verify. All example debt accounts are synthetic.</p>
            : <p className="text-xs text-muted">For eligible credit and loan accounts. Spinwheel requires separate identity verification and explicit authorization to obtain a credit profile. Enter details only in an authorized test or production environment.</p>}
          {spinwheelFeedback&&<p role={spinwheelFeedback.kind==="error"?"alert":"status"} className={`rounded-xl p-3 text-sm ${spinwheelFeedback.kind==="error"?"bg-act-soft text-act":"bg-good-soft text-good"}`}>{spinwheelFeedback.message}</p>}
          {!verifying&&<form className="grid gap-3 sm:grid-cols-2" onSubmit={e=>{e.preventDefault();void connectSpinwheel();}}>
            {!spinwheelMock&&<><label className="text-xs font-semibold">Mobile number (E.164)
              <input type="tel" inputMode="tel" className={field+" mt-1"} autoComplete="tel" placeholder="+14155552671" title="Use + followed by country code and digits, e.g. +14155552671 (no spaces or parentheses)" value={phone} onChange={e=>setPhone(e.target.value)} required pattern={E164_PHONE_PATTERN}/>
            </label>
            <label className="text-xs font-semibold">Date of birth
              <input type="date" className={field+" mt-1"} value={dob} onChange={e=>setDob(e.target.value)} required/>
            </label></>}
            <label className="text-xs text-muted sm:col-span-2 flex items-start gap-2">
              <input type="checkbox" checked={consent} onChange={e=>setConsent(e.target.checked)} required/>
              {spinwheelMock ? <span>I understand this is a local simulation using fake debt records; no credit bureau is contacted.</span>
                : <span>By continuing you agree to the <a href="https://spinwheel.io/legal/end-user-agreement" target="_blank" rel="noopener noreferrer" className="underline">Spinwheel End User Agreement</a>. Further, you are providing written instructions to Spinwheel Solutions, Inc. authorizing it to obtain your credit profile from a consumer reporting agency.</span>}
            </label>
            <button className={primary} type="submit" disabled={busy||!consent||!overview?.configured.spinwheel}>{spinwheelSending?(spinwheelMock?"Starting mock verification…":"Sending verification code…"):(spinwheelMock?"Start mock verification":"Send verification code")}</button>
            {!consent&&<p className="text-xs text-muted sm:col-span-2">{spinwheelMock?"Acknowledge the local simulation to continue.":"Review and accept the Spinwheel agreement to enable this button."}</p>}
          </form>}
          {verifying&&<form className="flex flex-wrap items-end gap-3" onSubmit={e=>{e.preventDefault();void run(async()=>{await api.spinwheelVerify(verifying,smsCode);setVerifying(null);setSmsCode("");},"Spinwheel verified. Sync your profile below.");}}>
            <label className="text-xs font-semibold">6-digit verification code<input className={field+" mt-1"} value={smsCode} inputMode="numeric" pattern="[0-9]{6}" onChange={e=>setSmsCode(e.target.value)} required/></label>
            <button className={primary} disabled={busy} type="submit">Verify code</button><button type="button" className={secondary} onClick={()=>{setVerifying(null);setSmsCode("");}}>Cancel</button>
            {spinwheelMock&&<p className="w-full text-xs text-muted">Mock code: 000000. No message will arrive on your phone.</p>}
          </form>}
          {spinwheelLinks.map(c=><div key={c.id} className="flex flex-wrap items-center gap-2 border-t border-line pt-2"><span className="text-xs text-muted">{c.environment==="mock"?"Mock · ":""}{c.state} · {sourceDate(c.last_success_at)}</span>
            {c.state==="awaiting_verification"&&<button className={secondary} disabled={busy} onClick={()=>{setVerifying(c.id);setSmsCode("");setSpinwheelFeedback({kind:"success",message:spinwheelMock?"Continue with mock code 000000.":"Enter the SMS code sent to your phone."});}}>Continue verification</button>}
            {c.state==="connected"&&<><button className={secondary} disabled={busy} onClick={()=>{if(window.confirm(spinwheelMock?"Load synthetic debt accounts from the local Spinwheel mock?":"Request a fresh Spinwheel credit bureau debt profile? This is a sensitive, potentially billable request, permitted at most once per day."))void run(()=>api.spinwheelProfile(c.id),spinwheelMock?"Synthetic debt profile loaded.":"Spinwheel debt profile requested.");}}>{spinwheelMock?"Load mock debt profile":"Request credit profile"}</button>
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
      {feed?.truncated.confirmed && <p role="status" className="text-xs text-muted">Showing the first 300 records. More are available; this view is truncated.</p>}
    </section>}
    {view==="predicted" && <section className="card space-y-3 p-5 sm:p-6" aria-label="Predicted bills">
      <h2 className="text-xl font-bold">Predicted recurring charges</h2>
      <p className="text-sm text-muted">These are estimates from bank activity, not issued bills or contractual due dates. They are never added to provider-reported totals.</p>
      {!feed?<p className="text-sm text-muted">Loading predictions…</p>:<RecordList items={feed.predicted} kind="predicted" checkedAt={checkedAt}/>}
      {feed?.truncated.predicted && <p role="status" className="text-xs text-muted">Showing the first 300 records. More are available; this view is truncated.</p>}
    </section>}
    {view==="history" && <section className="card space-y-3 p-5 sm:p-6" aria-label="Utility history">
      <h2 className="text-xl font-bold">Utility bill history</h2>
      <p className="text-sm text-muted">Previously issued utility bill charges. These are not current payable balances, are not predicted charges, and do not contribute to Confirmed Bills totals. DEMO data may cover past periods.</p>
      {!feed?<p className="text-sm text-muted">Loading utility history…</p>:<RecordList items={[...feed.history].sort((a,b)=>(b.statement_date||"").localeCompare(a.statement_date||""))} kind="history" checkedAt={checkedAt}/>}
      {feed?.truncated.history && <p role="status" className="text-xs text-muted">Showing the first 300 historical utility bills. More are available; this view is truncated.</p>}
    </section>}
    {view==="confirmed" && feed && feed.incomplete.length>0&&<section className="card space-y-3 p-5 sm:p-6" aria-label="Incomplete bill details">
      <h2 className="text-lg font-bold">Bills needing more details</h2><p className="text-sm text-muted">The provider has not supplied a usable amount and due date. These are not counted as confirmed.</p>
      <RecordList items={feed.incomplete} kind="incomplete" checkedAt={checkedAt}/>
      {feed.truncated.incomplete && <p role="status" className="text-xs text-muted">Showing the first 300 incomplete records. More require review.</p>}
    </section>}
    <p className="text-xs text-muted">Providers can overlap: an account may appear in both Plaid and Spinwheel. We do not sum or automatically settle overlapping obligations. Sync timestamps and sandbox labels are shown for transparency.</p>
  </div>;
}

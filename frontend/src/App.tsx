import { useEffect, useMemo, useRef, useState, type ChangeEvent, type FormEvent } from "react";
import {
  blankData, categories, categoryFor, loadData, money, moneyInput, monthOf,
  monthStats, ownShare, parseMoney, previousMonth, saveData, today,
  type Category, type Data, type Group, type Item, type Receipt,
} from "./model";
import { scanImage } from "./ocr";
import { getRemote, putRemote, type Remote } from "./api";

type View = "overview" | "new" | "history" | "groups";
type DraftItem = { id: string; name: string; amount: string };
type Draft = {
  id?: string;
  merchant: string;
  date: string;
  items: DraftItem[];
  total: string;
  category: Category;
  mode: "mine" | "group";
  groupId: string;
  selected: string[];
  allocations: Record<string, string>;
  intent: Receipt["intent"];
};

const emptyDraft = (owner: string): Draft => ({
  merchant: "", date: today(), items: [], total: "", category: "Other",
  mode: "mine", groupId: "", selected: [owner], allocations: {}, intent: null,
});
const stamp = (date: string) => new Date(`${date}T12:00:00`).toLocaleDateString("en-IN", {
  day: "numeric", month: "short", year: "numeric",
});
const titleFor = (view: View) => ({
  overview: "Your money, in focus.",
  new: "A clearer receipt.",
  history: "The whole story.",
  groups: "Your people, privately.",
})[view];

function App() {
  const [data, setData] = useState<Data>(loadData);
  const [ready, setReady] = useState(false);
  const [syncStatus, setSyncStatus] = useState("Connecting to local backend…");
  const [conflict, setConflict] = useState<Remote | null>(null);
  const revision = useRef<number | null>(null);
  const synced = useRef<string | null>(null);
  const latest = useRef(data);
  const queue = useRef<Promise<void>>(Promise.resolve());
  const [view, setView] = useState<View>("overview");
  const [draft, setDraft] = useState<Draft>(() => emptyDraft(data.owner));
  const [selectedMonth, setSelectedMonth] = useState(monthOf(today()));
  const [newOwner, setNewOwner] = useState("");
  const [groupName, setGroupName] = useState("");
  const [groupMembers, setGroupMembers] = useState("");
  const [guestName, setGuestName] = useState("");
  const [returnToDraft, setReturnToDraft] = useState(false);
  const [error, setError] = useState("");
  const [storageError, setStorageError] = useState("");
  const [scanBusy, setScanBusy] = useState(false);
  const [scanNotice, setScanNotice] = useState("");
  const [preview, setPreview] = useState<string | null>(null);

  latest.current = data;

  useEffect(() => {
    let active = true;
    const local = loadData();
    getRemote().then(remote => {
      if (!active) return;
      revision.current = remote.revision;
      const remoteJson = remote.state ? JSON.stringify(remote.state) : null;
      synced.current = remoteJson;
      const dirty = localStorage.getItem("spentra-unsynced") === "1";
      const base = Number(localStorage.getItem("spentra-base-revision"));
      if (remote.state && local.owner && JSON.stringify(local) !== remoteJson) {
        if (dirty && base === remote.revision) {
          setSyncStatus("Syncing offline changes…");
        } else {
          setConflict(remote);
          setSyncStatus("Browser and backend records differ");
        }
      } else if (remote.state && !local.owner) {
        setData(remote.state);
        localStorage.setItem("spentra-base-revision", String(remote.revision));
        setSyncStatus("Saved on this device and backend");
      } else if (remote.state) {
        localStorage.removeItem("spentra-unsynced");
        localStorage.setItem("spentra-base-revision", String(remote.revision));
        setSyncStatus("Saved on this device and backend");
      } else {
        setSyncStatus(local.owner ? "Importing browser data…" : "Backend connected");
      }
      setReady(true);
    }).catch(() => {
      if (!active) return;
      setReady(true);
      setSyncStatus("Offline: saved in this browser only");
    });
    return () => { active = false; };
  }, []);

  function pushToBackend() {
    queue.current = queue.current.then(async () => {
      if (conflict || !latest.current.owner) return;
      const state = latest.current;
      const json = JSON.stringify(state);
      if (json === synced.current) return;
      try {
        if (revision.current === null) {
          const remote = await getRemote();
          revision.current = remote.revision;
          if (remote.state && JSON.stringify(remote.state) !== json) {
            const base = Number(localStorage.getItem("spentra-base-revision"));
            if (localStorage.getItem("spentra-unsynced") !== "1" || base !== remote.revision) {
              setConflict(remote);
              setSyncStatus("Browser and backend records differ");
              return;
            }
          }
        }
        const next = await putRemote(state, revision.current);
        revision.current = next;
        synced.current = json;
        localStorage.setItem("spentra-base-revision", String(next));
        if (JSON.stringify(latest.current) === json) {
          localStorage.removeItem("spentra-unsynced");
          setSyncStatus("Saved on this device and backend");
        }
      } catch (cause) {
        if (cause instanceof Error && cause.message === "conflict") {
          setSyncStatus("Backend changed elsewhere; local changes preserved");
          const remote = await getRemote().catch(() => null);
          if (remote) setConflict(remote);
        } else {
          revision.current = null;
          setSyncStatus(cause instanceof Error && cause.message.startsWith("Backend rejected")
            ? "Backend rejected changes; browser copy retained"
            : "Offline: saved in this browser only");
        }
      }
    });
  }

  useEffect(() => {
    if (!ready || !data.owner) return;
    try {
      saveData(data);
      setStorageError("");
      if (!conflict && JSON.stringify(data) !== synced.current) {
        localStorage.setItem("spentra-unsynced", "1");
        pushToBackend();
      }
    } catch {
      setStorageError("This browser could not save your changes. Free up storage before relying on this record.");
    }
  }, [data, ready, conflict]);

  useEffect(() => {
    if (!ready) return;
    const retry = window.setInterval(() => {
      if (!conflict && latest.current.owner && JSON.stringify(latest.current) !== synced.current) pushToBackend();
    }, 10000);
    return () => window.clearInterval(retry);
  }, [ready, conflict]);

  function useBackendCopy() {
    if (!conflict?.state || !window.confirm("Replace this browser's records with the backend copy? This overwrites the browser copy and cannot be undone.")) return;
    revision.current = conflict.revision;
    synced.current = JSON.stringify(conflict.state);
    localStorage.removeItem("spentra-unsynced");
    localStorage.setItem("spentra-base-revision", String(conflict.revision));
    setData(conflict.state);
    setConflict(null);
    setSyncStatus("Saved on this device and backend");
  }

  async function replaceBackendCopy() {
    if (!conflict || !window.confirm("Replace the backend ledger with this browser's records? This overwrites the backend copy and cannot be undone.")) return;
    try {
      const next = await putRemote(latest.current, conflict.revision);
      revision.current = next;
      synced.current = JSON.stringify(latest.current);
      localStorage.setItem("spentra-base-revision", String(next));
      localStorage.removeItem("spentra-unsynced");
      setConflict(null);
      setSyncStatus("Saved on this device and backend");
    } catch {
      setSyncStatus("Could not replace backend copy. Nothing was overwritten.");
    }
  }

  const stats = useMemo(
    () => monthStats(data.receipts, data.owner, selectedMonth),
    [data.receipts, data.owner, selectedMonth],
  );
  const priorHasData = data.receipts.some(receipt => monthOf(receipt.date) === previousMonth(selectedMonth));
  const top = stats.breakdown[0];
  const categoryGrowth = stats.breakdown.find(entry => entry.lastAmount > 0 && entry.amount > entry.lastAmount);
  const itemSum = draft.items.reduce((sum, item) => sum + (parseMoney(item.amount) ?? 0), 0);
  const total = parseMoney(draft.total);
  const allocationTotal = draft.selected.reduce(
    (sum, name) => sum + (parseMoney(draft.allocations[name] ?? "") ?? 0), 0,
  );
  const selectedGroup = data.groups.find(group => group.id === draft.groupId);
  const sortedReceipts = [...data.receipts].sort((a, b) => b.date.localeCompare(a.date) || b.createdAt.localeCompare(a.createdAt));

  function go(next: View) {
    if (preview && next !== "new") URL.revokeObjectURL(preview);
    setView(next);
    setError("");
    setScanNotice("");
    if (next !== "new") setPreview(null);
  }

  function startExpense() {
    if (preview) URL.revokeObjectURL(preview);
    setDraft(emptyDraft(data.owner));
    setPreview(null);
    setError("");
    setScanNotice("");
    setView("new");
  }

  function onBoard(event: FormEvent) {
    event.preventDefault();
    const owner = newOwner.trim();
    if (!owner) return;
    setData({ ...blankData, owner });
    setDraft(emptyDraft(owner));
  }

  function addGroup(event: FormEvent) {
    event.preventDefault();
    const name = groupName.trim();
    const members = [...new Set(groupMembers.split(/[,;\n]/).map(value => value.trim()).filter(Boolean))]
      .filter(person => person.toLocaleLowerCase() !== data.owner.toLocaleLowerCase());
    if (!name || !members.length) {
      setError("Give the group a name and at least one friend.");
      return;
    }
    if (data.groups.some(group => group.name.toLocaleLowerCase() === name.toLocaleLowerCase())) {
      setError("A group with this name already exists.");
      return;
    }
    const group = { id: crypto.randomUUID(), name, members };
    setData(current => ({ ...current, groups: [...current.groups, group] }));
    setGroupName("");
    setGroupMembers("");
    setError("");
    if (returnToDraft) {
      setDraft(current => ({ ...current, groupId: group.id, selected: [data.owner], allocations: {} }));
      setReturnToDraft(false);
      setView("new");
    }
  }

  function chooseGroup(groupId: string) {
    setDraft(current => ({
      ...current, groupId, selected: [data.owner], allocations: {},
    }));
  }

  function togglePerson(name: string) {
    if (name === data.owner) return;
    setDraft(current => ({
      ...current,
      selected: current.selected.includes(name)
        ? current.selected.filter(value => value !== name)
        : [...current.selected, name],
    }));
  }

  function addGuest() {
    const name = guestName.trim();
    if (!name || name.toLocaleLowerCase() === data.owner.toLocaleLowerCase()
      || draft.selected.some(value => value.toLocaleLowerCase() === name.toLocaleLowerCase())
      || selectedGroup?.members.some(value => value.toLocaleLowerCase() === name.toLocaleLowerCase())) {
      setError("Enter a distinct guest name.");
      return;
    }
    setDraft(current => ({ ...current, selected: [...current.selected, name] }));
    setGuestName("");
    setError("");
  }

  function patchItem(id: string, values: Partial<DraftItem>) {
    setDraft(current => ({
      ...current,
      items: current.items.map(item => item.id === id ? { ...item, ...values } : item),
    }));
  }

  async function onFile(event: ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file) return;
    if (!file.type.startsWith("image/") || file.size > 8 * 1024 * 1024) {
      setError("Choose an image smaller than 8 MB.");
      return;
    }
    const objectUrl = URL.createObjectURL(file);
    setPreview(previous => {
      if (previous) URL.revokeObjectURL(previous);
      return objectUrl;
    });
    setScanBusy(true);
    setScanNotice("");
    setError("");
    try {
      const result = await scanImage(file);
      setDraft(current => ({
        ...current,
        merchant: result.merchant || current.merchant,
        date: result.date,
        items: result.items.map(item => ({
          id: item.id, name: item.name, amount: moneyInput(item.amount),
        })),
        total: result.total ? moneyInput(result.total) : "",
        category: result.category,
      }));
      const missing = [!result.date && "date", !result.total && "total"].filter(Boolean);
      setScanNotice(missing.length
        ? `Scan incomplete: enter a ${missing.join(" and ")} and review every item.`
        : "Scan ready. Review every field before saving; OCR can misread prices.");
    } catch {
      setScanNotice("Could not read this image. You can fill in the fields manually below.");
    } finally {
      setScanBusy(false);
    }
  }

  function saveExpense(event: FormEvent) {
    event.preventDefault();
    setError("");
    const merchant = draft.merchant.trim();
    const payment = parseMoney(draft.total);
    if (!merchant || !/^\d{4}-\d{2}-\d{2}$/.test(draft.date) || payment === null || payment <= 0) {
      setError("Add a merchant, date and positive receipt total.");
      return;
    }
    if (draft.items.some(item => !item.name.trim() || parseMoney(item.amount) === null || parseMoney(item.amount)! <= 0)) {
      setError("Each item needs a name and a positive amount; remove unwanted OCR lines.");
      return;
    }
    const items: Item[] = draft.items.map(item => ({
      id: item.id, name: item.name.trim(), amount: parseMoney(item.amount)!,
    }));
    let shares: Receipt["shares"] = [{ name: data.owner, amount: payment }];
    if (draft.mode === "group") {
      if (draft.selected.length < 2 || !draft.groupId) {
        setError("Choose a group and at least one other participant.");
        return;
      }
      if (draft.selected.some(name => parseMoney(draft.allocations[name] ?? "") === null)) {
        setError("Enter an amount for every participant, including 0.00 when they had nothing.");
        return;
      }
      shares = draft.selected.map(name => ({ name, amount: parseMoney(draft.allocations[name])! }));
      if (shares.reduce((sum, share) => sum + share.amount, 0) !== payment) {
        setError(`Shares must match the receipt total. ${money(Math.abs(payment - allocationTotal))} ${allocationTotal > payment ? "over" : "unallocated"}.`);
        return;
      }
    }
    const old = data.receipts.find(receipt => receipt.id === draft.id);
    const receipt: Receipt = {
      id: draft.id ?? crypto.randomUUID(), merchant, date: draft.date, items,
      total: payment, category: draft.category, shares,
      groupId: draft.mode === "group" ? draft.groupId : null,
      intent: draft.intent, createdAt: old?.createdAt ?? new Date().toISOString(),
    };
    setData(current => ({
      ...current,
      receipts: draft.id
        ? current.receipts.map(entry => entry.id === draft.id ? receipt : entry)
        : [...current.receipts, receipt],
    }));
    if (preview) URL.revokeObjectURL(preview);
    setPreview(null);
    setSelectedMonth(monthOf(draft.date));
    go("history");
  }

  function editExpense(receipt: Receipt) {
    if (preview) URL.revokeObjectURL(preview);
    setDraft({
      id: receipt.id, merchant: receipt.merchant, date: receipt.date,
      items: receipt.items.map(item => ({ ...item, amount: moneyInput(item.amount) })),
      total: moneyInput(receipt.total), category: receipt.category,
      mode: receipt.groupId ? "group" : "mine", groupId: receipt.groupId ?? "",
      selected: receipt.shares.map(share => share.name),
      allocations: Object.fromEntries(receipt.shares.map(share => [share.name, moneyInput(share.amount)])),
      intent: receipt.intent,
    });
    setPreview(null);
    setScanNotice("");
    setError("");
    setView("new");
  }

  function deleteExpense(receipt: Receipt) {
    if (!window.confirm(`Delete the ${receipt.merchant} receipt? This cannot be undone.`)) return;
    setData(current => ({ ...current, receipts: current.receipts.filter(entry => entry.id !== receipt.id) }));
  }

  if (!ready) return <main className="loading-screen" role="status">Connecting to your private ledger…</main>;

  if (!data.owner) return (
    <main className="onboard">
      <div className="onboard-art" aria-hidden="true">
        <div className="receipt-illustration"><span>THE GOOD KIND OF RECEIPT</span><i /><i /><i /><strong>₹ 480.00</strong></div>
        <div className="orbit orbit-one" /><div className="orbit orbit-two" />
      </div>
      <section className="onboard-content">
        <div className="brand"><span className="brand-mark">s<span>.</span></span><span>spentra</span></div>
        <p className="eyebrow">YOUR SPENDING, CLEARLY.</p>
        <h1>Every expense has<br /><em>your side</em> of the story.</h1>
        <p className="lead">Scan a receipt, keep only your share, and see where the month went. Just for you.</p>
        <form onSubmit={onBoard} className="onboard-form">
          <label htmlFor="owner">What should we call you?</label>
          <div className="form-row"><input id="owner" autoComplete="given-name" placeholder="Your name" maxLength={60}
            value={newOwner} onChange={event => setNewOwner(event.target.value)} required />
            <button className="button primary" type="submit">Get started <span aria-hidden="true">↗</span></button></div>
        </form>
        <p className="privacy-note">Your data stays on this device. The browser and optional local backend hold copies, but there is no automatic backup or cross-device sync.</p>
      </section>
    </main>
  );

  return (
    <div className="shell">
      <aside className="sidebar">
        <div className="brand"><span className="brand-mark">s<span>.</span></span><span>spentra</span></div>
        <div className="sidebar-label">YOUR SPACE</div>
        <nav aria-label="Main navigation" className="nav">
          {([
            ["overview", "◫", "Overview"], ["new", "＋", "Add expense"],
            ["history", "▤", "History"], ["groups", "◎", "Groups"],
          ] as const).map(([key, icon, label]) => (
            <button key={key} type="button" className={`nav-link ${view === key ? "active" : ""}`}
              aria-current={view === key ? "page" : undefined}
              onClick={() => key === "new" ? startExpense() : go(key)}>
              <span aria-hidden="true">{icon}</span>{label}
            </button>
          ))}
        </nav>
        <div className="sidebar-bottom"><span className="avatar">{data.owner[0].toUpperCase()}</span>
          <span><strong>{data.owner}</strong><small>Private workspace</small></span></div>
      </aside>

      <div className="workspace">
        <header className="topbar">
          <span>PERSONAL LEDGER <span className="topbar-dot">●</span> {syncStatus}</span>
          <span className="date-label">{new Date().toLocaleDateString("en-IN", { month: "long", day: "numeric", year: "numeric" })}</span>
        </header>
        <main className="content">
          <div className="heading-row"><div>
            <p className="eyebrow">{view === "overview" ? `GOOD TO SEE YOU, ${data.owner.toUpperCase()}` : "SPENTRA / YOUR SPACE"}</p>
            <h1>{titleFor(view)}</h1>
          </div>{view !== "new" && <button className="button primary top-action" type="button" onClick={startExpense}>+ Add expense</button>}</div>
          {storageError && <p className="alert" role="alert">{storageError}</p>}
          {conflict && <div className="alert" role="alert">
            Your browser and backend have different records. Neither copy was overwritten.
            <div className="form-actions">
              <button type="button" className="button secondary" onClick={useBackendCopy}>Use backend copy</button>
              <button type="button" className="button ghost" onClick={replaceBackendCopy}>Replace backend copy with browser data</button>
            </div>
          </div>}

          {view === "overview" && (
            <>
              <p className="privacy-note overview-privacy">Private local data is not automatically backed up. Save a copy of your browser and SQLite data before clearing either.</p>
              <div className="period-row">
                <label htmlFor="month">Viewing</label>
                <input id="month" type="month" value={selectedMonth} onChange={event => setSelectedMonth(event.target.value)} />
              </div>
              <section className="stats-grid" aria-label="Monthly spending summary">
                <article className="stat-card hero-stat"><span className="card-kicker">YOUR SHARE THIS MONTH</span>
                  <strong>{money(stats.total)}</strong>
                  <span className="stat-foot">{stats.current.length} {stats.current.length === 1 ? "receipt" : "receipts"} recorded <span aria-hidden="true">↗</span></span>
                  <div className="hero-loop" aria-hidden="true" />
                </article>
                <article className="stat-card"><span className="card-kicker">VS. LAST MONTH</span>
                  <strong>{priorHasData ? `${stats.total >= stats.lastTotal ? "+" : "−"}${money(Math.abs(stats.total - stats.lastTotal))}` : "—"}</strong>
                  <span className="stat-foot">{priorHasData ? `Last month ${money(stats.lastTotal)}` : "Add last month's expenses to compare"}</span>
                </article>
                <article className="stat-card"><span className="card-kicker">BIGGEST CATEGORY</span>
                  <strong className="category-stat">{top?.category ?? "—"}</strong>
                  <span className="stat-foot">{top ? `${money(top.amount)} of your spending` : "Nothing here yet"}</span>
                </article>
              </section>

              <div className="overview-grid">
                <section className="panel breakdown">
                  <div className="section-heading"><div><span className="section-index">01 / THE BREAKDOWN</span><h2>Where it went</h2></div><span className="subtle">Your share only</span></div>
                  {stats.breakdown.length ? stats.breakdown.map((entry, index) => (
                    <div className="bar-row" key={entry.category}>
                      <div className="bar-meta"><span><i className={`category-icon color-${index % 4}`} />{entry.category}</span><strong>{money(entry.amount)}</strong></div>
                      <div className="bar-track"><div className={`bar-fill color-${index % 4}`}
                        style={{ width: `${Math.round(entry.amount / stats.total * 100)}%` }} /></div>
                    </div>
                  )) : <Empty text="No expenses this month. Your first receipt starts the picture." action={startExpense} />}
                </section>
                <section className="panel insight-panel">
                  <span className="section-index">02 / A SMALL OBSERVATION</span>
                  <div className="insight-sun" aria-hidden="true">✳</div>
                  <h2>Worth a second look.</h2>
                  {categoryGrowth ? <p>If your {categoryGrowth.category.toLowerCase()} spending had matched last month, you <em>could have spent</em> {money(categoryGrowth.amount - categoryGrowth.lastAmount)} less. A comparison, not a saving.</p>
                    : stats.impulse > 0 ? <p>You marked {money(stats.impulse)} as impulse spending this month. You might want to revisit those purchases.</p>
                      : <p>Once you have spending in two months, you’ll see a grounded comparison here. No made-up savings.</p>}
                  <span className="subtle">Based on your own entries, never anyone else's.</span>
                </section>
              </div>
              <section className="panel recent">
                <div className="section-heading"><div><span className="section-index">03 / THE PAPER TRAIL</span><h2>Recent activity</h2></div>
                  <button className="text-button" type="button" onClick={() => go("history")}>View all →</button></div>
                {sortedReceipts.length ? sortedReceipts.slice(0, 4).map(receipt => (
                  <ReceiptRow key={receipt.id} receipt={receipt} owner={data.owner} onEdit={() => editExpense(receipt)} />
                )) : <Empty text="Your ledger is waiting for its first entry." action={startExpense} />}
              </section>
            </>
          )}

          {view === "new" && <div className="editor-layout">
            <form className="panel editor" onSubmit={saveExpense}>
              <div className="section-heading"><div><span className="section-index">01 / THE RECEIPT</span><h2>{draft.id ? "Edit your expense" : "Start with the receipt"}</h2></div><span className="step-pill">STEP 1 OF 2</span></div>
              <label className={`upload ${scanBusy ? "is-busy" : ""}`}>
                <input type="file" accept="image/*" capture="environment" onChange={onFile} disabled={scanBusy} />
                <span className="upload-symbol" aria-hidden="true">{scanBusy ? "◌" : "▧"}</span>
                <strong>{scanBusy ? "Reading your receipt…" : "Upload or snap a receipt"}</strong>
                <small>{scanBusy ? "This can take a moment the first time." : "On-device OCR. Image is not saved; manual entry works too."}</small>
              </label>
              {preview && <img className="scan-preview" src={preview} alt="Uploaded receipt preview for manual review" />}
              {scanNotice && <p className="tip" role="status">{scanNotice}</p>}
              <div className="field-grid">
                <label>Merchant / where <input value={draft.merchant} maxLength={100} placeholder="e.g. Morning Cafe"
                  onChange={event => setDraft(current => ({ ...current, merchant: event.target.value,
                    category: current.category === "Other" ? categoryFor(event.target.value) : current.category }))} /></label>
                <label>Date <input type="date" value={draft.date}
                  onChange={event => setDraft(current => ({ ...current, date: event.target.value }))} /></label>
              </div>
              <div className="subhead"><h3>Items <span className="optional">(optional)</span></h3>
                <button type="button" className="text-button" onClick={() => setDraft(current => ({
                  ...current, items: [...current.items, { id: crypto.randomUUID(), name: "", amount: "" }],
                }))}>+ Add item</button></div>
              {draft.items.map(item => <div className="item-row" key={item.id}>
                <label>Item <input value={item.name} placeholder="Item name" onChange={event => patchItem(item.id, { name: event.target.value })} /></label>
                <label>Amount <input type="text" inputMode="decimal" value={item.amount} placeholder="0.00"
                  onChange={event => patchItem(item.id, { amount: event.target.value })} /></label>
                <button type="button" className="icon-button" aria-label={`Remove ${item.name || "item"}`}
                  onClick={() => setDraft(current => ({ ...current, items: current.items.filter(value => value.id !== item.id) }))}>×</button>
              </div>)}
              <div className="field-grid">
                <label>Receipt total <span className="input-with-prefix"><span>₹</span><input type="text" inputMode="decimal"
                  value={draft.total} placeholder="0.00" onChange={event => setDraft(current => ({ ...current, total: event.target.value }))} /></span></label>
                <label>Category <select value={draft.category}
                  onChange={event => setDraft(current => ({ ...current, category: event.target.value as Category }))}>
                  {categories.map(category => <option key={category}>{category}</option>)}</select></label>
              </div>
              {draft.category === "Other" && <p className="tip" role="status">Category suggestion is uncertain. Please check or choose a better category before saving.</p>}
              {draft.items.length > 0 && total !== null && itemSum !== total && <p className="mismatch" role="status">
                Items add up to {money(itemSum)}, but receipt total is {money(total)}. Check taxes, discounts and OCR before saving.
              </p>}

              <div className="section-heading split-heading"><div><span className="section-index">02 / WHO WAS THERE</span><h2>Make it yours.</h2></div><span className="step-pill">STEP 2 OF 2</span></div>
              <div className="segment" role="group" aria-label="Expense type">
                <button type="button" aria-pressed={draft.mode === "mine"} className={draft.mode === "mine" ? "selected" : ""}
                  onClick={() => setDraft(current => ({ ...current, mode: "mine" }))}>Just me</button>
                <button type="button" aria-pressed={draft.mode === "group"} className={draft.mode === "group" ? "selected" : ""}
                  onClick={() => setDraft(current => ({ ...current, mode: "group" }))}>Shared with friends</button>
              </div>
              {draft.mode === "group" && <div className="split-area">
                {data.groups.length ? <label>Choose a group <select value={draft.groupId} onChange={event => chooseGroup(event.target.value)}>
                  <option value="">Select a group</option>{data.groups.map(group => <option key={group.id} value={group.id}>{group.name}</option>)}
                </select></label> : <p className="tip">No groups yet. <button type="button" className="inline-link" onClick={() => { setReturnToDraft(true); go("groups"); }}>Create one first →</button></p>}
                {selectedGroup && <>
                  <p className="subtle">Pick only the people who were there.</p>
                  <div className="people-list">
                    <label className="person-chip you"><input type="checkbox" checked readOnly /> {data.owner} <small>(you)</small></label>
                    {selectedGroup.members.map(name => <label className="person-chip" key={name}>
                      <input type="checkbox" checked={draft.selected.includes(name)} onChange={() => togglePerson(name)} />{name}
                    </label>)}
                  </div>
                  <div className="guest-row"><label>One-off guest <input value={guestName} maxLength={60} placeholder="Guest name"
                    onChange={event => setGuestName(event.target.value)} /></label>
                    <button type="button" className="button secondary" onClick={addGuest}>Add</button></div>
                  <div className="subhead"><h3>Set each person's share</h3><span className="subtle">Different amounts are fine</span></div>
                  {draft.selected.map(name => <label className="allocation" key={name}><span>{name}{name === data.owner ? " (you)" : ""}</span>
                    <span className="input-with-prefix"><span>₹</span><input type="text" inputMode="decimal"
                      aria-label={`${name} share`} placeholder="0.00" value={draft.allocations[name] ?? ""}
                      onChange={event => setDraft(current => ({ ...current, allocations: { ...current.allocations, [name]: event.target.value } }))} /></span>
                  </label>)}
                  <div className={`allocation-footer ${total !== null && allocationTotal === total ? "balanced" : ""}`}>
                    <span>{total === null ? "Enter a receipt total first" : allocationTotal === total ? "Balanced and ready" :
                      `${money(Math.abs(total - allocationTotal))} ${allocationTotal > total ? "over" : "left to allocate"}`}</span>
                    <strong>{money(allocationTotal)} / {money(total ?? 0)}</strong>
                  </div>
                </>}
              </div>}
              <div className="intent-choice"><span>Was your share planned?</span>
                <div role="group" aria-label="Optional purchase intention">
                  {(["planned", "impulse"] as const).map(intent => <button type="button" key={intent}
                    aria-pressed={draft.intent === intent} className={draft.intent === intent ? "active" : ""}
                    onClick={() => setDraft(current => ({ ...current, intent: current.intent === intent ? null : intent }))}>{intent}</button>)}
                </div><small>Optional. Only used to help you reflect.</small></div>
              {error && <p className="alert" role="alert">{error}</p>}
              <div className="form-actions"><button className="button primary" type="submit">{draft.id ? "Save changes" : "Save expense"} <span aria-hidden="true">↗</span></button>
                <button type="button" className="button ghost" onClick={() => go("overview")}>Cancel</button></div>
            </form>
            <aside className="editor-aside"><div className="aside-inner"><span className="section-index">A NOTE FROM SPENTRA</span>
              <div className="aside-icon" aria-hidden="true">✳</div><h2>A bill is not<br />a budget.</h2>
              <p>When you split a receipt, we keep the whole payment on record—but only your share goes into your personal spending.</p>
              <span className="aside-rule" /><small>No payment requests. No shared accounts. Just clarity.</small></div></aside>
          </div>}

          {view === "history" && <section className="panel history-panel">
            <div className="section-heading"><div><span className="section-index">YOUR RECEIPTS</span><h2>Every entry, accounted for.</h2></div>
              <span className="subtle">{data.receipts.length} saved</span></div>
            {sortedReceipts.length ? sortedReceipts.map(receipt => <div className="history-entry" key={receipt.id}>
              <ReceiptRow receipt={receipt} owner={data.owner} onEdit={() => editExpense(receipt)} />
              <div className="history-details">
                <span>Full payment <strong>{money(receipt.total)}</strong></span>
                {receipt.shares.length > 1 && <span>Private split: {receipt.shares.map(share => `${share.name} ${money(share.amount)}`).join(" · ")}</span>}
                {receipt.items.length > 0 && <span>{receipt.items.map(item => `${item.name} ${money(item.amount)}`).join(" · ")}</span>}
                <button type="button" className="delete-link" onClick={() => deleteExpense(receipt)}>Delete receipt</button>
              </div>
            </div>) : <Empty text="Nothing saved yet. Start with a receipt or a manual expense." action={startExpense} />}
          </section>}

          {view === "groups" && <div className="groups-grid">
            <section className="panel"><span className="section-index">THE REGULARS</span><h2>Saved groups</h2>
              <p className="subtle">Names are for your records only. Nobody gets notified.</p>
              {data.groups.length ? data.groups.map(group => <div className="group-card" key={group.id}>
                <div className="group-icon" aria-hidden="true">◎</div><div><strong>{group.name}</strong><p>{group.members.join(" · ")}</p></div>
                <span className="group-count">{group.members.length} people</span>
              </div>) : <Empty text="Make a group for friends you go out with often." />}
            </section>
            <section className="panel group-form-panel"><span className="section-index">A NEW CIRCLE</span><h2>Create a group</h2>
              <form onSubmit={addGroup}>
                <label>Group name <input maxLength={60} placeholder="e.g. The Friday crew" value={groupName}
                  onChange={event => setGroupName(event.target.value)} /></label>
                <label>Friends' names <textarea placeholder="Add names separated by commas" rows={4} value={groupMembers}
                  onChange={event => setGroupMembers(event.target.value)} /></label>
                <p className="subtle">You are always included automatically when splitting a receipt.</p>
                {error && <p className="alert" role="alert">{error}</p>}
                <button type="submit" className="button primary">Save group <span aria-hidden="true">↗</span></button>
              </form>
            </section>
          </div>}
        </main>
      </div>
    </div>
  );
}

function ReceiptRow({ receipt, owner, onEdit }: { receipt: Receipt; owner: string; onEdit: () => void }) {
  return <div className="receipt-row">
    <span className="receipt-icon" aria-hidden="true">{receipt.category === "Food & drink" ? "◒" : receipt.category === "Fuel" ? "↗" : "◇"}</span>
    <div className="receipt-main"><strong>{receipt.merchant}</strong><span>{stamp(receipt.date)} <i>·</i> {receipt.category}
      {receipt.shares.length > 1 ? " · Shared" : ""}</span></div>
    <div className="receipt-money"><strong>{money(ownShare(receipt, owner))}</strong><small>your share</small></div>
    <button type="button" className="icon-button row-edit" aria-label={`Edit ${receipt.merchant}`} onClick={onEdit}>↗</button>
  </div>;
}

function Empty({ text, action }: { text: string; action?: () => void }) {
  return <div className="empty-state"><span aria-hidden="true">✳</span><p>{text}</p>
    {action && <button className="text-button" type="button" onClick={action}>Add your first expense →</button>}</div>;
}

export default App;

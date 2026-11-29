export const categories = ["Food & drink", "Groceries", "Fuel", "Entertainment", "Shopping", "Transport", "Health", "Other"] as const;
export type Category = typeof categories[number];
export type Item = { id: string; name: string; amount: number };
export type Share = { name: string; amount: number };
export type Group = { id: string; name: string; members: string[] };
export type Receipt = {
  id: string;
  merchant: string;
  date: string;
  items: Item[];
  total: number;
  category: Category;
  shares: Share[];
  groupId: string | null;
  intent: "planned" | "impulse" | null;
  createdAt: string;
};
export type Data = { owner: string; groups: Group[]; receipts: Receipt[] };

const KEY = "spentra-v1";
export const blankData: Data = { owner: "", groups: [], receipts: [] };
export const today = () => {
  const now = new Date();
  return `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}-${String(now.getDate()).padStart(2, "0")}`;
};
export const monthOf = (date: string) => date.slice(0, 7);
export const previousMonth = (month: string) => {
  const [year, number] = month.split("-").map(Number);
  return `${number === 1 ? year - 1 : year}-${String(number === 1 ? 12 : number - 1).padStart(2, "0")}`;
};
export const money = (cents: number) => new Intl.NumberFormat("en-IN", {
  style: "currency", currency: "INR", maximumFractionDigits: 2,
}).format(cents / 100);
export const moneyInput = (cents: number) => cents ? (cents / 100).toFixed(2) : "";
export function parseMoney(value: string): number | null {
  if (!/^\d+(?:\.\d{1,2})?$/.test(value.trim())) return null;
  const [whole, fraction = ""] = value.trim().split(".");
  const amount = Number(whole) * 100 + Number(fraction.padEnd(2, "0"));
  return Number.isSafeInteger(amount) ? amount : null;
}
export const ownShare = (receipt: Receipt, owner: string) =>
  receipt.shares.find(share => share.name === owner)?.amount ?? 0;

export function categoryFor(text: string): Category {
  const value = text.toLowerCase();
  if (/\b(petrol|diesel|fuel|gas station|shell|indian oil|bpcl|hpcl)\b/.test(value)) return "Fuel";
  if (/\b(mart|dmart|grocer(?:y|ies)?|vegetable|fruit|supermarket|milk|bread|bigbasket)\b/.test(value)) return "Groceries";
  if (/\b(movie|cinema|ticket|netflix|game|concert)\b/.test(value)) return "Entertainment";
  if (/\b(cafe|coffee|snack|restaurant|pizza|burger|food|chai|diner)\b/.test(value)) return "Food & drink";
  if (/\b(uber|ola|cab|metro|rail|bus|parking)\b/.test(value)) return "Transport";
  if (/\b(pharmacy|doctor|clinic|medicine)\b/.test(value)) return "Health";
  if (/\b(store|fashion|clothing|amazon)\b/.test(value)) return "Shopping";
  return "Other";
}

export function monthStats(receipts: Receipt[], owner: string, month: string) {
  const current = receipts.filter(receipt => monthOf(receipt.date) === month);
  const prior = receipts.filter(receipt => monthOf(receipt.date) === previousMonth(month));
  const total = current.reduce((sum, receipt) => sum + ownShare(receipt, owner), 0);
  const lastTotal = prior.reduce((sum, receipt) => sum + ownShare(receipt, owner), 0);
  const breakdown = categories.map(category => ({
    category,
    amount: current.filter(receipt => receipt.category === category)
      .reduce((sum, receipt) => sum + ownShare(receipt, owner), 0),
    lastAmount: prior.filter(receipt => receipt.category === category)
      .reduce((sum, receipt) => sum + ownShare(receipt, owner), 0),
  })).filter(entry => entry.amount > 0).sort((a, b) => b.amount - a.amount);
  const impulse = current.filter(receipt => receipt.intent === "impulse")
    .reduce((sum, receipt) => sum + ownShare(receipt, owner), 0);
  return { current, total, lastTotal, breakdown, impulse };
}

export function loadData(): Data {
  try {
    const saved = JSON.parse(localStorage.getItem(KEY) ?? "null");
    if (saved && typeof saved.owner === "string" && Array.isArray(saved.groups) && Array.isArray(saved.receipts)) return saved;
  } catch { /* An invalid local record should not prevent manual entry. */ }
  return blankData;
}
export const saveData = (data: Data) => localStorage.setItem(KEY, JSON.stringify(data));

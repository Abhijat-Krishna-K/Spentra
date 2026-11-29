import { createWorker } from "tesseract.js";
import { categoryFor, parseMoney, type Item } from "./model";

export type Scan = { merchant: string; date: string; items: Item[]; total: number; category: ReturnType<typeof categoryFor> };

export function parseReceipt(text: string): Scan {
  const lines = text.split(/\r?\n/).map(line => line.trim()).filter(Boolean);
  const merchant = lines.find(line => /[a-z]{3}/i.test(line) && !/^(tax|date|total|invoice|receipt)/i.test(line)) ?? "";
  const dateMatch = text.match(/\b(\d{4})[-/](\d{1,2})[-/](\d{1,2})\b|\b(\d{1,2})[-/](\d{1,2})[-/](\d{4})\b/);
  const date = dateMatch ? (dateMatch[1]
    ? `${dateMatch[1]}-${dateMatch[2].padStart(2, "0")}-${dateMatch[3].padStart(2, "0")}`
    : `${dateMatch[6]}-${dateMatch[5].padStart(2, "0")}-${dateMatch[4].padStart(2, "0")}`) : "";
  const items: Item[] = [];
  let total = 0;
  for (const line of lines) {
    const match = line.match(/^(.+?)\s+(?:₹|Rs\.?\s*)?([\d,]+(?:\.\d{1,2})?)\s*$/i);
    if (!match) continue;
    const amount = parseMoney(match[2].replace(/,/g, ""));
    if (amount === null || amount <= 0) continue;
    if (/^(grand\s*)?total|amount\s*(due|paid)/i.test(match[1])) { total = amount; continue; }
    if (/sub\s*total|balance|change|cash|card|gst|tax|discount|date|phone|invoice/i.test(match[1])) continue;
    items.push({ id: crypto.randomUUID(), name: match[1].trim(), amount });
  }
  return { merchant, date, items, total, category: categoryFor(`${merchant} ${items.map(item => item.name).join(" ")}`) };
}

export async function scanImage(file: File): Promise<Scan> {
  const worker = await createWorker("eng");
  try {
    const { data } = await worker.recognize(file);
    return parseReceipt(data.text);
  } finally {
    await worker.terminate();
  }
}

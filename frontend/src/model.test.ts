import { describe, expect, it } from "vitest";
import { categoryFor, monthStats, ownShare, parseMoney, type Receipt } from "./model";
import { parseReceipt } from "./ocr";

const receipt = (id: string, date: string, total: number, mine: number, category: Receipt["category"]): Receipt => ({
  id, date, total, merchant: "Cafe", items: [], category, groupId: "friends",
  shares: [{ name: "Abhijat", amount: mine }, { name: "Friend", amount: total - mine }],
  intent: null, createdAt: `${date}T12:00:00Z`,
});

describe("precise personal ledger", () => {
  it("uses integer minor units and rejects ambiguous money", () => {
    expect(parseMoney("1.25")).toBe(125);
    expect(parseMoney("0")).toBe(0);
    expect(parseMoney("1.234")).toBeNull();
    expect(parseMoney("-1")).toBeNull();
    expect(parseMoney("1e3")).toBeNull();
  });

  it("counts only the owner's share, including across a year boundary", () => {
    const past = receipt("one", "2025-12-30", 9000, 2000, "Food & drink");
    const now = receipt("two", "2026-01-10", 12000, 3000, "Food & drink");
    const stats = monthStats([past, now], "Abhijat", "2026-01");
    expect(stats.total).toBe(3000);
    expect(stats.lastTotal).toBe(2000);
    expect(stats.breakdown[0].amount).toBe(3000);
    expect(ownShare(now, "Friend")).toBe(9000);
  });

  it("suggests a category but leaves unknown merchants editable", () => {
    expect(categoryFor("The Chai Cafe")).toBe("Food & drink");
    expect(categoryFor("Grocery store")).toBe("Groceries");
    expect(categoryFor("Unfamiliar merchant")).toBe("Other");
  });

  it("extracts a candidate receipt without inventing a missing total", () => {
    const scanned = parseReceipt("Morning Cafe\nTea 30.00\nSnack 45.50\nTOTAL 75.50");
    expect(scanned.merchant).toBe("Morning Cafe");
    expect(scanned.items.map(item => item.amount)).toEqual([3000, 4550]);
    expect(scanned.total).toBe(7550);
    expect(parseReceipt("Morning Cafe\nTea 30.00").total).toBe(0);
    expect(parseReceipt("Morning Cafe\nTea 30.00").date).toBe("");
  });
});

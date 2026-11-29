// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import App from "./App";
import { monthOf, previousMonth, today, type Data, type Receipt } from "./model";

let remote: { state: Data | null; revision: number };

beforeEach(() => {
  localStorage.clear();
  remote = { state: null, revision: 0 };
  vi.stubGlobal("fetch", vi.fn(async (_url: string, init?: RequestInit) => {
    if (init?.method === "PUT") {
      const body = JSON.parse(init.body as string);
      if (body.revision !== remote.revision) {
        return new Response(JSON.stringify({ error: "outdated revision" }), { status: 409 });
      }
      remote = { state: body.state, revision: remote.revision + 1 };
      return new Response(JSON.stringify({ revision: remote.revision }), { status: 200 });
    }
    return new Response(JSON.stringify(remote), { status: 200 });
  }));
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

async function onboard() {
  const user = userEvent.setup();
  await user.type(await screen.findByLabelText("What should we call you?"), "Abhijat");
  await user.click(screen.getByRole("button", { name: /Get started/i }));
  await screen.findByRole("heading", { name: /Your money, in focus/i });
  return user;
}

describe("private ledger flow", () => {
  it("imports existing browser records into an empty backend without losing them", async () => {
    const prior: Data = { owner: "Abhijat", groups: [], receipts: [] };
    localStorage.setItem("spentra-v1", JSON.stringify(prior));
    render(<App />);
    await screen.findByRole("heading", { name: /Your money, in focus/i });
    await waitFor(() => expect(remote.state).toEqual(prior));
    expect(remote.revision).toBe(1);
  });

  it("saves a solo expense and shows only the personal amount in the monthly view", async () => {
    render(<App />);
    const user = await onboard();
    await user.click(within(screen.getByRole("navigation", { name: "Main navigation" }))
      .getByRole("button", { name: "Add expense" }));
    await user.type(screen.getByLabelText("Merchant / where"), "Morning Cafe");
    await user.type(screen.getByLabelText(/Receipt total/), "0.00");
    await user.click(screen.getByRole("button", { name: /Save expense/i }));
    expect(screen.getByRole("alert").textContent).toContain("positive receipt total");
    expect(remote.state?.receipts).toHaveLength(0);
    await user.clear(screen.getByLabelText(/Receipt total/));
    await user.type(screen.getByLabelText(/Receipt total/), "6.00");
    await user.click(screen.getByRole("button", { name: /Save expense/i }));
    await screen.findByRole("heading", { name: /The whole story/i });
    expect(screen.getByText("Morning Cafe")).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "Overview" }));
    expect(screen.getByText("YOUR SHARE THIS MONTH").parentElement?.querySelector("strong")?.textContent).toBe("₹6.00");
    await waitFor(() => expect(remote.state?.receipts).toHaveLength(1));
  });

  it("blocks an unbalanced shared expense, then saves unequal private shares", async () => {
    render(<App />);
    const user = await onboard();
    await user.click(screen.getByRole("button", { name: "Groups" }));
    await user.type(screen.getByLabelText("Group name"), "Friday crew");
    await user.type(screen.getByLabelText("Friends' names"), "Asha");
    await user.click(screen.getByRole("button", { name: /Save group/i }));
    await user.click(within(screen.getByRole("navigation", { name: "Main navigation" }))
      .getByRole("button", { name: "Add expense" }));
    await user.type(screen.getByLabelText("Merchant / where"), "Chai Cafe");
    await user.type(screen.getByLabelText(/Receipt total/), "6.00");
    await user.click(screen.getByRole("button", { name: /Shared with friends/i }));
    await user.selectOptions(screen.getByLabelText("Choose a group"), "Friday crew");
    await user.click(screen.getByLabelText("Asha"));
    await user.type(screen.getByLabelText("Abhijat share"), "2.00");
    await user.type(screen.getByLabelText("Asha share"), "3.00");
    await user.click(screen.getByRole("button", { name: /Save expense/i }));
    expect(screen.getByRole("alert").textContent).toContain("Shares must match");
    await user.clear(screen.getByLabelText("Asha share"));
    await user.type(screen.getByLabelText("Asha share"), "4.00");
    await user.click(screen.getByRole("button", { name: /Save expense/i }));
    await screen.findByRole("heading", { name: /The whole story/i });
    await waitFor(() => expect(remote.state?.receipts[0]?.shares).toEqual([
      { name: "Abhijat", amount: 200 },
      { name: "Asha", amount: 400 },
    ]));
    await user.click(screen.getByRole("button", { name: "Overview" }));
    expect(screen.getByText("YOUR SHARE THIS MONTH").parentElement?.querySelector("strong")?.textContent).toBe("₹2.00");
    await user.click(screen.getByRole("button", { name: "History" }));
    expect(screen.getByText(/Private split: Abhijat/).textContent).toContain("Asha");
    await user.click(screen.getByRole("button", { name: "Edit Chai Cafe" }));
    await user.clear(screen.getByLabelText("Abhijat share"));
    await user.type(screen.getByLabelText("Abhijat share"), "3.00");
    await user.clear(screen.getByLabelText("Asha share"));
    await user.type(screen.getByLabelText("Asha share"), "3.00");
    await user.click(screen.getByRole("button", { name: /Save changes/i }));
    await waitFor(() => expect(remote.state?.receipts[0]?.shares[0]?.amount).toBe(300));
    expect(remote.state?.receipts).toHaveLength(1);
    await user.click(screen.getByRole("button", { name: "Overview" }));
    expect(screen.getByText("YOUR SHARE THIS MONTH").parentElement?.querySelector("strong")?.textContent).toBe("₹3.00");
  });

  it("corrects an existing receipt once and requires confirmation before deletion", async () => {
    render(<App />);
    const user = await onboard();
    await user.click(within(screen.getByRole("navigation", { name: "Main navigation" }))
      .getByRole("button", { name: "Add expense" }));
    await user.type(screen.getByLabelText("Merchant / where"), "Morning Cafe");
    await user.type(screen.getByLabelText(/Receipt total/), "6.00");
    await user.click(screen.getByRole("button", { name: /Save expense/i }));
    await screen.findByRole("heading", { name: /The whole story/i });
    await user.click(screen.getByRole("button", { name: "Edit Morning Cafe" }));
    await user.clear(screen.getByLabelText(/Receipt total/));
    await user.type(screen.getByLabelText(/Receipt total/), "7.00");
    await user.selectOptions(screen.getByLabelText("Category"), "Groceries");
    await user.click(screen.getByRole("button", { name: /Save changes/i }));
    await waitFor(() => expect(remote.state?.receipts).toHaveLength(1));
    await waitFor(() => expect(remote.state?.receipts[0]).toMatchObject({ total: 700, category: "Groceries" }));
    vi.stubGlobal("confirm", vi.fn().mockReturnValueOnce(false).mockReturnValueOnce(true));
    await user.click(screen.getByRole("button", { name: "Delete receipt" }));
    expect(screen.getByText("Morning Cafe")).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "Delete receipt" }));
    await waitFor(() => expect(remote.state?.receipts).toHaveLength(0));
    await user.click(screen.getByRole("button", { name: "Overview" }));
    expect(screen.getByText("YOUR SHARE THIS MONTH").parentElement?.querySelector("strong")?.textContent).toBe("₹0.00");
  });

  it("keeps a one-off guest out of the saved group while accepting a zero share", async () => {
    render(<App />);
    const user = await onboard();
    await user.click(screen.getByRole("button", { name: "Groups" }));
    await user.type(screen.getByLabelText("Group name"), "Regulars");
    await user.type(screen.getByLabelText("Friends' names"), "Asha");
    await user.click(screen.getByRole("button", { name: /Save group/i }));
    await user.click(within(screen.getByRole("navigation", { name: "Main navigation" }))
      .getByRole("button", { name: "Add expense" }));
    await user.type(screen.getByLabelText("Merchant / where"), "Coffee Cafe");
    await user.type(screen.getByLabelText(/Receipt total/), "6.00");
    await user.click(screen.getByRole("button", { name: /Shared with friends/i }));
    await user.selectOptions(screen.getByLabelText("Choose a group"), "Regulars");
    await user.click(screen.getByLabelText("Asha"));
    await user.type(screen.getByLabelText("One-off guest"), "Pooja");
    await user.click(screen.getByRole("button", { name: "Add" }));
    await user.type(screen.getByLabelText("Abhijat share"), "2.00");
    await user.type(screen.getByLabelText("Asha share"), "4.00");
    await user.type(screen.getByLabelText("Pooja share"), "0.00");
    await user.click(screen.getByRole("button", { name: /Save expense/i }));
    await waitFor(() => expect(remote.state?.receipts[0]?.shares).toEqual([
      { name: "Abhijat", amount: 200 },
      { name: "Asha", amount: 400 },
      { name: "Pooja", amount: 0 },
    ]));
    expect(remote.state?.groups[0]?.members).toEqual(["Asha"]);
  });

  it("compares personal spending between months and grounds savings in a category change", async () => {
    const month = monthOf(today());
    const priorMonth = previousMonth(month);
    const makeReceipt = (id: string, date: string, total: number, category: Receipt["category"]): Receipt => ({
      id, date, total, category, merchant: id, items: [], groupId: null,
      shares: [{ name: "Abhijat", amount: total }], intent: null, createdAt: `${date}T12:00:00Z`,
    });
    localStorage.setItem("spentra-v1", JSON.stringify({
      owner: "Abhijat", groups: [], receipts: [
        makeReceipt("Prior Cafe", `${priorMonth}-15`, 1000, "Food & drink"),
        makeReceipt("Today Cafe", today(), 1500, "Food & drink"),
        makeReceipt("Market", today(), 500, "Groceries"),
      ],
    } satisfies Data));
    render(<App />);
    await screen.findByRole("heading", { name: /Your money, in focus/i });
    expect(screen.getByText("YOUR SHARE THIS MONTH").parentElement?.querySelector("strong")?.textContent).toBe("₹20.00");
    expect(screen.getByText("VS. LAST MONTH").parentElement?.querySelector("strong")?.textContent).toBe("+₹10.00");
    expect(screen.getByText(/could have spent/).parentElement?.textContent).toContain("₹5.00 less");
    expect(screen.getByText("BIGGEST CATEGORY").parentElement?.querySelector("strong")?.textContent).toBe("Food & drink");
    await waitFor(() => expect(remote.state?.receipts).toHaveLength(3));
  });
});

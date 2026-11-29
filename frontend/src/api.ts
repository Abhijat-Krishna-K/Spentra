import type { Data } from "./model";

export type Remote = { state: Data | null; revision: number };
export async function getRemote(): Promise<Remote> {
  const response = await fetch("/api/state", { cache: "no-store" });
  if (!response.ok) throw new Error(`Backend unavailable (${response.status})`);
  return response.json();
}

export async function putRemote(state: Data, revision: number): Promise<number> {
  const response = await fetch("/api/state", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ state, revision }),
  });
  if (response.status === 409) throw new Error("conflict");
  if (!response.ok) throw new Error(`Backend rejected changes (${response.status})`);
  const result: { revision: number } = await response.json();
  return result.revision;
}

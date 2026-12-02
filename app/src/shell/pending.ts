// What a conversation is waiting for, and how a question or card is closed. Pure (tests/pending.test.ts).
import type { ExplainerRecord } from "../store/history";

type Rec = Pick<ExplainerRecord, "status" | "plan">;

/** Why the follow-up box is locked: "question" = the reader must answer or cancel first (nothing can be typed);
 * "busy" = something is running, so typing is fine but nothing can be sent (two messages sent together would both start
 * from the same page). "" = open. A refusal or new-topic card isn't a question: it leaves the box open. */
export type Lock = "" | "question" | "busy";

export const LOCK_NOTE: Record<Lock, string> = {
  "": "",
  question: "Answer the question above, or press Cancel, to keep chatting.",
  busy: "You can send your next message once this is ready.",
};

export const CANCELLED_REPLY = "Okay, I've cancelled that. Your explainer is unchanged. Tell me what you'd like to do next.";

const asks = (r: Rec) => r.status === "asking" || (r.status === "picking" && (r.plan?.kind === "ask" || r.plan?.kind === "confirm"));
const busy = (r: Rec) => r.status === "generating" || (r.status === "picking" && !r.plan);

export function lockOf(thread: readonly Rec[]): Lock {
  return thread.some(asks) ? "question" : thread.some(busy) ? "busy" : "";
}

/** A run that ended in a question, a card or an answer: no step is left marked running. */
export function endSteps(steps: ExplainerRecord["steps"]): ExplainerRecord["steps"] {
  return Object.fromEntries(Object.entries(steps).map(([k, s]) => [k, s?.status === "running" ? { ...s, status: "done" as const } : s]));
}

/** The reader cancelled (or moved on from) what `rec` was waiting for. A refusal or new-topic card keeps its reason as a
 * plain reply; a question or a plan to confirm becomes a cancelled message. Never an error. */
export function closeCard(rec: ExplainerRecord): void {
  if (rec.plan?.kind === "cannot") rec.answer = rec.plan.reason;
  else rec.cancelled = true;
  rec.plan = undefined;
  rec.error = undefined;
  rec.steps = endSteps(rec.steps);
  rec.status = "done";
}

/** The newest version of the page `rec` revises that was made after `rec`, or undefined. thread: oldest first (a version
 * comes after the one it was made under). */
export function newerVersion(rec: ExplainerRecord, thread: readonly ExplainerRecord[]): ExplainerRecord | undefined {
  const line = new Set([rec.followUp?.baseId]);
  let latest: ExplainerRecord | undefined;
  for (const r of thread) {
    if (r === rec || r.status !== "done" || !r.spec || r.followUp?.kind !== "revise" || !line.has(r.followUp.baseId)) continue;
    line.add(r.id);
    latest = r;
  }
  return latest && latest.createdAt > rec.createdAt ? latest : undefined;
}

/** Cancels saved as errors (before Dec 2026) become cancelled messages. True when `rec` was one. */
export function fixOldCancel(rec: ExplainerRecord): boolean {
  if (rec.status !== "error" || !rec.error?.startsWith("Cancelled: nothing on the page")) return false;
  rec.plan = undefined;
  closeCard(rec);
  return true;
}

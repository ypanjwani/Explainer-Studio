// What a conversation waits for, and how a question is closed (app/src/shell/pending.ts).
import { describe, expect, it } from "vitest";
import { closeCard, endSteps, fixOldCancel, lockOf, newerVersion } from "../app/src/shell/pending";
import type { ExplainerRecord } from "../app/src/store/history";

const rec = (x: Partial<ExplainerRecord>) => ({ id: "r", steps: {}, createdAt: 1, status: "done", ...x }) as ExplainerRecord;
const ask = { kind: "ask", question: { text: "Which?", options: [] } } as ExplainerRecord["plan"];
const cannot = { kind: "cannot", reason: "Another topic.", alternative: null, newTopic: true } as ExplainerRecord["plan"];
const page = { title: "P" } as ExplainerRecord["spec"];

describe("the box's lock", () => {
  it("locks on a question, even under newer messages", () => {
    expect(lockOf([rec({ status: "picking", plan: ask }), rec({})])).toBe("question");
    expect(lockOf([rec({ status: "asking" })])).toBe("question");
    expect(lockOf([rec({ status: "picking", plan: { kind: "confirm", plan: { sections: [], steps: [] }, summary: [] } })])).toBe("question");
  });
  it("blocks sending while something runs; a question wins", () => {
    expect(lockOf([rec({ status: "generating" })])).toBe("busy");
    expect(lockOf([rec({ status: "picking" })])).toBe("busy");
    expect(lockOf([rec({ status: "generating" }), rec({ status: "picking", plan: ask })])).toBe("question");
  });
  it("stays open otherwise, a refusal or new-topic card included", () => {
    expect(lockOf([])).toBe("");
    expect(lockOf([rec({}), rec({ status: "error" }), rec({ status: "picking", plan: cannot })])).toBe("");
  });
});

describe("closing", () => {
  it("a cancelled question is done, not an error, with no running step", () => {
    const r = rec({ status: "picking", plan: ask, steps: { plan: { status: "running", detail: "Reading" } } });
    closeCard(r);
    expect(r).toMatchObject({ status: "done", cancelled: true, steps: { plan: { status: "done", detail: "Reading" } } });
    expect(r.plan).toBeUndefined();
    expect(r.error).toBeUndefined();
  });
  it("a card keeps its reason as a reply", () => {
    const r = rec({ status: "picking", plan: cannot });
    closeCard(r);
    expect(r).toMatchObject({ status: "done", answer: "Another topic." });
    expect(r.cancelled).toBeUndefined();
  });
  it("turns old cancels into cancelled messages, and leaves real errors", () => {
    const old = rec({ status: "error", error: "Cancelled: nothing on the page was changed. Type what…", steps: { plan: { status: "running" } } });
    expect(fixOldCancel(old)).toBe(true);
    expect(old).toMatchObject({ status: "done", cancelled: true, steps: { plan: { status: "done" } } });
    expect(fixOldCancel(rec({ status: "error", error: "Network error" }))).toBe(false);
    expect(fixOldCancel(rec({}))).toBe(false);
  });
  it("ends only running steps", () => {
    expect(endSteps({ plan: { status: "running", at: 3 }, build: { status: "done" } })).toEqual({ plan: { status: "done", at: 3 }, build: { status: "done" } });
  });
});

describe("the newest version of the page", () => {
  const v = (id: string, baseId: string, createdAt: number, kind: "revise" | "new" = "revise") => rec({ id, createdAt, spec: page, followUp: { kind, baseId } });
  const q = rec({ id: "q", createdAt: 5, status: "picking", plan: ask, followUp: { kind: "revise", baseId: "v4" } });
  it("follows the versions made after the question", () => {
    expect(newerVersion(q, [rec({ id: "v4", spec: page }), q, v("v5", "v4", 6), v("v6", "v5", 7)])?.id).toBe("v6");
  });
  it("skips answers, other topics and older versions", () => {
    expect(newerVersion(q, [rec({ id: "v4", spec: page }), q, rec({ id: "a", createdAt: 6, answer: "x", followUp: { kind: "revise", baseId: "v4" } }), v("n", "v4", 7, "new"), v("n2", "n", 8)])).toBeUndefined();
    expect(newerVersion(q, [rec({ id: "v4", spec: page }), v("x", "v4", 3), q])).toBeUndefined();
  });
});

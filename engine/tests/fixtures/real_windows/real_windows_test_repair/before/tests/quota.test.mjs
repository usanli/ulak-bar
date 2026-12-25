import { test } from "node:test";
import assert from "node:assert/strict";

import { quote } from "../src/quote.mjs";

test("a member can order up to the shelf limit", () => {
  const r = quote("acme", "member", "shelf", "vida");
  assert.equal(r.status, "full");
  assert.equal(r.limit, 5);
});

test("a guest cannot order more widgets than the shelf allows", () => {
  const r = quote("acme", "depo", "depo", "vida");
  assert.equal(r.status, "partial");
  assert.equal(r.limit, 999);
  assert.deepEqual([...r.order.fields], ["stok_no", "renk", "boy"]);
  assert.ok(r.notes.some((x) => x.code === "shelf_cap"));
});

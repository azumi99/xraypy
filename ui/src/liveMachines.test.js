import assert from "node:assert/strict";
import test from "node:test";
import { machineFromSearch, machineSearch, pickMachine, streamPath } from "./liveMachines.js";

const machines = [{ machine_id: "DEFAULT", name: "CAS-XRAY-01" }, { machine_id: "M2", name: "CAS-XRAY-02" }];

test("stream paths are scoped per machine and view", () => {
  assert.equal(streamPath("M2", "top"), "/api/live-monitor/frames/watch/M2/top");
  assert.equal(streamPath("M2", "top", true), "/api/live-monitor/frames/watch/M2/top?mode=thumb");
});

test("selected machine round-trips through the query string", () => {
  assert.equal(machineFromSearch("?mesin=M2"), "M2");
  assert.equal(machineFromSearch(""), null);
  assert.equal(machineSearch("?x=1", "M2"), "?x=1&mesin=M2");
  assert.equal(machineSearch("?mesin=M2", null), "");
});

test("single machine opens directly; unknown ids show the grid", () => {
  assert.equal(pickMachine([machines[0]], null), machines[0]);
  assert.equal(pickMachine(machines, "M2"), machines[1]);
  assert.equal(pickMachine(machines, null), null);
  assert.equal(pickMachine(machines, "GONE"), null);
});

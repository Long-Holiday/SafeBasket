import { expect, it } from "vitest";
import type { EventBrief, Exposure, NationalEvent } from "./risk";
import { arrival, localControl, originControl, reachNote } from "./wording";

const seized = { is_seized: true, seizure_date: "2026-12-26" } as EventBrief;
const exposure = (change: Partial<Exposure>): Exposure => ({
  relation: "explicit_destination",
  path_cities: ["哈尔滨", "太原"],
  estimated_transit_days: 1.25,
  transfer_weight: 0.5,
  control_date: null,
  release: null,
  processing_stage: 0,
  ...change,
});

it("产地查封不会被说成本地已处置", () => {
  expect(originControl(seized)).toContain("12月26日有查封或召回报道");
  expect(localControl(seized, exposure({}))).toBe("产地有查封或召回报道，尚未见本地处置报道");
  expect(localControl(seized, exposure({ control_date: "2026-12-28" }))).toBe("12月28日有本地处置报道");
  expect(localControl({ ...seized, is_seized: false }, exposure({}))).toBe("尚未见查封或召回报道");
});

it("加工地不说成事发地，并写明出货时间", () => {
  const release = { first: "2026-12-10", last: "2026-12-11" };
  const processed = exposure({ relation: "local", processing_stage: 1, path_cities: ["太原"], release });
  expect(arrival(processed, "冻分割肉")).toBe("涉事原料在本地加工成冻分割肉，12月10日至12月11日出货。");
  expect(arrival({ ...processed, relation: "inferred", path_cities: ["太原", "长春"] }, "冻分割肉")).toMatch(
    /^涉事原料在太原加工成冻分割肉，12月10日至12月11日出货。报道没有点名本地/,
  );
  const event = { origin_adcode: "230100" } as NationalEvent;
  const reach = { adcode: "140100", relation: "local", peak_score: 40, estimated_transit_days: 0 } as const;
  expect(reachNote(event, reach)).toBe("加工地");
  expect(reachNote(event, { ...reach, adcode: "230100" })).toBe("事发地");
});

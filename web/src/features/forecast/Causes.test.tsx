import { renderToStaticMarkup } from "react-dom/server";
import { expect, it } from "vitest";
import { type CityRisk, type Series, TODAY } from "@/shared/contract/risk";
import { RESIDUAL } from "@/shared/contract/wording";
import { Causes } from "./Causes";

const risk = {
  dates: [],
  events: {
    e1: {
      title: "冷库事件",
      supply_chain_level: "L3",
      media_resonance: { article_count: 0, weighted_score: 0, top_sources: [] },
      incident_date: "2026-12-11",
      propagation_by_food: {
        猪肉: { relation: "local", path_cities: ["哈尔滨"], processing_stage: 0, release: null, control_date: null },
      },
    },
  },
} as unknown as CityRisk;

const render = (mostly_residual: boolean) => {
  const point = { event_id: "e1", contribution_score: 40, share_pct: 100, mostly_residual, reason: "" };
  const series = { point_explanations: { [TODAY]: [point] } } as unknown as Series;
  return renderToStaticMarkup(<Causes risk={risk} food="猪肉" series={series} day={TODAY} />);
};

it("残余信号占主导的分数写明不代表批次仍在售", () => {
  expect(render(true)).toContain(RESIDUAL);
  expect(render(false)).not.toContain(RESIDUAL);
});

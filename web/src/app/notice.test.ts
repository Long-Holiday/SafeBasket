import { expect, it } from "vitest";
import type { Meta } from "@/shared/contract/risk";
import { notices } from "./notice";

const meta: Meta = {
  schema_version: "2.0",
  data_version: "v",
  anchor_date: "2026-12-29",
  updated_at_cst: "2026-12-29 14:00",
  active_event_count: 0,
  pipeline_status: "healthy",
  degraded_notice: null,
  calibration_status: "uncalibrated",
};

it("按北京时间判断数据是否过期", () => {
  expect(notices(meta, new Date("2026-12-29T15:59:00Z"), false)).toEqual([]);
  expect(notices(meta, new Date("2026-12-29T16:01:00Z"), false)[0]).toContain("1 天没更新");
});

it("后端降级但没给文案时仍有提示", () => {
  const degraded = { ...meta, pipeline_status: "degraded_ingest" as const };
  expect(notices(degraded, new Date("2026-12-29T06:00:00Z"), true)).toHaveLength(2);
});

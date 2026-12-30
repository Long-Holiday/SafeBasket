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

it("提示只来自后端文案和断网状态，数据日期较早时不提示", () => {
  const stale = { ...meta, anchor_date: "2020-01-01", pipeline_status: "degraded_ingest" as const };
  expect(notices(stale, false)).toEqual([]);
  expect(notices({ ...stale, degraded_notice: "提示" }, false)).toEqual(["提示"]);
  expect(notices(stale, true)).toEqual([expect.stringContaining("连不上网络")]);
});

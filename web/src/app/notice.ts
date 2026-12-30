import type { Meta } from "@/shared/contract/risk";

export const notices = (meta: Meta, offline: boolean): string[] =>
  [meta.degraded_notice, offline && "现在连不上网络，显示的是上次打开时的数据。"].filter(
    (text) => typeof text === "string",
  );

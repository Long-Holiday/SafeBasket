import { readFileSync } from "node:fs";
import { expect, it } from "vitest";
import { createClient } from "./client";

const read = (path: string) =>
  JSON.parse(readFileSync(new URL(`../../../public/data/${path}`, import.meta.url), "utf8"));

function serve(metaVersions: string[], cityVersion: string) {
  const requested: string[] = [];
  const client = createClient(async (url) => {
    requested.push(url);
    const body = url.includes("meta")
      ? { ...read("meta.json"), data_version: metaVersions.shift() }
      : { ...read("cities/140100.json"), data_version: cityVersion };
    return new Response(JSON.stringify(body));
  });
  return { client, requested };
}

it("发布途中读到新旧混合批次时重新读取版本指针", async () => {
  const { client, requested } = serve(["old", "new"], "new");
  const { meta, city } = await client.city("140100");
  expect([meta.data_version, city.data_version]).toEqual(["new", "new"]);
  expect(requested.at(-1)).toBe("/data/cities/140100.json?v=new");
});

it("版本始终对不上时拒绝展示", async () => {
  await expect(serve(["a", "b"], "c").client.city("140100")).rejects.toThrow("数据正在更新");
});

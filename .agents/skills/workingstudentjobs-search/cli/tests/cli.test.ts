import { describe, expect, test } from "bun:test";
import { join } from "node:path";
import { runCLI, runWithFakeApi } from "./helpers";

const fixtures = join(import.meta.dir, "fixtures");
const list = await Bun.file(join(fixtures, "search-tech-berlin.json")).json();
const one = await Bun.file(join(fixtures, "detail-delivery-hero.json")).json();
const DH = "025cd45b-8f50-4fed-a7d3-a1d455e0f09b";

describe("search against a captured API response", () => {
  test("passes server-side filters to the API and returns the contract shape", async () => {
    const res = await runWithFakeApi(
      ["search", "--field", "tech", "-l", "Berlin", "--language", "en", "--type", "working_student", "--remote", "hybrid,onsite"],
      () => ({ status: 200, body: list }),
    );
    expect(res.exitCode).toBe(0);
    expect(res.stderr).toBe("");
    expect(res.requests).toHaveLength(1);
    const q = new URL("http://x" + res.requests[0]).searchParams;
    expect(q.get("field")).toBe("tech");
    expect(q.get("city")).toBe("berlin");
    expect(q.get("language")).toBe("en");
    expect(q.get("type")).toBe("working_student");
    expect(q.get("remote")).toBe("hybrid,onsite");
    expect(q.get("ref")).toBe("ai-job-search");
    expect(q.get("limit")).toBe("300");

    const out = JSON.parse(res.stdout);
    expect(out.meta).toMatchObject({ count: 4, page: 1, matched: 4, scanned: 4, exhaustive: true });
    const first = out.results[0];
    for (const k of ["id", "title", "company", "location", "date", "url"]) expect(first).toHaveProperty(k);
    expect(first.id).toBe(DH);
    expect(first.title).toBe("Data Labeler (Spanish Speaker) - (Global Discovery, Consumer)");
    expect(first.company).toBe("Delivery Hero");
    expect(first.location).toBe("Berlin");
    expect(first.url.startsWith("https://www.workingstudentjobs.de/jobs/")).toBe(true);
  });

  test("--query matches title, skills and company client-side, umlaut-insensitive", async () => {
    const run = async (q: string) =>
      JSON.parse((await runWithFakeApi(["search", "-q", q], () => ({ status: 200, body: list }))).stdout);
    expect((await run("power bi")).results.map((r: any) => r.company)).toEqual(["Omterra", "BEW Berliner Energie und Wärme GmbH"]);
    expect((await run("databricks")).results.map((r: any) => r.company)).toEqual(["BEW Berliner Energie und Wärme GmbH"]);
    expect((await run("berliner energie")).results).toHaveLength(1);
    expect((await run("qualitaetsmanagement")).results).toHaveLength(1);
    expect((await run("Qualitätsmanagement")).results).toHaveLength(1);
    expect((await run('"data labeler"')).results).toHaveLength(1);
    expect((await run("labeler data")).results).toHaveLength(0);
    expect((await run("solarize")).results[0].salary).toBe("17-18 EUR/hour");
  });

  test("--jobage becomes the API's since parameter", async () => {
    const res = await runWithFakeApi(["search", "--jobage", "14"], () => ({ status: 200, body: list }));
    const since = new URL("http://x" + res.requests[0]).searchParams.get("since")!;
    const days = (Date.now() - Date.parse(since)) / 86400000;
    expect(days).toBeGreaterThan(13.9);
    expect(days).toBeLessThan(14.1);
  });

  test("follows links.next only to the API host and stops at --scan-pages", async () => {
    const paged = { ...list, links: { self: "x", next: "https://www.workingstudentjobs.de/api/v1/jobs?cursor=abc&ref=ai-job-search" } };
    const res = await runWithFakeApi(["search", "-q", "zzz-no-match", "--scan-pages", "2"], () => ({ status: 200, body: paged }));
    expect(res.exitCode).toBe(0);
    expect(res.requests).toHaveLength(2);
    expect(res.requests[1]).toContain("cursor=abc");
    expect(JSON.parse(res.stdout).meta).toMatchObject({ matched: 0, pagesFetched: 2, exhaustive: false });
  });

  test("refuses a links.next on a foreign host", async () => {
    const evil = { ...list, links: { self: "x", next: "https://evil.example/api/v1/jobs" } };
    const res = await runWithFakeApi(["search", "-q", "zzz", "--scan-pages", "3"], () => ({ status: 200, body: evil }));
    expect(res.exitCode).toBe(1);
    expect(JSON.parse(res.stderr).code).toBe("HOST_REFUSED");
    expect(res.requests).toHaveLength(1);
  });

  test("an API 400 surfaces as a JSON error on stderr", async () => {
    const res = await runWithFakeApi(["search"], () => ({
      status: 400,
      body: { error: { code: "invalid_parameter", message: "bad city" } },
    }));
    expect(res.exitCode).toBe(1);
    expect(res.stdout).toBe("");
    expect(JSON.parse(res.stderr)).toEqual({ error: "bad city", code: "API_INVALID_PARAMETER" });
  });

  test("table and plain formats render without control characters", async () => {
    for (const format of ["table", "plain"]) {
      const res = await runWithFakeApi(["search", "--format", format], () => ({ status: 200, body: list }));
      expect(res.exitCode).toBe(0);
      expect(res.stdout).toContain("Delivery Hero");
      expect(res.stdout).not.toMatch(/[\u0000-\u0008\u001b]/);
    }
  });
});

describe("detail against a captured API response", () => {
  test("json returns the structured posting data", async () => {
    const res = await runWithFakeApi(["detail", DH], () => ({ status: 200, body: one }));
    expect(res.exitCode).toBe(0);
    expect(res.requests).toEqual([`/api/v1/jobs/${DH}?ref=ai-job-search`]);
    const job = JSON.parse(res.stdout);
    expect(job.id).toBe(DH);
    expect(job.company).toBe("Delivery Hero");
    expect(job.description).toBeNull();
    expect(job.details.hours_per_week).toEqual({ min: 20, max: 20 });
    expect(job.details.study_levels).toEqual(["bachelor", "master"]);
  });

  test("plain lists requirements and points to the job page", async () => {
    const res = await runWithFakeApi(["detail", DH, "--format", "plain"], () => ({ status: 200, body: one }));
    expect(res.exitCode).toBe(0);
    expect(res.stdout).toContain("hours per week: 20");
    expect(res.stdout).toContain("other languages: Spanish");
    expect(res.stdout).toContain("URL: https://www.workingstudentjobs.de/jobs/");
  });

  test("410 is reported as CLOSED, 404 as NOT_FOUND", async () => {
    const closed = await runWithFakeApi(["detail", DH], () => ({ status: 410 }));
    expect(closed.exitCode).toBe(1);
    expect(JSON.parse(closed.stderr).code).toBe("CLOSED");
    const missing = await runWithFakeApi(["detail", DH], () => ({ status: 404 }));
    expect(JSON.parse(missing.stderr).code).toBe("NOT_FOUND");
  });

  test("a merged job's 301 is followed on the API host only", async () => {
    const other = "11111111-2222-4333-8444-555555555555";
    const res = await runWithFakeApi(["detail", DH], (pq) =>
      pq.startsWith(`/api/v1/jobs/${DH}`)
        ? { status: 301, headers: { Location: `https://www.workingstudentjobs.de/api/v1/jobs/${other}?ref=ai-job-search` } }
        : { status: 200, body: one },
    );
    expect(res.exitCode).toBe(0);
    expect(res.requests).toHaveLength(2);
    expect(res.requests[1]).toContain(other);
  });
});

describe("argument validation (no network)", () => {
  const bad: [string, string[]][] = [
    ["unknown flag", ["search", "--bogus", "x"]],
    ["bad format", ["search", "--format", "xml"]],
    ["bad field", ["search", "--field", "astrology"]],
    ["bad type", ["search", "--type", "fulltime"]],
    ["bad language", ["search", "--language", "fr"]],
    ["bad remote", ["search", "--remote", "moon"]],
    ["limit out of range", ["search", "--limit", "301"]],
    ["jobage not a number", ["search", "--jobage", "two"]],
    ["missing value", ["search", "-q"]],
    ["detail without id", ["detail"]],
    ["detail with a non-uuid", ["detail", "not-a-job"]],
    ["detail with an HTML job URL", ["detail", "https://www.workingstudentjobs.de/jobs/some-slug"]],
    ["unknown command", ["list"]],
  ];
  for (const [name, args] of bad) {
    test(`${name} exits 1 with a JSON error on stderr`, async () => {
      const res = await runCLI(args);
      expect(res.exitCode).toBe(1);
      expect(res.stdout).toBe("");
      const err = JSON.parse(res.stderr);
      expect(typeof err.error).toBe("string");
      expect(typeof err.code).toBe("string");
    });
  }

  test("--help prints usage", async () => {
    const res = await runCLI(["--help"]);
    expect(res.exitCode).toBe(0);
    expect(res.stdout).toContain("USAGE");
  });
});

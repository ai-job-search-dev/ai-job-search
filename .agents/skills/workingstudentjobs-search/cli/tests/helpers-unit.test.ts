import { describe, expect, test } from "bun:test";
import { buildListUrl, citySlug, fold, isApiUrl, nextRedirectUrl, normalizeQuery, stripInvisible } from "../src/helpers";
import { toJobId } from "../src/commands/detail";

describe("host guard", () => {
  test("allows only https API paths on the site's host", () => {
    expect(isApiUrl("https://www.workingstudentjobs.de/api/v1/jobs")).toBe(true);
    expect(isApiUrl("http://www.workingstudentjobs.de/api/v1/jobs")).toBe(false);
    expect(isApiUrl("https://workingstudentjobs.de/api/v1/jobs")).toBe(false);
    expect(isApiUrl("https://www.workingstudentjobs.de/jobs/foo")).toBe(false);
    expect(isApiUrl("https://www.workingstudentjobs.de/apply/123")).toBe(false);
    expect(isApiUrl("https://www.workingstudentjobs.de/go/123")).toBe(false);
    expect(isApiUrl("https://user:pw@www.workingstudentjobs.de/api/v1/jobs")).toBe(false);
    expect(isApiUrl("https://www.workingstudentjobs.de.evil.example/api/v1/jobs")).toBe(false);
  });

  test("redirects are checked before they are followed", () => {
    const cur = "https://www.workingstudentjobs.de/api/v1/jobs/x";
    expect(nextRedirectUrl(cur, "/api/v1/jobs/y")).toBe("https://www.workingstudentjobs.de/api/v1/jobs/y");
    expect(() => nextRedirectUrl(cur, "/apply/y")).toThrow();
    expect(() => nextRedirectUrl(cur, "https://evil.example/")).toThrow();
    expect(() => nextRedirectUrl(cur, null)).toThrow();
  });
});

describe("query handling", () => {
  test("fold makes umlauts and their ae/oe/ue spellings equal", () => {
    expect(fold("Qualitätsmanagement")).toBe("qualitaetsmanagement");
    expect(fold("MÜNCHEN")).toBe("muenchen");
    expect(fold("Straße")).toBe("strasse");
    expect(fold("Café")).toBe("cafe");
  });

  test("one pair of surrounding quotes is dropped", () => {
    expect(normalizeQuery('"data engineer"')).toBe("data engineer");
    expect(normalizeQuery("'data engineer'")).toBe("data engineer");
    expect(normalizeQuery('data "engineer"')).toBe('data "engineer"');
  });

  test("city names become slugs", () => {
    expect(citySlug(" Frankfurt am Main ")).toBe("frankfurt-am-main");
  });

  test("buildListUrl always sends ref and the 300-job page size", () => {
    const u = new URL(buildListUrl({ fields: ["tech", "design"], jobageDays: 7 }, new Date("2026-12-08T00:00:00Z")));
    expect(u.searchParams.get("ref")).toBe("ai-job-search");
    expect(u.searchParams.get("limit")).toBe("300");
    expect(u.searchParams.get("field")).toBe("tech,design");
    expect(u.searchParams.get("since")).toBe("2026-12-01T00:00:00.000Z");
  });
});

describe("output hygiene", () => {
  test("stripInvisible removes zero-width, bidi, tag and control characters recursively", () => {
    const tag = String.fromCodePoint(0xe0041);
    const dirty = { title: "Work\u200Bing\u202E Student" + tag, skills: ["Py\u0007thon", "SQL\uFEFF"], n: 3 };
    expect(stripInvisible(dirty)).toEqual({ title: "Working Student", skills: ["Python", "SQL"], n: 3 });
    expect(stripInvisible("line\nbreak\tkept")).toBe("line\nbreak\tkept");
  });
});

describe("detail id parsing", () => {
  test("accepts a UUID or the API's own job URL only", () => {
    const id = "025cd45b-8f50-4fed-a7d3-a1d455e0f09b";
    expect(toJobId(id)).toBe(id);
    expect(toJobId(id.toUpperCase())).toBe(id);
    expect(toJobId(`https://www.workingstudentjobs.de/api/v1/jobs/${id}`)).toBe(id);
    expect(toJobId(`https://evil.example/api/v1/jobs/${id}`)).toBeNull();
    expect(toJobId("delivery-hero-data-labeler-ce2aee8a")).toBeNull();
  });
});

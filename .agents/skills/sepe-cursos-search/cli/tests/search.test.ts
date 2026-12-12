import { afterEach, describe, expect, test } from "bun:test";
import { collectResults } from "../src/commands/search";
import { extractTitle, findPage, matchedTerms, parseSepePage, PAGES } from "../src/helpers";
import { fixtureFor, iniciativasPage, genericPage } from "./fixtures";

const originalFetch = globalThis.fetch;

afterEach(() => {
  globalThis.fetch = originalFetch;
});

function mockFetch(): void {
  globalThis.fetch = (async (input: string | URL | Request) => {
    const url =
      typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
    return new Response(fixtureFor(url), {
      status: 200,
      headers: { "content-type": "text/html" },
    });
  }) as unknown as typeof fetch;
}

describe("matchedTerms", () => {
  test("is accent-insensitive in both directions", () => {
    expect(matchedTerms("formacion gratuita", "Formación subvencionada y gratuita")).toEqual([
      "formacion",
      "gratuita",
    ]);
    expect(matchedTerms("formación", "Formacion profesional")).toEqual(["formacion"]);
  });

  test("drops one-letter terms", () => {
    expect(matchedTerms("a curso de redes", "curso de redes")).toEqual(["curso", "de", "redes"]);
  });
});

describe("parseSepePage", () => {
  test("builds a course-entry result with null unstated fields", () => {
    const page = PAGES[0];
    const result = parseSepePage(page, iniciativasPage, "oferta formativa");
    expect(result.id).toBe("iniciativas-formacion");
    expect(result.title).toBe("Iniciativas de la formación en el trabajo");
    expect(result.provider).toBe("SEPE");
    expect(result.ccaa).toBe("España (nacional)");
    expect(result.start_date).toBeNull();
    expect(result.cost).toBeNull();
    expect(result.url).toContain("iniciativas-formacion-trabajo.html");
    expect(result.matched_terms).toContain("oferta");
  });

  test("extractTitle strips the SEPE suffix and falls back cleanly", () => {
    expect(extractTitle(genericPage, "x")).toBe("Página genérica");
    expect(extractTitle("<p>sin título</p>", "Fallback")).toBe("Fallback");
  });
});

describe("findPage", () => {
  test("resolves ids and full URLs", () => {
    expect(findPage("catalogo-especialidades")?.id).toBe("catalogo-especialidades");
    expect(findPage("https://www.sepe.es/HomeSepe/formacion-trabajo/fundacion-estatal-formacion-empleo.html")?.id).toBe("fundae");
    expect(findPage("no-existe")).toBeNull();
  });
});

describe("collectResults", () => {
  test("matches pages by query terms and always includes the catalogue", async () => {
    mockFetch();
    const results = await collectResults("oferta formativa", 5);
    const ids = results.map((r) => r.id);
    expect(ids).toContain("iniciativas-formacion");
    expect(ids).toContain("catalogo-especialidades");
    expect(results[0].provider).toBe("SEPE");
  });

  test("an unrelated query returns just the catalogue entry point", async () => {
    mockFetch();
    const results = await collectResults("xyzsinresultados", 5);
    expect(results.map((r) => r.id)).toEqual(["catalogo-especialidades"]);
  });

  test("respects the limit", async () => {
    mockFetch();
    const results = await collectResults("formacion", 1);
    expect(results.length).toBe(1);
  });
});

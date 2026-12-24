import { describe, test, expect } from "bun:test";
import { parseJobCards, extractDivContent } from "../src/helpers";

// Minimal jobad-wrapper markup: parseJobCards splits on `jobad-wrapper-<id>`
// and reads the title from the <h4><a href>…</a></h4> and the company from the
// jix-toolbar-top__company link. We inject HTML entities to exercise decoding.
function card(id: string, title: string, company = "Acme A/S"): string {
  return `<div id="jobad-wrapper-${id}" class="PaidJob">
    <h4><a href="https://www.jobindex.dk/jobannonce/${id}">${title}</a></h4>
    <div class="jix-toolbar-top__company">
      <a href="https://www.jobindex.dk/virksomhed/acme">${company}</a>
    </div>
  </div>`;
}

describe("decodeHtmlEntities (via parseJobCards)", () => {
  test("decodes each entity once, so escaped entities stay literal", () => {
    const [c] = parseJobCards(card("h0", "&amp;lt;b&amp;gt; &#38;amp; &#x26;nbsp; &constructor;"));
    expect(c.title).toBe("&lt;b&gt; &amp; &nbsp; &constructor;");
  });

  test("decodes the Danish named entities the detail page decodes", () => {
    const html = card("h90", "Sm&aring;land &AElig;bler &oslash;st", "K&Oslash;BENHAVN &Aring;S &aelig;").replace(
      '<div class="jix-toolbar-top__company">',
      '<span class="jix_robotjob--area">&Aring;rhus &Oslash;</span><div class="jix-toolbar-top__company">',
    );
    const [c] = parseJobCards(html);
    expect(c.title).toBe("Småland Æbler øst");
    expect(c.company).toBe("KØBENHAVN ÅS æ");
    expect(c.location).toBe("Århus Ø");
  });

  test("decodes hexadecimal numeric entities (&#xF8; -> ø)", () => {
    const [c] = parseJobCards(card("h1", "Sm&#xF8;rrebro Chef"));
    expect(c.title).toBe("Smørrebro Chef");
  });

  test("decodes uppercase-X hexadecimal entities (&#XE6; -> æ)", () => {
    const [c] = parseJobCards(card("h2", "K&#XE6;re Kollega"));
    expect(c.title).toBe("Kære Kollega");
  });

  test("still decodes decimal numeric entities (&#229; -> å) — regression", () => {
    const [c] = parseJobCards(card("h3", "&#229;rhus Lead"));
    expect(c.title).toBe("århus Lead");
  });

  test("decodes supplementary-plane code points with fromCodePoint (&#128512;)", () => {
    const [c] = parseJobCards(card("h4", "Growth &#128512;"));
    expect(c.title).toBe("Growth 😀");
  });

  test("decodes hex supplementary-plane code points (&#x1F600;)", () => {
    const [c] = parseJobCards(card("h5", "Growth &#x1F600;"));
    expect(c.title).toBe("Growth 😀");
  });

  test("decodes hex entities in the company name too", () => {
    const [c] = parseJobCards(card("h6", "Engineer", "N&#xF8;rrebro ApS"));
    expect(c.company).toBe("Nørrebro ApS");
  });
});

describe("extractDivContent", () => {
  test("extracts content from simple div", () => {
    const html = '<div class="job-text">Simple text</div>';
    expect(extractDivContent(html, "job-text")).toBe("Simple text");
  });

  test("extracts content with nested divs — the regression case", () => {
    const html = `<div class="job-text">
      <div class="highlight">First section</div>
      <div class="details">Second section with important info</div>
    </div>`;
    expect(extractDivContent(html, "job-text")).toBe(
      '\n      <div class="highlight">First section</div>\n      <div class="details">Second section with important info</div>\n    ',
    );
  });

  test("matches tags case-insensitively", () => {
    const html = '<SECTION class="body">Outer <section>inner</section> tail</SECTION>';
    expect(extractDivContent(html, "body", "section")).toBe("Outer <section>inner</section> tail");
  });

  test("returns null when class not found", () => {
    expect(extractDivContent("<div>no class</div>", "nonexistent")).toBeNull();
  });

  test("works with extra attributes on the div", () => {
    const html = '<div id="desc" class="job-text" data-x="1">Content</div>';
    expect(extractDivContent(html, "job-text")).toBe("Content");
  });

  test("handles deeply nested divs (3 levels)", () => {
    const html = `<div class="job-text">
      <div>
        <div>Deep content</div>
      </div>
    </div>`;
    expect(extractDivContent(html, "job-text")).toBe(
      '\n      <div>\n        <div>Deep content</div>\n      </div>\n    ',
    );
  });

  test("handles empty content", () => {
    const html = '<div class="job-text"></div>';
    expect(extractDivContent(html, "job-text")).toBe("");
  });

  test("handles br and other non-div tags", () => {
    const html = '<div class="job-text">Line1<br>Line2<br>Line3</div>';
    expect(extractDivContent(html, "job-text")).toBe("Line1<br>Line2<br>Line3");
  });

  test("escapes special regex characters in class name", () => {
    const html = '<div class="job-text (special)">Content</div>';
    expect(extractDivContent(html, "job-text (special)")).toBe("Content");
  });
});

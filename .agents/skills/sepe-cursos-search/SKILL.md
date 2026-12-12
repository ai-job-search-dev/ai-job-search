---
name: sepe-cursos-search
version: 1.0.0
description: >
  Use this skill to search free/subsidised training (cursos gratuitos,
  formación para el empleo) through the SEPE (Servicio Público de Empleo
  Estatal) national entry points and to look up a specific SEPE training
  page. Invoke for course searches under `/courses` — especially SEPE
  national calls (iniciativas de formación, Catálogo de Especialidades
  Formativas, FUNDAE for employed workers) before delegating to the
  autonomous-community (CCAA) employment services, which manage the
  scheduled course editions for unemployed people. English triggers:
  find a free course in Spain, SEPE courses, subsidised training Spain.
  Spanish triggers (frases en español): cursos gratuitos SEPE, cursos del
  SEPE, formación gratuita, certificados de profesionalidad, cursos
  subvencionados, buscar cursos, oferta formativa.
context: fork
enabled: true
allowed-tools: Bash(bun run .agents/skills/sepe-cursos-search/cli/src/cli.ts *)
Query syntax: one plain term per call, no OR; matching is accent-insensitive substring over the page text, quoted multi-word queries match as a phrase.
---

# SEPE Cursos Search Skill

Search Spain's national (SEPE) training entry points from
**[sepe.es](https://www.sepe.es)** with a zero-dependency Bun CLI.

## What this portal is — and is not

The SEPE does **not** publish one national catalogue of scheduled course
editions with start dates and centres. By law/design:

- The offer for **unemployed** people is managed by each autonomous
  community's public employment service (CCAA) — see `course-queries.md`
  in `.claude/skills/course-scraper/` for the per-CCAA entry points.
- The offer for **employed** workers is managed by **FUNDAE** under SEPE
  calls.
- What the SEPE itself publishes nationally is the framework: the
  *Iniciativas de formación en el trabajo*, the *Catálogo de
  Especialidades Formativas* (searchable on the SEPE e-office), the
  *Registro Estatal de Entidades de Formación* and the FUNDAE link page.

So this CLI returns those official national pages (with the query matched
against their text) as `results` — each result is an entry point the
`/courses` agent then follows to the scheduled editions. Course fields a
national framework page does not state (start date, centre, modality,
hours) are emitted as `null`, never invented. `cost` is `null` here for
the same reason: the framework pages describe publicly funded training
but state no price per edition — the edition listing obtained downstream
is where `free`/`subsidised` is recorded.

## Usage

```bash
# Search the SEPE national training pages (one plain term per call)
bun run .agents/skills/sepe-cursos-search/cli/src/cli.ts search --query "oferta formativa" --limit 5 --format json

# Look up one page by its CLI id or its SEPE URL
bun run .agents/skills/sepe-cursos-search/cli/src/cli.ts detail --id catalogo-especialidades --format json
```

Flags: `--query`/`-q` (required for search), `--limit`/`-n` (default 5),
`--format json|table|plain` (default json). `detail` takes `--id <slug-or-url>`.

Base URL: https://www.sepe.es/HomeSepe/formacion-trabajo.html
Personal use only; the CLI sends an honest identifying UA and keeps
volume low (one fetch per framework page per search).

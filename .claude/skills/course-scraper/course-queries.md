# Course Search Queries for the Course Scraper

<!-- SETUP: /setup --section search fills the topics/modality/scope from your
     answers to the free-courses question. The SEPE/CCAA entry points below
     are framework data, not personal data, and ship ready to use. -->

## How the sources fit together

- **SEPE (nacional)** publishes the framework, not scheduled editions:
  *Iniciativas de formación en el trabajo*, the searchable *Catálogo de
  Especialidades Formativas* (SEPE e-office), and the FUNDAE link for
  employed workers. The shipped `sepe-cursos-search` CLI covers these.
- **For unemployed people**, each autonomous community's public employment
  service (*servicio público de empleo autonómico*) publishes the scheduled,
  publicly funded editions (*oferta formativa para desempleados*).
- **For employed workers**, SEPE calls are managed by **FUNDAE**.

`/courses` therefore always starts at the SEPE, then sweeps the CCAA in
scope. Where a CCAA has no installed CLI, the `site:` queries below are the
WebSearch path (Step 1c of the skill).

## Entry points by territory

Verify the live URL at fetch time (portals reorganise often); the domain is
the stable part used for `site:` queries.

| Territory | Service | Search domain hints (`site:`) |
|---|---|---|
| España (nacional) | SEPE — Formación en el trabajo | `site:sepe.es formacion-trabajo curso` |
| España (ocupados) | FUNDAE | `site:fundae.es cursos` |
| Andalucía | SAE — Servicio Andaluz de Empleo | `site:juntadeandalucia.es SAE cursos formacion desempleados` |
| Aragón | INAEM | `site:inaem.aragon.es cursos formacion` |
| Asturias | SEPEPA | `site:sepepa.es cursos formacion` |
| Canarias | SCE — Servicio Canario de Empleo | `site:gobiernodecanarias.org SCE cursos teleformacion` |
| Cantabria | EMCAN — Servicio Cántabro de Empleo | `site:cantabria.es EMCAN cursos formacion` *(dominio exacto a verificar en el Paso 2)* |
| Castilla-La Mancha | Empleo CLM | `site:empleo.castillalamancha.es cursos especialidades` |
| Castilla y León | ECYL | `site:empleo.jcyl.es cursos formacion` |
| Cataluña | SOC — Servei d'Ocupació de Catalunya | `site:serveiocupacio.gencat.cat cursos formacio` |
| Comunitat Valenciana | LABORA | `site:labora.gva.es cursos formacion` |
| Extremadura | SEXPE | `site:sexpe.es cursos formacion` |
| Galicia | Emprego Galicia | `site:emprego.gal cursos formacion` |
| Illes Balears | SOIB | `site:soib.caib.es cursos formacio` |
| La Rioja | Servicio Riojano de Empleo / ADER | `site:larioja.org empleo cursos formacion` |
| Madrid | Comunidad de Madrid — Oficina Virtual de Empleo / formación | `site:comunidad.madrid cursos formacion gratuitos` |
| Región de Murcia | SEF — Servicio Regional de Empleo y Formación | `site:sefmurcia.es cursos formacion` |
| Navarra | Servicio Navarro de Empleo – Nafar Lansare | `site:navarra.es empleo cursos formacion` |
| País Vasco | Lanbide | `site:lanbide.euskadi.eus cursos formacion` |
| Ceuta y Melilla | Sin servicio autonómico propio: delegaciones del SEPE | `site:sepe.es Ceuta curso` / `site:sepe.es Melilla curso` |

## Plain terms per topic (portal CLIs and `site:` queries)

One term per CLI call. Replace the placeholders with the user's topics from
`/setup` (their declared skills and `/upskill` gaps), e.g. for an SMR/IT
profile: `sistemas microinformáticos`, `redes`, `ciberseguridad`,
`operación de sistemas`, `certificado de profesionalidad informática`.

```
[YOUR_COURSE_TOPIC_1]
[YOUR_COURSE_TOPIC_2]
certificado de profesionalidad [YOUR_DOMAIN]
```

WebSearch forms (combine the topic with the territory line above):

```
site:sepe.es "[YOUR_COURSE_TOPIC_1]" cursos
site:<CCAA domain> "[YOUR_COURSE_TOPIC_1]" gratuito OR subvencionado
site:<CCAA domain> "certificado de profesionalidad" "[YOUR_DOMAIN_KEYWORD]"
```

## Filters

- **Cost:** only listings stating *gratuito/gratuita/subvencionado* (or
  unknown, flagged). Skip priced listings unless `--paid-ok`.
- **Modality:** from the profile/`$ARGUMENTS` — `online`/`teleformacion`,
  `presencial` (with province), or any. A listing that states no modality
  is `null`, never assumed online.
- **Dates:** a course whose *inscription deadline* has passed is expired —
  record `status: expired`, do not present it. A missing start date is
  `null` ("date unknown"), never invented.
- **Territory scope:** SEPE national always; CCAA limited to the profile
  scope (`--ccaa todas` = every row above).

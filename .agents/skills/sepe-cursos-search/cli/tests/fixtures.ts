/** Minimal SEPE-like framework pages: enough markup for the parsers. */
export const iniciativasPage = `<!doctype html>
<html><head><title>Iniciativas de la formación en el trabajo | Servicio Público de Empleo Estatal</title></head>
<body><h1>Iniciativas de la formación en el trabajo</h1>
<p>Oferta formativa para personas trabajadoras ocupadas y desempleadas,
certificados de profesionalidad y formación subvencionada.</p></body></html>`

export const catalogoPage = `<!doctype html>
<html><head><title>Catálogo de Especialidades Formativas | Servicio Público de Empleo Estatal</title></head>
<body><h1>Catálogo de Especialidades Formativas</h1>
<p>Buscador de especialidades formativas del Sistema Nacional de Empleo.</p></body></html>`

export const sistemaPage = `<!doctype html>
<html><head><title>¿Qué es el Sistema de Formación en el trabajo? | Servicio Público de Empleo Estatal</title></head>
<body><p>Marco general de la formación profesional para el empleo.</p></body></html>`

export const genericPage = `<!doctype html>
<html><head><title>Página genérica | Servicio Público de Empleo Estatal</title></head>
<body><p>Información institucional sin relación con cursos.</p></body></html>`

/** Page router for the mocked fetch: framework page per URL fragment. */
export function fixtureFor(url: string): string {
  if (url.includes("iniciativas-formacion-trabajo")) return iniciativasPage
  if (url.includes("catalogo-especialidades-formativas")) return catalogoPage
  if (url.includes("sistema-formacion-trabajo")) return sistemaPage
  return genericPage
}

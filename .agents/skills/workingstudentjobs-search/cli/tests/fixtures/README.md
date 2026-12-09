# Fixtures

Verbatim workingstudentjobs.de Jobs API responses, captured on 2026-12-08 while this portal
was built with `/add-portal`. They are public job data from the site's free API.

- `search-tech-berlin.json` - the first 4 jobs of
  `GET /api/v1/jobs?field=tech&city=berlin&since=2026-11-24&limit=300&ref=ai-job-search`.
  Only `data` was trimmed to 4 entries; `links.next` was dropped (the original had none) and
  `meta.count` set to 4. Job objects are unmodified.
- `detail-delivery-hero.json` - the full response of
  `GET /api/v1/jobs/025cd45b-8f50-4fed-a7d3-a1d455e0f09b?ref=ai-job-search`, unmodified.

The CLI tests serve these over loopback and reroute only `https://www.workingstudentjobs.de/api/v1/`
requests to that server in a child process; any other request fails. Tests never contact the
live site.

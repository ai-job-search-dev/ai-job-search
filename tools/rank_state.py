#!/usr/bin/env python3
"""State helper for /rank: select candidates and write results back.

/rank reads the whole of seen_jobs.json into the model's context to filter it
by eye (Step 1), then re-emits the whole file to record scores (Step 4). That
cost is paid on every run regardless of how many jobs are actually scored, and
it grows for the life of the workspace, since seen_jobs.json is append-only by
design and most stored entries are `skipped`.

This moves the state-file traffic into code. Three subcommands:

  candidates   select the eligible entries for this run and project only the
               fields a scoring agent needs
  sweep        rule 6's expiry pass over entries this run did not re-score -
               a stored-date comparison, no fetch, no agent
  apply        write scoring results back to seen_jobs.json and print the
               ranked/vetoed/expired/unreachable/gave_up rows Step 5's
               report is built from

Selection and projection follow Step 1's rules (status filter, tracker
exclusion, focus filter, saved fit order, `--limit`/`--all`); the write-back
follows Step 4's existing rules exactly (the `location` -> `location_verdict`
legacy migration, the deadline null-is-not-a-correction rule, verbatim
strengths/gaps persistence, idempotent skip of already-ranked entries); the
sweep follows rule 6 exactly (defensive date parsing, an absent deadline left
alone, `--all` making a retired entry revivable).

Nothing here fetches a posting or judges a fit. Scoring stays with the model;
this only removes the state file from the conversation.

Usage:
  python3 tools/rank_state.py candidates [--all] [--focus TEXT] [--limit N]
  python3 tools/rank_state.py sweep [--write] [--exclude KEY,KEY]
  python3 tools/rank_state.py apply --results results.json [--dry-run] [--now ISO-DATETIME]

Both subcommands print JSON on stdout. Exit 0 on success, 1 when a file
it needs cannot be used, or on `apply` when any result could not be written, 2
on a usage error or a --state path that may not be written (see
check_state_target).
"""

import argparse
import json
import os
import re
import sys
import tempfile
import unicodedata
from datetime import date, datetime, timedelta, timezone
from fractions import Fraction
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATE = ROOT / "job_scraper" / "seen_jobs.json"
TRACKER = ROOT / "job_search_tracker.csv"

# 04-job-evaluation.md
WEIGHTS = {"technical": 0.30, "experience": 0.25, "behavioral": 0.15, "career": 0.30}
BANDS = ((75, "Strong Fit"), (60, "Good Fit"), (45, "Moderate Fit"), (30, "Weak Fit"), (0, "Poor Fit"))

DEFAULT_LIMIT = 10
URGENT_DAYS = 7
ISO = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# The statuses a /rank scoring agent may return (rank.md Step 2). This module
# owns the set; tests/test_rank_command.py asserts rank.md's JSON contract
# names exactly these, so the spec and the tool cannot drift apart.
AGENT_STATUSES = ("scored", "expired", "unreachable")

# The values the two veto gates may take (rank.md Step 2). Step 5's veto is an
# exact match on "FAIL", so any other spelling would shortlist a deal-breaker.
GATE_VERDICTS = ("PASS", "FAIL", "FLAG")

# A posting that could not be fetched is `unreachable`, not `expired`, and is
# retried on later runs (#534). It gives up to `expired` only after this many
# failed attempts with at least this long between the first and the last, so a
# scheduled run plus a manual one on the same day cannot burn every attempt on
# one outage.
UNREACHABLE_MAX_ATTEMPTS = 3
UNREACHABLE_MIN_SPAN = timedelta(hours=48)
FETCH_ERROR_MAX = 200
RETRY_FIELDS = ("fetch_attempts", "first_unreachable", "last_fetch_error")
TIMESTAMP = "%Y-%m-%dT%H:%M:%SZ"


def load_state(path: Path) -> tuple[dict, dict]:
    """Return (document, seen-map). The map is mutated in place by callers."""
    if not path.is_file():
        sys.exit(f"{path} not found - run /scrape first")
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        sys.exit(f"{path} is not valid JSON: {exc}")
    seen = doc.get("seen") if isinstance(doc, dict) and "seen" in doc else doc
    if not isinstance(seen, dict):
        sys.exit(f"{path}: expected an object of job entries")
    for key, value in seen.items():
        if not isinstance(value, dict):
            sys.exit(f"{path}: entry is not an object: {key}")
    return doc, seen


def check_state_target(path: Path) -> str | None:
    """Return why a state file may not be written at `path`, or None if it may.

    `.claude/settings.json` pre-approves this tool and job_key.py with any
    arguments, so where they may write is part of that permission: a .json file
    inside the repo's job_scraper/, the folder the history lives in. Reading is
    not limited.
    """
    if path.suffix != ".json":
        return "must name a .json file"
    if path.is_symlink():
        return "must not be a symlink"
    try:
        inside = path.resolve().parent.is_relative_to(STATE.parent.resolve())
    except (OSError, RuntimeError):
        inside = False
    return None if inside else "must be inside this repo's job_scraper/"


def save_state(path: Path, doc: dict) -> None:
    """Atomic replace: a half-written seen_jobs.json loses the scrape history."""
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".seen_jobs.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def parse_timestamp(value) -> datetime | None:
    """A stored UTC timestamp, or None for anything else (absent, malformed, a
    bare date) - the defensive-parse rule again: never compared, never guessed."""
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.strptime(value.strip(), TIMESTAMP)
    except ValueError:
        return None
    return parsed.replace(tzinfo=timezone.utc)


def parse_now(value: str) -> datetime:
    """--now: an ISO 8601 date-time; a naive value is taken as UTC."""
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed.astimezone(timezone.utc) if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def parse_iso(value) -> date | None:
    """Rule 6's defensive-parse rule: anything that is not YYYY-MM-DD is treated
    exactly like an absent value - never compared, never guessed at."""
    if not isinstance(value, str) or not ISO.match(value.strip()):
        return None
    try:
        return date.fromisoformat(value.strip())
    except ValueError:
        return None


def norm(text) -> str:
    """Ignore case and separators without discarding non-Latin identity."""
    text = unicodedata.normalize("NFC", str(text or "").casefold())
    # Combining marks can distinguish names even after NFC (e.g. Indic vowels).
    return "".join(
        char for char in text
        # "+" and "#" carry identity: "C++", "C#" and "C" are different jobs.
        if char.isalnum() or char in "+#" or unicodedata.category(char).startswith("M")
    )


def read_tracker_rows(path: Path) -> list[dict]:
    """Every tracker row, or none when there is no tracker yet.

    Raises UnicodeDecodeError on a tracker that is not UTF-8, so each caller
    decides whether that stops it (tracker_rows) or only costs a marker (apply).
    """
    if not path.is_file():
        return []
    import csv

    with path.open(encoding="utf-8-sig", newline="") as fh:
        return list(csv.DictReader(fh))


def tracker_rows(path: Path) -> list[dict]:
    """Every tracker row, or none when there is no tracker yet."""
    try:
        return read_tracker_rows(path)
    except UnicodeDecodeError:
        # A spreadsheet's plain "CSV" save writes the ANSI code page (cp1252 on
        # most Western installs), so any accented company name stops decoding.
        sys.exit(f"{path} is not UTF-8 text - re-save it as CSV UTF-8")


def pairs_from_rows(rows: list[dict]) -> set[tuple[str, str]]:
    """company+role pairs already in the tracker - out of scope for ranking."""
    pairs = set()
    for row in rows:
        company, role = norm(row.get("company")), norm(row.get("role"))
        if company:
            pairs.add((company, role))
    return pairs


def tracker_pairs(path: Path) -> set[tuple[str, str]]:
    """company+role pairs already in the tracker (also used by scrape_state)."""
    return pairs_from_rows(tracker_rows(path))


# Legal-form words, compared after norm(): "A/S" is "as", "S.p.A." is "spa".
LEGAL_FORMS = frozenset(
    "ab ag aps as asa bv co corp corporation gmbh group holding holdings inc incorporated "
    "kg limited llc llp ltd nv oy oyj plc pte pty pvt sa sarl sas se spa srl".split()
)

# A trailing country name, as a portal or tracker writes it: "Acme Denmark".
# English names, then common local and short forms. Longest first, so "South
# Korea" is stripped whole rather than as "Korea" with "South" left behind.
COUNTRIES = sorted(
    (
        tuple(norm(word) for word in name.split())
        for name in (
            "Afghanistan, Albania, Algeria, Andorra, Angola, Antigua and Barbuda, Argentina, "
            "Armenia, Australia, Austria, Azerbaijan, Bahamas, Bahrain, Bangladesh, Barbados, "
            "Belarus, Belgium, Belize, Benin, Bhutan, Bolivia, Bosnia and Herzegovina, Botswana, "
            "Brazil, Brunei, Bulgaria, Burkina Faso, Burundi, Cambodia, Cameroon, Canada, "
            "Cape Verde, Central African Republic, Chad, Chile, China, Colombia, Comoros, Congo, "
            "Costa Rica, Croatia, Cuba, Cyprus, Czech Republic, Czechia, Denmark, Djibouti, "
            "Dominica, Dominican Republic, Ecuador, Egypt, El Salvador, Equatorial Guinea, "
            "Eritrea, Estonia, Eswatini, Ethiopia, Fiji, Finland, France, Gabon, Gambia, Georgia, "
            "Germany, Ghana, Greece, Grenada, Guatemala, Guinea, Guinea-Bissau, Guyana, Haiti, "
            "Honduras, Hong Kong, Hungary, Iceland, India, Indonesia, Iran, Iraq, Ireland, Israel, "
            "Italy, Ivory Coast, Jamaica, Japan, Jordan, Kazakhstan, Kenya, Kiribati, Korea, "
            "Kosovo, Kuwait, Kyrgyzstan, Laos, Latvia, Lebanon, Lesotho, Liberia, Libya, "
            "Liechtenstein, Lithuania, Luxembourg, Madagascar, Malawi, Malaysia, Maldives, Mali, "
            "Malta, Marshall Islands, Mauritania, Mauritius, Mexico, Micronesia, Moldova, Monaco, "
            "Mongolia, Montenegro, Morocco, Mozambique, Myanmar, Namibia, Nauru, Nepal, "
            "Netherlands, New Zealand, Nicaragua, Niger, Nigeria, North Macedonia, Norway, Oman, "
            "Pakistan, Palau, Palestine, Panama, Papua New Guinea, Paraguay, Peru, Philippines, "
            "Poland, Portugal, Qatar, Romania, Russia, Rwanda, Saint Kitts and Nevis, "
            "Saint Lucia, Saint Vincent and the Grenadines, Samoa, San Marino, "
            "Sao Tome and Principe, Saudi Arabia, Senegal, Serbia, Seychelles, Sierra Leone, "
            "Singapore, Slovakia, Slovenia, Solomon Islands, Somalia, South Africa, South Korea, "
            "South Sudan, Spain, Sri Lanka, Sudan, Suriname, Sweden, Switzerland, Syria, Taiwan, "
            "Tajikistan, Tanzania, Thailand, Timor-Leste, Togo, Tonga, Trinidad and Tobago, "
            "Tunisia, Turkey, Turkiye, Turkmenistan, Tuvalu, Uganda, Ukraine, "
            "United Arab Emirates, United Kingdom, United States, Uruguay, Uzbekistan, Vanuatu, "
            "Vatican City, Venezuela, Vietnam, Yemen, Zambia, Zimbabwe, "
            "Belgique, België, Danmark, Deutschland, Eesti, España, Italia, Magyarország, "
            "Nederland, Norge, Österreich, Polska, Schweiz, Suisse, Suomi, Sverige, "
            "KSA, UAE, UK, US, USA"
        ).split(", ")
    ),
    key=len,
    reverse=True,
)


def company_key(name) -> str:
    """norm() of a company name without its trailing legal forms or country.

    A portal writes "Acme" where the tracker holds "Acme A/S" or "Acme Denmark
    GmbH". Only rank.md rule 8's marker matches on this: a false match adds a
    marker, while the company+role exclusion hides jobs, so that keeps norm().
    A name is never stripped to nothing ("Group" stays "group").
    """
    words = [word for word in map(norm, str(name or "").split()) if word]
    while len(words) > 1:
        if words[-1] in LEGAL_FORMS:
            words.pop()
            continue
        country = next(
            (c for c in COUNTRIES if len(words) > len(c) and tuple(words[-len(c):]) == c), None
        )
        if not country:
            break
        del words[-len(country):]
    return "".join(words)


def latest_by_company(rows: list[dict]) -> dict[str, dict]:
    """The most recent tracker row per company_key, whatever its status.

    The exclusion above only matches the exact role, so the same company's
    next posting used to rank with no trace of an earlier application - a
    rejection that may carry a re-application cool-down, or one still open.
    This is a signal for rank.md rule 8, never a veto. `company` is the
    tracker's own spelling, so a loose match can be judged by eye. Status
    spaces become underscores, folding the legacy `no response` and `offer
    declined` spellings into the canonical ones. An unparseable date is kept
    as null, never guessed (rule 6's defensive-parse rule), and sorts behind
    any real date; on a tie the later tracker row wins.
    """
    latest: dict[str, tuple[date, dict]] = {}
    for row in rows:
        key = company_key(row.get("company"))
        if not key:
            continue
        when = parse_iso(row.get("date"))
        sort_key = when or date.min
        if key in latest and sort_key < latest[key][0]:
            continue
        latest[key] = (
            sort_key,
            {
                "company": str(row.get("company")).strip(),
                "status": "_".join(str(row.get("status") or "").casefold().split()) or None,
                "role": str(row.get("role") or "").strip() or None,
                "date": when.isoformat() if when else None,
            },
        )
    return {key: outcome for key, (_, outcome) in latest.items()}


def entry_location_verdict(entry: dict) -> str | None:
    """location_verdict, falling back to a legacy verdict stored under `location`
    (Step 4: "an entry ranked before this rename may carry a legacy PASS/FAIL/
    FLAG string in `location`")."""
    verdict = entry.get("location_verdict")
    if verdict:
        return verdict
    legacy = entry.get("location")
    return legacy if legacy in ("PASS", "FAIL", "FLAG") else None


def cmd_candidates(args) -> int:
    _, seen = load_state(args.state)
    rows = tracker_rows(args.tracker)
    excluded = pairs_from_rows(rows)
    prior_by_company = latest_by_company(rows)
    today = args.today

    selected, past_deadline, skipped_tracker = [], [], 0
    for key, entry in seen.items():
        status = entry.get("status")
        if args.all:
            if status == "skipped":
                continue
        elif status not in ("new", "unreachable"):
            continue
        if (norm(entry.get("company")), norm(entry.get("title"))) in excluded:
            skipped_tracker += 1
            continue
        # Without --all, leave out new/unreachable entries whose stored ISO
        # deadline has already passed so they do not consume --limit slots or
        # fetches; missing or unparseable deadlines stay eligible, and --all
        # keeps them so extended deadlines can still be re-checked.
        if not args.all:
            parsed = parse_iso(entry.get("deadline"))
            if parsed is not None and parsed < today:
                past_deadline.append(key)
                continue
        if args.focus:
            haystack = " ".join(
                [str(entry.get("title") or ""), str(entry.get("company") or "")]
                + [str(b) for b in entry.get("strengths") or []]
                + [str(b) for b in entry.get("gaps") or []]
            ).lower()
            if args.focus.lower() not in haystack:
                continue
        row = {
            "key": key,
            "title": entry.get("title"),
            "company": entry.get("company"),
            "url": entry.get("url"),
            "portal": entry.get("portal"),
            "deadline": entry.get("deadline"),
            "posted_date": entry.get("posted_date"),
            "employment_type": entry.get("employment_type"),
        }
        # Only on a match, so the projection stays compact for everyone else.
        prior = prior_by_company.get(company_key(entry.get("company")))
        if prior:
            row["prior_outcome"] = prior
        selected.append(row)

    # Python's stable sort preserves saved order within each fit level.
    fit_order = {"high": 0, "medium": 1, "low": 2}
    selected.sort(key=lambda row: fit_order.get(str(seen[row["key"]].get("fit")), len(fit_order)))
    eligible = len(selected)
    if args.limit > 0:
        selected = selected[: args.limit]
    print(
        json.dumps(
            {
                "eligible": eligible,
                "selected": selected,
                "deferred": max(0, eligible - len(selected)),
                "excluded_by_tracker": skipped_tracker,
                "past_deadline": past_deadline,
                "total_entries": len(seen),
            },
            indent=2,
            ensure_ascii=False,
        )
    )
    return 0


def cmd_sweep(args) -> int:
    doc, seen = load_state(args.state)
    today = args.today
    # "a_b, c_d" is as natural a comma-separated list as "a_b,c_d"; keys never
    # carry surrounding whitespace, so a space must not un-exclude a key.
    exclude = {k.strip() for k in (args.exclude or "").split(",") if k.strip()}

    expired, closing, unparseable, checked = [], [], [], 0
    for key, entry in seen.items():
        status = entry.get("status")
        if status not in ("ranked", "new", "unreachable") or key in exclude:
            continue
        is_ranked = status == "ranked"
        if is_ranked:
            checked += 1
        raw = entry.get("deadline")
        if raw in (None, ""):
            continue
        parsed = parse_iso(raw)
        if parsed is None:
            if is_ranked:
                unparseable.append({"key": key, "portal": entry.get("portal"), "deadline": raw})
            continue
        row = {
            "key": key,
            "title": entry.get("title"),
            "company": entry.get("company"),
            "url": entry.get("url"),
            "deadline": raw,
        }
        if parsed < today:
            expired.append({**row, "previous_status": status})
        elif is_ranked and (parsed - today).days <= URGENT_DAYS:
            closing.append(row)

    if args.write and expired:
        for row in expired:
            entry = seen[row["key"]]
            entry["status"] = "expired"
            for field in (*RETRY_FIELDS, "expired_reason"):
                entry.pop(field, None)
        save_state(args.state, doc)

    print(
        json.dumps(
            {
                "swept": checked,
                "closing_soon": sorted(closing, key=lambda r: r["deadline"]),
                "unparseable_deadlines": unparseable,
                "written": bool(args.write and expired),
                "newly_expired": expired,
            },
            indent=2,
            ensure_ascii=False,
        )
    )
    return 0


def overall_score(scores: dict) -> int:
    if not isinstance(scores, dict):
        raise ValueError("scores must be an object")
    total = Fraction(0)
    for dim, weight in WEIGHTS.items():
        value = scores.get(dim)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"missing or non-numeric score '{dim}'")
        if not 0 <= value <= 100:
            raise ValueError(f"score '{dim}' must be finite and between 0 and 100")
        # Scores and documented percentage weights are decimal quantities.
        # Binary float summation can turn 59.5 into 59.49999999999999 and drop
        # an otherwise valid result into the lower verdict band.
        total += Fraction(str(value)) * Fraction(str(weight))
    return int(total + Fraction(1, 2))


def band(score: int) -> str:
    for floor, name in BANDS:
        if score >= floor:
            return name
    return "Poor Fit"


def cmd_apply(args) -> int:
    doc, seen = load_state(args.state)
    today = args.today
    now = args.now
    try:
        results = json.loads(Path(args.results).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        sys.exit(f"cannot read results file {args.results}: {exc}")
    if isinstance(results, dict):
        results = results.get("results", [])
    if not isinstance(results, list):
        sys.exit("results file must be a JSON array of scoring objects")

    # Step 5 builds the report from this output alone, so rule 8's marker has to
    # arrive here too: the same lookup candidates ran in Step 1, read again
    # rather than carried across the scoring phase in the model's context.
    # The marker is report-only, so an unreadable tracker costs the markers,
    # never the write-back of the scored batch. The read stays before the save:
    # exiting after it would make a re-run count unreachable attempts twice.
    try:
        prior_by_company = latest_by_company(read_tracker_rows(args.tracker))
    except UnicodeDecodeError:
        prior_by_company = {}
        print(
            f"warning: {args.tracker} is not UTF-8 text - prior_outcome markers skipped;"
            " re-save it as CSV UTF-8",
            file=sys.stderr,
        )

    def with_prior(row: dict, entry: dict) -> dict:
        """Attach rule 8's marker on a match only, as candidates does."""
        prior = prior_by_company.get(company_key(entry.get("company")))
        if prior:
            row["prior_outcome"] = prior
        return row

    rows, expired, unreachable, gave_up, errors = [], [], [], [], []
    for result in results:
        if not isinstance(result, dict):
            errors.append({"key": None, "error": "result is not an object"})
            continue
        key = result.get("key")
        entry = seen.get(key) if isinstance(key, str) else None
        if entry is None:
            errors.append({"key": key, "error": "no such key in seen_jobs.json"})
            continue

        # A missing status is a score, as it always was; a misspelt one is an
        # error rather than a fall-through that reports a "missing score".
        status = result.get("status", "scored")
        if status not in AGENT_STATUSES:
            errors.append(
                {"key": key, "error": f"unknown status {status!r}; expected one of {', '.join(AGENT_STATUSES)}"}
            )
            continue

        if status == "unreachable":
            # A stored deadline that has already passed is positive evidence the
            # posting is closed, whatever the fetch did: expire it, as the scored
            # path and rule 6 would, instead of retrying it and later listing it
            # as possibly live.
            deadline = parse_iso(entry.get("deadline"))
            if deadline is not None and deadline < today:
                entry["status"] = "expired"
                for field in (*RETRY_FIELDS, "expired_reason"):
                    entry.pop(field, None)
                expired.append(
                    {"key": key, "title": entry.get("title"), "company": entry.get("company"), "url": entry.get("url")}
                )
                continue

            previous = entry.get("fetch_attempts")
            valid = isinstance(previous, int) and not isinstance(previous, bool)
            attempts = (previous if valid else 0) + 1
            first = parse_timestamp(entry.get("first_unreachable")) or now
            # Plain, bounded text: it is shown in the report, never acted on.
            error = " ".join(str(result.get("fetch_error") or "").split())[:FETCH_ERROR_MAX]
            entry["fetch_attempts"] = attempts
            entry["first_unreachable"] = first.strftime(TIMESTAMP)
            if error:
                entry["last_fetch_error"] = error
            row = {
                "key": key,
                "title": entry.get("title"),
                "company": entry.get("company"),
                "url": entry.get("url"),
                "fetch_attempts": attempts,
                "last_fetch_error": entry.get("last_fetch_error"),
            }
            # "Gave up, check manually" is where the user applies by hand, so the
            # marker travels with these rows too.
            with_prior(row, entry)
            if attempts >= UNREACHABLE_MAX_ATTEMPTS and now - first >= UNREACHABLE_MIN_SPAN:
                # The retry fields stay on the entry as its history; `--all`
                # can still revive it, like any other expired entry.
                entry["status"] = "expired"
                entry["expired_reason"] = "unreachable"
                gave_up.append(row)
            else:
                entry["status"] = "unreachable"
                unreachable.append(row)
            continue

        if status == "expired":
            entry["status"] = "expired"
            for field in (*RETRY_FIELDS, "expired_reason"):
                entry.pop(field, None)
            expired.append(
                {"key": key, "title": entry.get("title"), "company": entry.get("company"), "url": entry.get("url")}
            )
            continue

        try:
            score = overall_score(result.get("scores") or {})
        except ValueError as exc:
            errors.append({"key": key, "error": str(exc)})
            continue
        bad_gate = next(
            (f for f in ("location_verdict", "language_gate") if result.get(f) and result[f] not in GATE_VERDICTS),
            None,
        )
        if bad_gate:
            errors.append(
                {"key": key, "error": f"unknown {bad_gate} {result[bad_gate]!r}; expected one of {', '.join(GATE_VERDICTS)}"}
            )
            continue

        # A missing deadline from the fresh fetch is not a correction to the
        # stored date. Scored keys are excluded from the later sweep, so apply
        # must retire a passed deadline before updating any ranking metadata.
        parsed = parse_iso(result.get("deadline") or entry.get("deadline"))
        if parsed is not None and parsed < today:
            entry["status"] = "expired"
            for field in (*RETRY_FIELDS, "expired_reason"):
                entry.pop(field, None)  # fetched after all: closed on its deadline
            if result.get("deadline"):
                entry["deadline"] = result["deadline"]
            expired.append(
                {"key": key, "title": entry.get("title"), "company": entry.get("company"), "url": entry.get("url")}
            )
            continue

        legacy = entry_location_verdict(entry)
        if entry.get("location") in ("PASS", "FAIL", "FLAG"):
            entry.pop("location", None)  # legacy verdict, never a place
        for field in (*RETRY_FIELDS, "expired_reason"):
            entry.pop(field, None)  # fetched after all: the retry history is moot
        entry["status"] = "ranked"
        entry["rank_score"] = score
        entry["rank_verdict"] = band(score)
        entry["rank_date"] = today.isoformat()
        entry["location_verdict"] = result.get("location_verdict") or legacy or "PASS"
        entry["language_gate"] = result.get("language_gate") or "PASS"
        if entry["language_gate"] == "PASS":
            entry.pop("language_note", None)
        else:
            entry["language_note"] = result.get("language_note")
        # Absence is not a correction: a fetch that degraded to a listing page
        # returns no deadline, and blanking a stored one would erase a real
        # date and make the entry immortal to rule 6's sweep.
        if result.get("deadline"):
            entry["deadline"] = result["deadline"]
        for field in ("strengths", "gaps"):
            value = result.get(field)
            if isinstance(value, list):
                entry[field] = [str(b) for b in value][:3]
        # The scoring agent's posting_guard verdict line ("clean" or the ⚠ line).
        # Additive and optional: an agent on an older prompt returns none, and
        # nothing is written. Stored so a later reader can see why a row carried
        # a marker without re-fetching the posting.
        # Normalised so Step 5's "anything other than clean" rule holds whether
        # the agent returned "clean" or the gate's first line verbatim: any clean
        # verdict (with or without its context parenthetical) stores as "clean";
        # a ⚠ verdict stores without the "posting_guard:" prefix. A rescoring
        # result without a guard drops a stale one - absence means "not run",
        # and last run's verdict would mislabel this run's fetch.
        guard = result.get("guard")
        if isinstance(guard, str) and guard.strip():
            text = guard.strip()
            if text.lower().startswith("posting_guard:"):
                text = text[len("posting_guard:"):].strip()
            entry["guard"] = "clean" if text.lower().startswith("clean") else text[:200]
        else:
            entry.pop("guard", None)

        row = {
            "key": key,
            "title": entry.get("title"),
            "company": entry.get("company"),
            "location": entry.get("location"),
            "url": entry.get("url"),
            "score": score,
            "verdict": entry["rank_verdict"],
            "location_verdict": entry["location_verdict"],
            "language_gate": entry["language_gate"],
            "language_note": entry.get("language_note"),
            "deadline": entry.get("deadline"),
            "posted_date": entry.get("posted_date"),
            "employment_type": entry.get("employment_type"),
            "urgent": bool(parsed and today <= parsed <= today + timedelta(days=URGENT_DAYS)),
            "strengths": entry.get("strengths", []),
            "gaps": entry.get("gaps", []),
            "guard": entry.get("guard"),
        }
        # Only on a match, as in candidates, so every other row is unchanged.
        rows.append(with_prior(row, entry))

    if not args.dry_run:
        save_state(args.state, doc)

    rows.sort(key=lambda r: (r["score"], r["urgent"]), reverse=True)
    veto = lambda r: r["location_verdict"] == "FAIL" or r["language_gate"] == "FAIL"
    vetoed = [r for r in rows if veto(r)]
    ranked = [r for r in rows if not veto(r)]
    print(
        json.dumps(
            {
                "ranked": ranked,
                "vetoed": vetoed,
                "expired": expired,
                "unreachable": unreachable,
                "gave_up": gave_up,
                "errors": errors,
                "written": not args.dry_run,
            },
            indent=2,
            ensure_ascii=False,
        )
    )
    return 1 if errors else 0


def _force_utf8_output() -> None:
    """Write UTF-8 whatever the host's default encoding is.

    A piped stdout on Windows defaults to the ANSI code page (cp1252 on most
    Western installs), so printing a company, title or file name outside it
    raised UnicodeEncodeError before the workflow saw any output.
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)  # absent on a StringIO under test
        if reconfigure:
            reconfigure(encoding="utf-8")


def main() -> int:
    _force_utf8_output()
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--state", type=Path, default=STATE)
    common.add_argument("--today", type=date.fromisoformat, default=date.today())
    common.add_argument(
        "--now", type=parse_now, default=datetime.now(timezone.utc),
        help="date-time for the unreachable retry floor (default: now, UTC)",
    )

    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="command", required=True)

    cand = sub.add_parser("candidates", parents=[common], help="select the entries to score")
    cand.add_argument("--tracker", type=Path, default=TRACKER)
    cand.add_argument("--all", action="store_true", help="include every non-skipped status")
    cand.add_argument("--focus", help="substring filter over title, company and stored fit notes")
    cand.add_argument("--limit", type=int, default=DEFAULT_LIMIT, help="0 for no cap")
    cand.set_defaults(func=cmd_candidates)

    sweep = sub.add_parser("sweep", parents=[common], help="rule 6's expiry pass, no fetch")
    sweep.add_argument("--write", action="store_true", help="persist the expiries")
    sweep.add_argument("--exclude", help="comma-separated keys re-scored this run")
    sweep.set_defaults(func=cmd_sweep)

    app = sub.add_parser("apply", parents=[common], help="write scoring results back and print the ranking")
    app.add_argument("--results", required=True, help="JSON array from the scoring agents")
    app.add_argument("--tracker", type=Path, default=TRACKER)
    app.add_argument("--dry-run", action="store_true")
    app.set_defaults(func=cmd_apply)

    args = ap.parse_args()
    if (args.command == "apply" and not args.dry_run) or (args.command == "sweep" and args.write):
        reason = check_state_target(args.state)
        if reason:
            ap.error(f"cannot write --state {args.state}: it {reason}")
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())

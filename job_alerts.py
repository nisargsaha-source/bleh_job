"""Check job sites for new junior roles: update the website and
push alerts to your phone (ntfy).

    python job_alerts.py            normal run
    python job_alerts.py --dry-run  print matches; send and save nothing
    python job_alerts.py --test     send one test notification
"""
import argparse
import json
import os
import re
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import requests
import yaml

from companies import posted_date, read_companies

HERE = Path(__file__).resolve().parent
STATE_FILE = HERE / "seen_jobs.json"
PAGE_TEMPLATE = HERE / "page.html"
SITE_FILE = HERE / "site" / "index.html"
FORGET_AFTER_DAYS = 45  # since the job was last seen on a site
COMPANY_FORGET_DAYS = 7  # company sites list every open job, so gone means closed
SENIOR_LEVEL = re.compile(r"\b(?:III|IV|V|(?:\w+er|\w+or|level)\s+[3-9])\b", re.I)


# ---------------------------------------------------------------- filtering
def has_word(text, words):
    return any(
        re.search(rf"(?<!\w){re.escape(w)}(?!\w)", text, re.I) for w in words
    )


def min_years(text):
    """Lowest number of years asked for: '1 to 3 years' -> 1. None if unknown."""
    if not text:
        return None
    if re.search(r"fresh", text, re.I):
        return 0
    numbers = re.findall(r"\d+(?:\.\d+)?", text)
    return float(numbers[0]) if numbers else None


def classify(job, cfg):
    """Return (roles, level) if the job should be alerted, otherwise None."""
    title = re.sub(r"[-_/\u2010-\u2015]", " ", job["title"])
    roles = [n for n, r in cfg["roles"].items() if has_word(title, r["title_words"])]
    # Company sites use broader titles ("SoC Design Engineer", "Engineers").
    extra = cfg.get("company_fields", {}).get(job.get("field"))
    if extra and not roles and has_word(title, extra["title_words"]):
        if not has_word(title, extra["skip_words"]):
            roles = [extra["role"]]
    if not roles or has_word(title, cfg["exclude_words"]) or SENIOR_LEVEL.search(title):
        return None
    years = min_years(job.get("experience"))
    if years is not None and years > cfg["max_years_experience"]:
        return None
    if job.get("junior_source") or has_word(title, cfg["junior_words"]):
        return roles, "junior"
    if years is not None:
        return roles, f"{years:g}+ years" if years else "no experience needed"
    return (roles, "level not stated") if cfg["include_unstated_level"] else None


# ------------------------------------------------------------------ sources
def clean(value):
    """Text from a pandas cell, with missing values as ''."""
    return "" if value is None or value != value else str(value).strip()


def from_job_sites(cfg, errors):
    from jobspy import scrape_jobs

    terms = list(dict.fromkeys(t for r in cfg["roles"].values() for t in r["search_terms"]))
    jobs, succeeded = [], 0
    for search in cfg.get("searches") or []:
        for site in search["sites"]:
            for term in terms:
                args = dict(
                    site_name=site,
                    search_term=term,
                    location=search.get("location"),
                    results_wanted=cfg["results_per_search"],
                    hours_old=cfg["hours_old"],
                    verbose=0,
                )
                if site == "google":  # Google Jobs only reads this field
                    args["google_search_term"] = (
                        f"entry level {term} jobs in {search.get('location')}"
                    )
                if search.get("country_indeed"):
                    args["country_indeed"] = search["country_indeed"]
                try:
                    found = scrape_jobs(**args)
                    error = found.attrs.get("errors", {}).get(site)
                except Exception as exc:  # one broken site must not stop the rest
                    found, error = None, str(exc)
                if error:
                    errors.append(f"{site} / {term}: {error[:200]}")
                else:
                    succeeded += 1
                if found is not None:
                    for row in found.to_dict("records"):
                        jobs.append(
                            dict(
                                title=clean(row.get("title")),
                                company=clean(row.get("company")),
                                location=clean(row.get("location")),
                                url=clean(row.get("job_url")),
                                experience=clean(row.get("experience_range")),
                                posted=posted_date(clean(row.get("date_posted"))),
                                source=site,
                            )
                        )
                time.sleep(2)  # be polite; fewer blocks
    return jobs, succeeded


def from_github_lists(cfg, errors):
    lists = cfg.get("github_lists") or {}
    jobs, succeeded = [], 0
    if not lists.get("enabled"):
        return jobs, succeeded
    oldest = time.time() - cfg["hours_old"] * 3600
    wanted = lists.get("only_locations") or []
    for url in lists["urls"]:
        try:
            response = requests.get(url, timeout=60)
            response.raise_for_status()
            rows = response.json()
        except (requests.RequestException, ValueError) as exc:
            errors.append(f"github list: {exc}")
            continue
        succeeded += 1
        for row in rows:
            places = row.get("locations") or []
            if not row.get("active") or not row.get("is_visible", True):
                continue
            if row.get("date_posted", 0) < oldest:
                continue
            if wanted and not any(w.lower() in p.lower() for w in wanted for p in places):
                continue
            jobs.append(
                dict(
                    title=clean(row.get("title")),
                    company=clean(row.get("company_name")),
                    location=", ".join(places[:3]),
                    url=clean(row.get("url")),
                    posted=posted_date(row.get("date_posted")),
                    source="github list",
                    junior_source=True,
                )
            )
    return jobs, succeeded


# ------------------------------------------------------------ notifications
def notify(title, message, url=None):
    topic = os.environ.get("NTFY_TOPIC", "").strip()
    if not topic:
        print("::warning::NTFY_TOPIC is not set, so no alert was sent. See the README.")
        return False
    body = {"topic": topic, "title": title[:200], "message": message[:3500]}
    if url:
        body["click"] = url
    server = os.environ.get("NTFY_SERVER") or "https://ntfy.sh"
    for attempt in range(3):
        try:
            response = requests.post(server, json=body, timeout=30)
            if response.ok:
                return True
            problem = f"HTTP {response.status_code}"
        except requests.RequestException as exc:
            problem = type(exc).__name__
        print(f"Notification failed ({problem}), attempt {attempt + 1}/3")
        if attempt < 2:
            time.sleep(5 * (attempt + 1))
    return False


def site_url():
    """The GitHub Pages address, worked out from GITHUB_REPOSITORY (owner/name)."""
    owner, _, name = os.environ.get("GITHUB_REPOSITORY", "").partition("/")
    if not name:
        return None
    root = f"https://{owner.lower()}.github.io/"
    return root if name.lower() == f"{owner}.github.io".lower() else f"{root}{name}/"


def send_alerts(seen, limit):
    """Alert for every job not alerted yet. Unsent ones are retried next run."""
    waiting = [j for j in seen.values() if not j["alerted"]]
    # Clearly junior jobs first, so they are the ones sent individually.
    waiting.sort(key=lambda j: j["level"] == "level not stated")
    if not waiting:
        return True

    def summary(title, jobs):
        lines = [f"- {j['title']} ({j['company']})" for j in jobs[:10]]
        if len(jobs) > 10:
            lines.append(f"...and {len(jobs) - 10} more on the website")
        if not notify(title, "\n".join(lines), site_url()):
            return False
        for j in jobs:
            j["alerted"] = True
        return True

    if not any(j["alerted"] for j in seen.values()):  # first alert ever
        return summary(f"Job alerts are on: {len(waiting)} current jobs", waiting)
    if len(waiting) > limit:  # e.g. just after adding companies
        return summary(f"{len(waiting)} new jobs", waiting)
    for job in waiting:
        posted = job.get("posted")
        when = "posted over 30 days ago" if posted == "30+" else posted and f"posted {posted}"
        details = " | ".join(x for x in (job["location"], job["level"], when) if x)
        if not notify(f"{job['title']} - {job['company']}", details, job["url"]):
            return False
        job["alerted"] = True
    return True


# -------------------------------------------------------------------- state
def key(job):
    """Same title and company on two sites counts as the same job."""
    text = f"{job['title']} @ {job['company']} {job.get('number', '')}"
    return re.sub(r"[^\w]+", " ", text.lower()).strip()


def save(seen):
    def cutoff(job):
        days = COMPANY_FORGET_DAYS if job.get("company_site") else FORGET_AFTER_DAYS
        return (date.today() - timedelta(days=days)).isoformat()

    for k in [k for k, j in seen.items() if j["last_seen"] < cutoff(j)]:
        del seen[k]
    temp = STATE_FILE.with_suffix(".tmp")
    temp.write_text(json.dumps(seen, indent=1, ensure_ascii=False), encoding="utf-8")
    temp.replace(STATE_FILE)


def build_site(seen, cfg, failed, now):
    fields = ("title", "company", "location", "url", "roles", "level", "found")
    data = {
        "checked": now,
        "failed": failed,
        "roles": list(cfg["roles"]),
        # Most recently found first. The page then sorts by posting date.
        # Words added to exclude_words later also hide jobs found earlier.
        "jobs": [{"id": k, "posted": j.get("posted", ""), **{f: j[f] for f in fields}} for k, j in reversed(seen.items())
                 if not has_word(j["title"], cfg["exclude_words"])],
    }
    # Escaping "<" stops text in a job post from being read as HTML.
    text = json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")
    page = PAGE_TEMPLATE.read_text(encoding="utf-8").replace("__DATA__", text)
    SITE_FILE.parent.mkdir(exist_ok=True)
    SITE_FILE.write_text(page, encoding="utf-8")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--test", action="store_true")
    opts = parser.parse_args()

    if opts.test:
        ok = notify("Test from your job alerts", "If you can read this, it works.")
        return 0 if ok else 1

    cfg = yaml.safe_load((HERE / "config.yaml").read_text(encoding="utf-8"))
    first_run = not STATE_FILE.exists()
    seen = {} if first_run else json.loads(STATE_FILE.read_text(encoding="utf-8"))

    # Look further back on the first run, and once more for jobs saved before
    # posting dates were kept, so that those get their dates too.
    if first_run or any("posted" not in j for j in seen.values()):
        cfg["hours_old"] = cfg["first_run_days"] * 24
        cfg["results_per_search"] *= 2

    errors = []
    site_jobs, ok_sites = from_job_sites(cfg, errors)
    list_jobs, ok_lists = from_github_lists(cfg, errors)
    company_jobs, ok_companies = read_companies(
        cfg.get("companies") or [],
        lambda company, title: classify({"title": title, "field": company["field"]}, cfg),
        errors,
    )
    for error in errors:
        print("WARNING", error)

    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    today, new = date.today().isoformat(), {}
    for job in company_jobs + site_jobs + list_jobs:
        match = classify(job, cfg)
        if not match or not job["url"].startswith(("https://", "http://")):
            continue
        k = key(job)
        if k in seen:
            seen[k]["last_seen"] = today
            if job["posted"] and seen[k].get("posted", "") in ("", "30+"):
                seen[k]["posted"] = job["posted"]
            if job.get("field"):  # prefer the company's own link
                seen[k].update(url=job["url"], company_site=True)
        elif k not in new:
            new[k] = {f: job[f] for f in ("title", "company", "location", "url", "posted")} | {
                "roles": match[0], "level": match[1], "found": now, "last_seen": today,
                "alerted": not cfg["notifications"], "company_site": bool(job.get("field")),
            }
    print(f"{len(company_jobs) + len(site_jobs) + len(list_jobs)} jobs read, {len(new)} new matches")

    if opts.dry_run:
        for j in new.values():
            print(f"  [{'/'.join(j['roles'])}; {j['level']}] {j['title']} - "
                  f"{j['company']} ({j['location']})\n      {j['url']}")
        return 0

    if not ok_sites and not ok_lists and not ok_companies:
        print("ERROR: every source failed, so nothing was checked.")
        return 1

    # Unstated levels are added first so clearly junior jobs end up on top.
    seen.update(sorted(new.items(), key=lambda kv: kv[1]["level"] != "level not stated"))
    if ok_sites:
        for j in seen.values():
            j.setdefault("posted", "")
    failed = sorted({re.split(r" / |: ", e)[0] for e in errors})
    build_site(seen, cfg, failed, now)
    save(seen)
    sent_ok = True
    if cfg["notifications"]:
        sent_ok = send_alerts(seen, cfg["max_alerts_per_run"])
        save(seen)
    if cfg.get("searches") and not ok_sites:
        print("ERROR: every job site failed. Only the companies and GitHub list were checked.")
        return 1
    return 0 if sent_ok or not os.environ.get("NTFY_TOPIC", "").strip() else 1


if __name__ == "__main__":
    sys.exit(main())

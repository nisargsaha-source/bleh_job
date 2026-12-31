"""Read jobs in Canada straight from company careers sites.

Most companies use one of a few careers systems, so there is one reader per
system. The company list is in config.yaml. Each reader returns a list of
{"title", "location", "url", "posted"} for every open job it finds in Canada.
"""
import re
import time
from datetime import date, datetime, timedelta, timezone
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote, unquote, urljoin, urlparse
from xml.etree import ElementTree

import requests
from bs4 import BeautifulSoup

MAX_PAGES = 40
CANADA = re.compile(
    r"\bcanada\b|\b(?:ontario|quebec|québec|british columbia|alberta|manitoba|"
    r"saskatchewan|nova scotia|new brunswick|newfoundland)\b|"
    r",\s*(?:ON|QC|BC|AB|MB|SK|NS|NB|NL|PE)\b(?:,\s*CA\b)?",
    re.I,
)


class Site:
    """A web session that is polite and gives clear errors."""

    def __init__(self):
        self.session = requests.Session()
        self.session.headers["User-Agent"] = "Mozilla/5.0 (compatible; personal-job-alerts/1.0)"

    def get(self, url, **kwargs):
        return self._send("GET", url, **kwargs)

    def post(self, url, **kwargs):
        return self._send("POST", url, **kwargs)

    def _send(self, method, url, **kwargs):
        for attempt in range(2):
            time.sleep(0.5)
            try:
                response = self.session.request(method, url, timeout=40, **kwargs)
            except (requests.ConnectionError, requests.Timeout):
                if attempt:
                    raise
                continue
            if response.status_code >= 500 and not attempt:
                time.sleep(3)
                continue
            response.raise_for_status()
            return response


DATE_FORMATS = ("%d-%b-%Y", "%b %d, %Y", "%B %d, %Y", "%d %b %Y", "%d %B %Y",
                "%a, %d %b %Y", "%d/%b/%Y")


def posted_date(value):
    """Any site's way of writing a date, as "YYYY-MM-DD".

    "30+" means posted more than 30 days ago with no exact date (Workday).
    "" means the site gives no date.
    """
    if value is None or value != value or value == "":
        return ""
    if isinstance(value, (int, float)):  # seconds since 1970
        day = datetime.fromtimestamp(value, timezone.utc).date()
    else:
        text = " ".join(str(value).split())
        ago = re.search(r"(\d+)(\+?) days? ago", text, re.I)
        if ago and ago[2]:
            return "30+"
        if ago:
            day = date.today() - timedelta(days=int(ago[1]))
        elif re.search(r"\btoday\b", text, re.I):
            day = date.today()
        elif re.search(r"\byesterday\b", text, re.I):
            day = date.today() - timedelta(days=1)
        else:
            day = None
            try:
                day = date.fromisoformat(text[:10])
            except ValueError:
                pass
            for style in DATE_FORMATS if day is None else ():
                try:  # an RSS date also has a time after the first 16 characters
                    day = datetime.strptime(text[:16] if style[1] == "a" else text, style).date()
                    break
                except ValueError:
                    continue
            if day is None:
                return ""
    return min(day, date.today()).isoformat()


def job(title, location, url, posted=None):
    return {
        "posted": posted_date(posted),
        "title": " ".join((title or "").split()),
        "location": " ".join((location or "").split()),
        "url": url,
    }


def canadian(places):
    """The Canadian places in a list, as text."""
    return "; ".join(p.strip() for p in places if p and CANADA.search(p))


# ------------------------------------------------------------------ readers
def greenhouse(site, company, wanted):
    jobs = []
    for board in company["boards"]:
        rows = site.get(f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs").json()["jobs"]
        for row in rows:
            places = canadian(re.split(r"[;|]", row["location"]["name"]))
            if places:
                jobs.append(job(row["title"], places, row["absolute_url"], row.get("first_published")))
    return jobs


def eightfold(site, company, wanted):
    jobs, start = [], 0
    for _ in range(MAX_PAGES):
        data = site.get(
            f"{company['url']}/api/pcsx/search",
            params={"domain": company["domain"], "query": "", "location": "Canada", "start": start},
        ).json()["data"]
        rows = data["positions"]
        for row in rows:
            places = canadian(row.get("locations") or [])
            if places:
                url = urljoin(company["url"], row["positionUrl"])
                jobs.append(job(row["name"], places, url, row.get("postedTs")))
        start += len(rows)
        if not rows or start >= data["count"]:
            break
    return jobs


def oracle(site, company, wanted):
    host, number = company["url"], company["site"]
    jobs, offset = [], 0
    for _ in range(MAX_PAGES):
        finder = (f"findReqs;siteNumber={number},limit=50,offset={offset},"
                  f"selectedLocationsFacet={company['canada_id']},sortBy=POSTING_DATES_DESC")
        result = site.get(
            f"{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitions"
            f"?onlyData=true&expand=requisitionList.secondaryLocations&finder={finder}"
        ).json()["items"][0]
        rows = result["requisitionList"]
        for row in rows:
            url = f"{host}/hcmUI/CandidateExperience/en/sites/{number}/job/{row['Id']}"
            jobs.append(job(row["Title"], "Canada", url, row.get("PostedDate")))
        offset += len(rows)
        if not rows or offset >= result["TotalJobsCount"]:
            break
    return jobs


def find_canada(facets):
    """Look through Workday's search filters for the one that means Canada."""
    for facet in facets or []:
        for value in facet.get("values") or []:
            if value.get("descriptor", "").strip().lower() == "canada" and value.get("id"):
                return {facet["facetParameter"]: [value["id"]]}
            if value.get("values"):
                found = find_canada([value])
                if found:
                    return found
    return None


def workday(site, company, wanted):
    host = company["url"]
    tenant = urlparse(host).netloc.split(".")[0]
    jobs = []
    for name in company["sites"]:
        api = f"{host}/wday/cxs/{tenant}/{name}"
        search = {"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": ""}
        first = site.post(f"{api}/jobs", json=search).json()
        facet = find_canada(first.get("facets"))
        if facet:
            search["appliedFacets"] = facet
        else:  # no country filter: search by word, then check each job below
            search["searchText"] = "Canada"
        total = None
        for _ in range(MAX_PAGES):
            page = site.post(f"{api}/jobs", json=search).json()
            total = total or page.get("total", 0)  # only the first page has it
            rows = page.get("jobPostings") or []
            for row in rows:
                if not row.get("title") or not row.get("externalPath"):
                    continue
                path, place = row["externalPath"], row.get("locationsText") or ""
                found = job(row["title"], place, f"{host}/{name}{path}", row.get("postedOn"))
                if re.fullmatch(r"\d+ Locations", place):
                    found["location"] = f"Canada ({place.lower()})" if facet else ""
                if not facet and not CANADA.search(found["location"]):
                    if not wanted(found["title"]):
                        continue
                    info = site.get(f"{api}{path}").json()["jobPostingInfo"]
                    places = [info.get("location"), *(info.get("additionalLocations") or [])]
                    country = (info.get("country") or {}).get("descriptor") or ""
                    if country == "Canada":
                        found["location"] = f"{info.get('location')}, Canada"
                    elif canadian(places):
                        found["location"] = canadian(places)
                    else:
                        continue
                jobs.append(found)
            search["offset"] += 20
            if not rows or search["offset"] >= total:
                break
    return jobs


def avature(site, company, wanted):
    """Avature lists a few jobs per page, as ordinary web pages."""
    base = f"{company['url']}/SearchJobs/Canada/"
    jobs, seen = [], set()
    for _ in range(MAX_PAGES):
        page = site.get(f"{base}?{company['page_size']}=6&{company['offset']}={len(seen)}")
        soup, before = BeautifulSoup(page.text, "html.parser"), len(seen)
        for link in soup.select('a[href*="/JobDetail/"]'):
            title = link.get_text(" ", strip=True)
            url = urljoin(page.url, link["href"])
            number = re.search(r"/(\d+)(?:\?|$)", url)
            if not number or number[1] in seen:
                continue
            if not title or re.match(r"(apply|view|learn|read|share|save)\b", title, re.I):
                continue
            seen.add(number[1])
            box = link.find_parent(["article", "li", "tr"]) or link.parent
            text = box.get_text("\n", strip=True)
            line = next((x for x in text.split("\n") if x != title and CANADA.search(x)), "")
            if company.get("shows_location") and not line and "Multiple Locations" not in text:
                continue  # a job elsewhere that only mentions Canada
            day = re.search(r"\b\d{1,2}-[A-Za-z]{3}-\d{4}\b", text)
            jobs.append(job(title, line[:80] or "Canada (see posting)", url, day and day[0]))
        if len(seen) == before:
            break
    return jobs


def successfactors(site, company, wanted):
    jobs, seen = [], set()
    for _ in range(MAX_PAGES):
        page = site.get(
            f"{company['url']}/search/",
            params={"q": "", "sortColumn": "referencedate", "sortDirection": "desc",
                    "startrow": len(seen)},
        )
        soup, before = BeautifulSoup(page.text, "html.parser"), len(seen)
        for link in soup.select('a[href*="/job/"]'):
            url = urljoin(page.url, link["href"])
            title = link.get_text(" ", strip=True)
            if not title or url in seen:
                continue
            seen.add(url)
            row = link.find_parent("tr") or link.find_parent("li")
            place = row.select_one(".jobLocation") if row else None
            day = row.select_one(".jobDate") if row else None
            found = job(title, place.get_text(" ", strip=True) if place else "Canada", url,
                        day and day.get_text(" ", strip=True))
            # Utilities reuse plain titles like "Engineer", so tell postings apart by number.
            found["number"] = url.rstrip("/").split("/")[-1]
            jobs.append(found)
        if len(seen) == before:
            break
    return jobs


def successfactors_feed(site, company, wanted):
    """Newer SuccessFactors sites draw the list with JavaScript, so read their feed."""
    root = ElementTree.fromstring(site.get(f"{company['url']}/sitemap.xml").content)
    jobs = []
    for item in root.iter("item"):
        fields = {child.tag.split("}")[-1]: (child.text or "").strip() for child in item}
        url = fields.get("link", "")
        # Titles end with the place: "Network Architect (Oshawa, ON, CA, L1H 8W8)"
        title, place = fields.get("title", ""), fields.get("location", "")
        ending = re.search(r"\s*\(([^()]*,\s*CA\b[^()]*)\)\s*$", title)
        if ending:
            title, place = title[: ending.start()], place or ending[1]
        if not title and url:
            title = unquote(url.split("/job/")[-1].split("/")[0]).replace("-", " ")
        if url:
            day = fields.get("pubDate") or fields.get("publish_date") or fields.get("date")
            jobs.append(job(title, place or "Canada", url, day))
    return jobs


def jibe(site, company, wanted):
    jobs, read = [], 0
    for page in range(1, MAX_PAGES + 1):
        data = site.get(f"{company['url']}/api/jobs", params={"country": "Canada", "page": page}).json()
        rows = [row.get("data", row) for row in data.get("jobs") or []]
        for row in rows:
            place = row.get("full_location") or row.get("location_name") or ""
            country = row.get("country") or ""
            if country not in ("Canada", "CA") and not CANADA.search(place):
                continue
            url = f"{company['url']}/jobs/{quote(str(row.get('slug') or row['req_id']))}"
            jobs.append(job(row["title"], place or "Canada", url, row.get("posted_date")))
        read += len(rows)
        if not rows or read >= int(data.get("totalCount") or 0):
            break
    return jobs


READERS = {f.__name__: f for f in (
    greenhouse, eightfold, oracle, workday, avature, successfactors, successfactors_feed, jibe)}


# --------------------------------------------------------------------- main
def read_companies(companies, wanted, errors):
    """Read every company. `wanted(company, title)` says if a title matters.

    Returns (jobs, names of the companies that were read).
    """
    def read(company):
        try:
            found = READERS[company["system"]](
                Site(), company, lambda title: wanted(company, title))
            if not found:
                return company, [], "no jobs in Canada found; the site may have changed"
            return company, found, None
        except Exception as exc:  # one broken site must not stop the rest
            return company, [], f"{type(exc).__name__}: {exc}"

    jobs, read_ok = [], []
    with ThreadPoolExecutor(max_workers=6) as pool:
        for company, found, problem in pool.map(read, companies):
            name = company["name"]
            if problem:
                errors.append(f"{name}: {problem[:200]}")
                continue
            matches = sum(1 for j in found if wanted(company, j["title"]))
            print(f"{name}: {len(found)} open jobs in Canada, {matches} match")
            read_ok.append(name)
            jobs += [{**j, "company": name, "field": company["field"], "source": name}
                     for j in found]
    return jobs, read_ok

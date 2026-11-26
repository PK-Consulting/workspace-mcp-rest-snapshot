#!/usr/bin/env python3
"""Workspace MCP servers that call Google's REST APIs.

Pulls npm, PyPI and the official MCP registry, keeps the packages that describe
themselves as MCP servers for a Google Workspace product and declare a dependency
on one of Google's REST client libraries, merges packages that belong to the same
project, and writes two dated CSV files.

    python collect.py                      full pull, writes into ./data
    python collect.py --out DIR            write the CSV files somewhere else
    python collect.py --raw DIR            also keep the registry answers as JSON
    python collect.py --from-raw DIR       no network: rebuild the CSV files from saved JSON
    python collect.py --npm-results N      read N npm search results per query instead of 2,000
    python collect.py --summary FILE ...   print the headline numbers of saved CSV files

Read-only queries against public registries. Standard library only, Python 3.9+.
A full pull takes about half an hour: roughly 1,600 small requests, sent one at
a time and with pauses, because pypistats wants about one request per second.
"""
import argparse
import collections
import csv
import datetime
import json
import pathlib
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

USER_AGENT = "workspace-mcp-rest-count/1.0"

# ---------------------------------------------------------------- what counts

# A package has to say "MCP" and name a Workspace product.
# "gworkspace" only counts at the start of a word, so "codegworkspace" stays out.
MCP = re.compile(r"mcp|model[\s\-_]?context[\s\-_]?protocol", re.I)
PRODUCT = re.compile(
    r"gmail|google[\s\-_]?drive|gdrive|google[\s\-_]?calendar|gcal\b|gcal[\-_]"
    r"|google[\s\-_]?workspace|googleworkspace|(?<![a-z])gworkspace|gsuite|g[\s\-]suite"
    r"|google[\s\-_]?docs|google[\s\-_]?sheets|google[\s\-_]?slides"
    r"|google[\s\-_]?chat|google[\s\-_]?tasks",
    re.I,
)

# Product labels for the split. A package can carry several.
PRODUCTS = {
    "Gmail": r"gmail",
    "Drive": r"google[\s\-_]?drive|gdrive",
    "Calendar": r"google[\s\-_]?calendar|gcal",
    "Sheets": r"google[\s\-_]?sheets",
    "Docs": r"google[\s\-_]?docs",
    "Slides": r"google[\s\-_]?slides",
    "Chat": r"google[\s\-_]?chat",
    "Tasks": r"google[\s\-_]?tasks",
    "Several products": r"google[\s\-_]?workspace|googleworkspace|gworkspace|gsuite|g[\s\-]suite",
}

# npm has a search API, so we ask it. Every term is sent as "mcp <term>".
NPM_TERMS = [
    "gmail", "google drive", "gdrive", "google calendar", "gcal", "google workspace",
    "gsuite", "google docs", "google sheets", "google slides", "google chat", "google tasks",
]
# The search matches loosely and reports more than 100,000 hits per query. The script
# reads this many of them, in npm's own ranking. npm stops at about 5,000.
NPM_RESULTS_PER_QUERY = 2000

# PyPI has no usable search API, so we read the full index of project names and
# keep the names that contain "mcp" plus one of these words. The summary of each
# of those is then checked against PRODUCT.
PYPI_NAME = re.compile(r"google|gmail|drive|calendar|gcal|workspace|gsuite|docs|sheets|slides", re.I)

# The MCP registry searches server names only, so the terms are short.
REGISTRY_TERMS = ["google", "gmail", "gdrive", "gcal", "gsuite", "workspace", "drive", "calendar", "sheets", "docs"]

# The dependency that makes a package count: Google's REST client and auth
# libraries, plus a few wrappers that sit directly on top of them.
REST_NPM = re.compile(
    r"^(googleapis|@googleapis/.+|google-auth-library|@google-cloud/local-auth|gmail-api-.+|google-spreadsheet)$"
)
REST_PYPI = re.compile(
    r"^(google-api-python-client|google-auth|google-auth-oauthlib|google-auth-httplib2|gspread|pydrive2?|simplegmail|ezgmail)$"
)

# Packages published under Google's own npm scopes are left out.
GOOGLE_NPM_SCOPE = re.compile(r"^@(googleworkspace|google|googleapis|google-cloud)/", re.I)

# Accounts that republish other people's servers under their own prefix.
MIRROR = re.compile(r"^(@iflow-mcp/|@mseep/|iflow-mcp[_\-]|mseep[_\-])", re.I)

GITHUB = re.compile(r"github\.com[/:]([\w.\-]+)/([\w.\-]+)", re.I)

# Google's own MCP servers for Workspace data sit on hosts like gmailmcp.googleapis.com.
WORKSPACE_MCP_HOST = re.compile(r"^[a-z]+mcp\.googleapis\.com$")
GOOGLE_HOST = re.compile(r"(^|\.)(googleapis\.com|goog)$")

PACKAGE_COLUMNS = [
    "source", "package", "repository", "project_group", "products",
    "rest_dependency", "mirror", "weekly_downloads", "collected_at",
]
REGISTRY_COLUMNS = [
    "name", "repository", "packages", "remote_urls", "remote_run_by",
    "status", "published_at", "collected_at",
]

# ---------------------------------------------------------------- http

FAILED = []  # requests that still failed after all retries


def log(*parts):
    print(*parts, file=sys.stderr, flush=True)


def get_json(url, accept="application/json", timeout=60, tries=5):
    """GET a URL and parse the JSON answer. None for "not found" and for failures."""
    for attempt in range(tries):
        wait = 2 * (attempt + 1)
        try:
            request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": accept})
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return json.loads(response.read().decode("utf-8", "replace"))
        except urllib.error.HTTPError as error:
            if error.code == 404:
                return None
            if error.code == 429:  # asked to slow down: wait at least as long as the server says
                asked = error.headers.get("Retry-After", "")
                wait = min(max(int(asked) if asked.isdigit() else 0, 15 * (attempt + 1)), 120)
            problem = error
        except Exception as error:  # timeouts, connection resets, broken JSON
            problem = error
        if attempt < tries - 1:
            time.sleep(wait)
    FAILED.append(url)
    log("  failed:", url, problem)
    return None


# ---------------------------------------------------------------- pulls


def search_npm(results_per_query):
    found = {}
    for term in NPM_TERMS:
        start = 0
        first_of_page_one = None
        while True:
            query = urllib.parse.urlencode({"text": f"mcp {term}", "size": 250, "from": start})
            page = get_json("https://registry.npmjs.org/-/v1/search?" + query)
            if not page:
                break
            objects = page.get("objects", [])
            if objects:
                # Past its last page npm starts again at the top instead of stopping.
                first = objects[0]["package"]["name"]
                if start and first == first_of_page_one:
                    break
                if not start:
                    first_of_page_one = first
            for entry in objects:
                package = entry["package"]
                keywords = package.get("keywords") or []
                if isinstance(keywords, str):
                    keywords = [keywords]
                text = " ".join([package.get("name", ""), package.get("description") or "", " ".join(keywords)])
                if PRODUCT.search(text) and MCP.search(text):
                    found[package["name"]] = {
                        "name": package["name"],
                        "description": package.get("description"),
                        "keywords": keywords,
                        "links": package.get("links"),
                    }
            start += 250
            if not objects or start >= page.get("total", 0) or start >= results_per_query:
                break
            time.sleep(0.3)
        log(f"npm: {len(found)} candidates after '{term}'")
    return found


def fetch_npm(results_per_query=NPM_RESULTS_PER_QUERY):
    found = search_npm(results_per_query)
    for number, (name, record) in enumerate(found.items(), 1):
        latest = get_json("https://registry.npmjs.org/" + urllib.parse.quote(name, safe="@") + "/latest")
        dependencies = (latest or {}).get("dependencies")
        record["dependencies"] = sorted(dependencies) if isinstance(dependencies, dict) else []
        downloads = get_json("https://api.npmjs.org/downloads/point/last-week/" + name)
        record["downloads_last_week"] = (downloads or {}).get("downloads")
        if number % 100 == 0:
            log(f"npm: {number} of {len(found)} packages looked up")
        time.sleep(0.1)
    return found


def fetch_pypi():
    index = get_json("https://pypi.org/simple/", accept="application/vnd.pypi.simple.v1+json", timeout=180)
    if not index:
        sys.exit("The PyPI index could not be read, so there is nothing to count.")
    names = [project["name"] for project in index["projects"]]
    by_name = [name for name in names if MCP.search(name) and PYPI_NAME.search(name)]
    log(f"pypi: {len(names)} projects in the index, {len(by_name)} names match")
    found = {}
    for name in by_name:
        answer = get_json(f"https://pypi.org/pypi/{name}/json")
        time.sleep(0.15)
        if not answer:
            continue
        info = answer["info"]
        keywords = info.get("keywords") or ""
        if isinstance(keywords, list):
            keywords = " ".join(keywords)
        text = " ".join([name, info.get("summary") or "", keywords])
        if not PRODUCT.search(text):
            continue
        urls = list((info.get("project_urls") or {}).values()) + [info.get("home_page") or ""]
        found[name] = {
            "name": name,
            "summary": info.get("summary"),
            "requires_dist": info.get("requires_dist") or [],
            "urls": [url for url in urls if url],
        }
    log(f"pypi: {len(found)} candidates after the summary check, asking pypistats")
    for name, record in found.items():
        stats = get_json(f"https://pypistats.org/api/packages/{name.lower()}/recent")
        record["downloads_last_week"] = ((stats or {}).get("data") or {}).get("last_week")
        time.sleep(1.1)
    return found, {"pypi_total_projects": len(names), "pypi_name_matches": len(by_name)}


def fetch_registry():
    found = {}
    entries_read = 0
    for term in REGISTRY_TERMS:
        cursor = None
        for _ in range(200):
            params = {"search": term, "limit": 100}
            if cursor:
                params["cursor"] = cursor
            page = get_json("https://registry.modelcontextprotocol.io/v0/servers?" + urllib.parse.urlencode(params))
            if not page:
                break
            for entry in page.get("servers", []):
                entries_read += 1
                server = entry["server"]
                official = entry.get("_meta", {}).get("io.modelcontextprotocol.registry/official", {})
                if not official.get("isLatest", True):
                    continue
                if PRODUCT.search(server.get("name", "") + " " + (server.get("description") or "")):
                    found[server["name"]] = {
                        "name": server["name"],
                        "description": server.get("description"),
                        "repo": (server.get("repository") or {}).get("url"),
                        "has_remote": bool(server.get("remotes")),
                        "remote_urls": [remote.get("url") for remote in server.get("remotes") or []],
                        "packages": [
                            (package.get("registryType"), package.get("identifier"))
                            for package in server.get("packages") or []
                        ],
                        "status": official.get("status"),
                        "publishedAt": official.get("publishedAt"),
                    }
            cursor = (page.get("metadata") or {}).get("nextCursor")
            if not cursor:
                break
            time.sleep(0.2)
        log(f"registry: {len(found)} servers after '{term}'")
    return found, {"registry_raw_entries": entries_read}


# ---------------------------------------------------------------- classify and merge


def github_repo(urls):
    for url in urls:
        match = GITHUB.search(url or "")
        if match:
            return (match.group(1) + "/" + re.sub(r"\.git$", "", match.group(2))).lower()
    return ""


def requirement_name(requirement):
    """'google-auth[requests]>=2.0; extra == "x"' gives 'google-auth'."""
    match = re.match(r"\s*([A-Za-z0-9][A-Za-z0-9._\-]*)", requirement or "")
    return re.sub(r"[-_.]+", "-", match.group(1)).lower() if match else ""


def product_labels(text):
    return [label for label, pattern in PRODUCTS.items() if re.search(pattern, text, re.I)]


def build_package_rows(npm, pypi, collected_at):
    rows = []
    for name, record in npm.items():
        if GOOGLE_NPM_SCOPE.match(name):
            continue
        matched = [dep for dep in record.get("dependencies") or [] if REST_NPM.match(dep)]
        if not matched:
            continue
        links = record.get("links") or {}
        description = record.get("description") or ""
        text = " ".join([name, description, " ".join(record.get("keywords") or [])])
        rows.append({
            "source": "npm",
            "package": name,
            "repository": github_repo([links.get("repository"), links.get("homepage")]),
            "description": description.strip().lower(),
            "products": product_labels(text),
            "rest_dependency": matched,
            "mirror": bool(MIRROR.match(name)),
            "weekly_downloads": record.get("downloads_last_week") or 0,
        })
    for name, record in pypi.items():
        required = [requirement_name(item) for item in record.get("requires_dist") or []]
        matched = sorted({item for item in required if REST_PYPI.match(item)})
        if not matched:
            continue
        summary = record.get("summary") or ""
        rows.append({
            "source": "pypi",
            "package": name,
            "repository": github_repo(record.get("urls") or []),
            "description": summary.strip().lower(),
            "products": product_labels(name + " " + summary),
            "rest_dependency": matched,
            "mirror": bool(MIRROR.match(name)),
            "weekly_downloads": record.get("downloads_last_week") or 0,
        })

    # Two packages are the same project if they point at the same GitHub repository
    # or carry the same description (25 characters or more, to skip "MCP server").
    parent = list(range(len(rows)))

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    shared = collections.defaultdict(list)
    for i, row in enumerate(rows):
        if row["repository"]:
            shared["repo:" + row["repository"]].append(i)
        if len(row["description"]) >= 25:
            shared["text:" + row["description"]].append(i)
    for members in shared.values():
        for i in members[1:]:
            parent[root(i)] = root(members[0])
    groups = collections.defaultdict(list)
    for i in range(len(rows)):
        groups[root(i)].append(rows[i])

    # A group is named after its most downloaded package that is not a mirror.
    for members in groups.values():
        originals = [row for row in members if not row["mirror"]] or members
        lead = sorted(originals, key=lambda row: (-row["weekly_downloads"], row["source"], row["package"].lower()))[0]
        for row in members:
            row["project_group"] = lead["source"] + ":" + lead["package"]

    rows.sort(key=lambda row: (row["source"], row["package"].lower()))
    return [
        {
            "source": row["source"],
            "package": row["package"],
            "repository": row["repository"],
            "project_group": row["project_group"],
            "products": ";".join(row["products"]),
            "rest_dependency": ";".join(row["rest_dependency"]),
            "mirror": "yes" if row["mirror"] else "no",
            "weekly_downloads": row["weekly_downloads"],
            "collected_at": collected_at,
        }
        for row in rows
    ]


def remote_run_by(urls):
    """Who runs the hosted endpoint of a registry entry, judged by the host name only."""
    hosts = [(urllib.parse.urlsplit(url or "").hostname or "").lower() for url in urls]
    if not hosts:
        return ""
    if any(WORKSPACE_MCP_HOST.match(host) for host in hosts):
        return "Google Workspace MCP server"
    if any(GOOGLE_HOST.search(host) for host in hosts):
        return "Google, other"
    return "third party"


def build_registry_rows(registry, collected_at):
    rows = []
    for name, record in registry.items():
        urls = [url for url in record.get("remote_urls") or [] if url]
        packages = [f"{kind}:{identifier}" for kind, identifier in record.get("packages") or []]
        rows.append({
            "name": name,
            "repository": record.get("repo") or "",
            "packages": ";".join(packages),
            "remote_urls": ";".join(urls),
            "remote_run_by": remote_run_by(urls),
            "status": record.get("status") or "",
            "published_at": record.get("publishedAt") or "",
            "collected_at": collected_at,
        })
    rows.sort(key=lambda row: row["name"].lower())
    return rows


# ---------------------------------------------------------------- files


def write_csv(path, columns, rows):
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def read_csv(path):
    with pathlib.Path(path).open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def summarise_packages(rows):
    groups = collections.defaultdict(list)
    for row in rows:
        groups[row["project_group"]].append(row)
    kept = [members for members in groups.values() if any(row["mirror"] == "no" for row in members)]
    downloads = sorted(((int(row["weekly_downloads"]), row["package"]) for row in rows), reverse=True)
    total = sum(count for count, _ in downloads)
    per_product = collections.Counter()
    for members in kept:
        labels = {label for row in members for label in row["products"].split(";") if label}
        per_product.update(labels)
    print(f"Packages: {len(rows)} "
          f"(npm {sum(row['source'] == 'npm' for row in rows)}, PyPI {sum(row['source'] == 'pypi' for row in rows)})")
    print(f"Distinct projects: {len(kept)} ({len(groups)} if mirror-only groups are kept)")
    print(f"Downloads in the last week: {total:,}")
    print("Distinct projects by product:",
          ", ".join(f"{label} {count}" for label, count in per_product.most_common()))
    if total:
        print(f"Download concentration: top package ({downloads[0][1]}) {100 * downloads[0][0] / total:.1f}%, "
              f"top five {100 * sum(count for count, _ in downloads[:5]) / total:.1f}%")


def summarise_registry(rows):
    run_by = collections.Counter(row["remote_run_by"] for row in rows if row["remote_urls"])
    print(f"MCP registry: {len(rows)} Workspace servers, {sum(run_by.values())} with a remote "
          f"(third party {run_by['third party']}, Google other {run_by['Google, other']}, "
          f"Google Workspace MCP server {run_by['Google Workspace MCP server']})")


def summarise(paths):
    for path in paths:
        rows = read_csv(path)
        print(path)
        if rows and "package" in rows[0]:
            summarise_packages(rows)
        elif rows and "remote_run_by" in rows[0]:
            summarise_registry(rows)
        else:
            print("Not one of this script's CSV files.")
        print()


def main():
    parser = argparse.ArgumentParser(description="Count Workspace MCP servers that call Google's REST APIs.")
    parser.add_argument("--out", default="data", help="folder for the CSV files (default: data)")
    parser.add_argument("--raw", help="folder to keep the raw registry answers in, as JSON")
    parser.add_argument("--from-raw", help="skip the network and build the CSV files from this folder")
    parser.add_argument("--date", help="collection date for --from-raw, YYYY-MM-DD (default: the date saved with the raw files)")
    parser.add_argument("--npm-results", type=int, default=NPM_RESULTS_PER_QUERY, metavar="N",
                        help=f"npm search results to read per query (default: {NPM_RESULTS_PER_QUERY}, npm stops at about 5,000)")
    parser.add_argument("--summary", nargs="+", metavar="FILE", help="print the numbers of saved CSV files and stop")
    args = parser.parse_args()

    if args.summary:
        summarise(args.summary)
        return

    if args.from_raw:
        raw = pathlib.Path(args.from_raw)
        npm, pypi, registry = (load_json(raw / name) for name in ("npm.json", "pypi.json", "registry.json"))
        meta = load_json(raw / "meta.json") if (raw / "meta.json").exists() else {}
        collected_at = args.date or meta.get("collected_at")
        if not collected_at:
            sys.exit("These raw files carry no date. Pass it with --date YYYY-MM-DD.")
    else:
        collected_at = datetime.date.today().isoformat()

    out = pathlib.Path(args.out)
    package_file = out / f"workspace-mcp-rest-{collected_at}.csv"
    registry_file = out / f"mcp-registry-workspace-{collected_at}.csv"
    for path in (package_file, registry_file):
        if path.exists():
            sys.exit(f"{path} is already there. Snapshots are never overwritten: "
                     "use another --out folder, or move the old file yourself.")

    if not args.from_raw:
        npm = fetch_npm(args.npm_results)
        pypi, pypi_meta = fetch_pypi()
        registry, registry_meta = fetch_registry()
        meta = {"collected_at": collected_at, "npm_results_per_query": args.npm_results, **pypi_meta, **registry_meta}
        if args.raw:
            raw = pathlib.Path(args.raw)
            raw.mkdir(parents=True, exist_ok=True)
            for name, content in (("npm.json", npm), ("pypi.json", pypi), ("registry.json", registry), ("meta.json", meta)):
                (raw / name).write_text(json.dumps(content, indent=1), encoding="utf-8")

    out.mkdir(parents=True, exist_ok=True)
    write_csv(package_file, PACKAGE_COLUMNS, build_package_rows(npm, pypi, collected_at))
    write_csv(registry_file, REGISTRY_COLUMNS, build_registry_rows(registry, collected_at))

    log(f"candidates: npm {len(npm)}, PyPI {len(pypi)}, registry {len(registry)}")
    for key in ("pypi_total_projects", "pypi_name_matches", "registry_raw_entries"):
        if key in meta:
            log(f"{key}: {meta[key]}")
    if FAILED:
        log(f"WARNING: {len(FAILED)} requests failed after retries, so this snapshot may be short. See the lines above.")
    summarise([package_file, registry_file])


if __name__ == "__main__":
    main()

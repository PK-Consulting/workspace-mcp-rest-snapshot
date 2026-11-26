# Workspace MCP servers that call Google's REST APIs (snapshot 2026-11-26)

A list of open-source MCP servers for Gmail, Drive, Calendar, Docs, Sheets, Slides, Chat and Tasks that reach Google through its REST client libraries, and the script that made the list.

On November 24, 2026, Google announced that AI agents "must use MCP to access Workspace data, rather than calling Workspace REST APIs directly", with technical enforcement from February 1, 2027. This repo counts how many published MCP servers go through REST today. I made the count for a blog post, "Google gives AI agents 69 days to move to Workspace MCP". The post explains what the new terms mean for these projects. This repo only lists them.

The list describes how these packages reach Google. It isn't a judgement of any project on it.

## The numbers

Pulled on November 26, 2026:

- 398 packages (288 on npm, 110 on PyPI)
- 292 distinct projects, or 307 if the groups that hold nothing but republished mirrors are kept
- 184,242 downloads in the last week
- Distinct projects by product: Gmail 130, Drive 87, several products 82, Sheets 75, Calendar 57, Docs 52, Slides 18, Tasks 15, Chat 5. A project counts once for every product it names, so these add up to more than 292.
- The downloads are concentrated: the top package (`workspace-mcp`) has 39% of them and the top five have 67%.
- The official MCP registry lists 128 Workspace servers. 35 of them have a remote, meaning a hosted endpoint: 34 are run by third parties and one by Google, a documentation search server (`goog.workspace-developer/developer-tools`). None point at Google's Workspace data servers.

The npm part is a lower bound, because the script reads only the first 2,000 results of each search. See Limits.

You can print all of this from the files:

```
python collect.py --summary data/workspace-mcp-rest-2026-11-26.csv data/mcp-registry-workspace-2026-11-26.csv
```

## Files

- `collect.py` does the whole pull and writes two dated CSV files. Standard library only.
- `data/workspace-mcp-rest-2026-11-26.csv` is the frozen snapshot the post uses, one row per package.
- `data/mcp-registry-workspace-2026-11-26.csv` holds the 128 registry entries from the same day.
- `data/sample-25.csv` is a random sample of 25 matched packages, drawn as a sanity check.

Columns of the package file:

| Column | Meaning |
|---|---|
| `source` | `npm` or `pypi` |
| `package` | package name |
| `repository` | GitHub owner and repository in lower case, empty if the package links none |
| `project_group` | the project this package was merged into, named after its most downloaded package that isn't a mirror |
| `products` | Workspace products named in the package's text, separated by `;` |
| `rest_dependency` | the declared dependencies that made the package count, separated by `;` |
| `mirror` | `yes` if the package comes from an account that republishes other people's servers |
| `weekly_downloads` | downloads in the last week, from npm or pypistats |
| `collected_at` | date of the pull |

The registry file has `name`, `repository`, `packages`, `remote_urls`, `remote_run_by`, `status`, `published_at` and `collected_at`.

## Method

1. **npm.** The registry's search API, with 12 queries: `mcp` plus gmail, google drive, gdrive, google calendar, gcal, google workspace, gsuite, google docs, google sheets, google slides, google chat, google tasks. The script reads the first 2,000 results of each query. A hit stays if its name, description or keywords mention MCP and a Workspace product. That gave 481 candidates. For each one the script reads the dependencies of the latest version and last week's downloads.
2. **PyPI.** PyPI has no search API, so the script reads the full index of project names (949,967 that day) and keeps the names that contain "mcp" plus one of google, gmail, drive, calendar, gcal, workspace, gsuite, docs, sheets or slides. That gave 418 names. A name stays if the name, summary or keywords mention a Workspace product, which left 132 candidates. Downloads come from pypistats.
3. **The REST dependency.** A candidate counts if it declares a dependency on one of Google's REST client or auth libraries. On npm: `googleapis`, `@googleapis/*`, `google-auth-library`, `@google-cloud/local-auth`, `gmail-api-*`, `google-spreadsheet`. On PyPI: `google-api-python-client`, `google-auth`, `google-auth-oauthlib`, `google-auth-httplib2`, `gspread`, `pydrive`, `pydrive2`, `simplegmail`, `ezgmail`. Packages under Google's own npm scopes are left out (two candidates that day). 398 packages are left.
4. **Projects.** Many servers are published more than once. Two packages count as one project if they link the same GitHub repository or carry the same description of 25 characters or more. That gives 307 groups. 15 of them hold only packages from accounts that republish other people's servers (`@iflow-mcp/`, `@mseep/`, `iflow-mcp_`, `mseep-`). Those 15 don't count as projects, which leaves 292. Their rows stay in the file with `mirror` set to `yes`.
5. **MCP registry.** A name search on the official registry with 10 terms (google, gmail, gdrive, gcal, gsuite, workspace, drive, calendar, sheets, docs), paged to the end: 4,197 entries read. The latest version of a server stays if its name or description mentions a Workspace product. That gave 128 servers. They go into their own file and aren't part of the 398.
6. **Who runs a remote.** `remote_run_by` goes by host name alone. A host like `gmailmcp.googleapis.com` is one of Google's Workspace MCP servers. Any other host under `googleapis.com` or `.goog` is Google. Everything else is a third party.
7. **Sanity check.** Going by their names and descriptions, all 25 packages in the random sample are MCP servers for a Workspace product.

## Limits

- npm's search matches loosely: each of the 12 queries reports between 143,000 and 623,000 hits. The script reads the first 2,000 of each, in npm's own ranking, and matching packages keep turning up below that. So the npm numbers are a lower bound. Reading every query to the end of what npm returns (about 5,250 results) on the same day gave 509 packages and 351 projects. The extra packages are small: about 1,900 downloads a week between them, around 1% of the total. `--npm-results 5250` does that.
- npm's ranking moves too. A repeat pull a few hours later, with the same 2,000 results per query, found five candidates the snapshot had missed and missed two it had found. None of the seven had been published or removed in between.
- The evidence is a text match plus a declared dependency. I didn't run these servers or read their code.
- 14 of the 398 packages declare Google's auth libraries but no client library. They're counted because a server that calls the REST endpoints by hand still authenticates this way.
- Optional dependencies count. One package (`colab-drive-mcp`) is in the list through an optional extra.
- Not counted: servers that call Google over plain HTTP without any of these libraries, projects that live only on GitHub, other package ecosystems, private code.
- Downloads are registry figures. They include CI runs, mirrors and bots, and they don't translate into users or companies.
- The merge rule is simple. A fork that keeps the original repository link counts as the same project. A copy with its own description and no repository link counts as a separate one. 128 of the 398 packages link no GitHub repository.
- Product labels come from the package's own text. "Several products" means the text says Google Workspace or G Suite. One package (`googlemcp`) has no label, because PyPI keywords count for the match but not for the label.
- Registries change every day. A fresh pull will give slightly different numbers, and that's expected. The dated file is the one the post refers to.

## Run it yourself

```
python collect.py
```

It needs Python 3.9 or newer and nothing else. A full pull takes about half an hour: roughly 1,600 small requests, sent one at a time and with pauses, because pypistats wants about one request per second. It writes two files with today's date into `data/` and never overwrites an existing one. If a request still fails after several tries, the script says so at the end.

```
python collect.py --out some/folder       write the CSV files somewhere else
python collect.py --raw raw               also keep the registry answers as JSON
python collect.py --from-raw raw          rebuild the CSV files from that JSON, no network
python collect.py --npm-results 5250      read npm's search results to the end
python collect.py --summary FILE ...      print the numbers of saved CSV files
```

## Corrections

If a package is listed that shouldn't be, or one is missing, open an issue.

## Disclosure

I'm Paul Karrmann. I build Vortner, a permission layer between company tools and AI clients. Google's new rules impact products like mine.

## Licence

MIT, see `LICENSE`.

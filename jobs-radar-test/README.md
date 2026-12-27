# Jobs radar: rules-only test

A test of running the jobs radar with GitHub Actions and fixed rules only, no AI.
It does not change the real board in `../jobs-radar/`.

- `.github/workflows/jobs-radar-test.yml` runs every day at 03:37 UTC, and can be started
  by hand from the repository's **Actions** tab ("Run workflow").
- `tools/radar_crawl.py` visits the jobs pages in `data/pages.json` and lists matching titles.
- `tools/verify.py` opens each posting (respecting robots.txt) and keeps those that look
  open, European and the right kind of role. Each file records what was dropped and why
  under `"stats"`.
- Results: `jobs.json` (energy & ML) and `jobs-proc.json` (process & HSE), shown at
  https://amirrezakvn2.github.io/jobs-radar-test/

Limits compared with the AI-checked board: titles are not translated, summaries are the
first lines of the ad, no cover letters, no job-board or LinkedIn search, and more false
matches get through. `data/` is a snapshot of the directory and is not updated automatically.

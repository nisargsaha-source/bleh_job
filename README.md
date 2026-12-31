# Junior ECE jobs: website and phone alerts

Checks job sites every 3 hours for junior electrical and computer engineering
roles in Canada. New ones go on your own web page and to your phone. It runs
free on GitHub, so your computer can be off.

Built on [JobSpy](https://github.com/speedyapply/JobSpy) (reads the job sites),
[ntfy](https://ntfy.sh) (phone alerts) and the
[SimplifyJobs](https://github.com/SimplifyJobs/New-Grad-Positions) new-grad list.

## Setup

1. **Repository.** Create a new **public** GitHub repository and upload
   everything in this folder. If `.github` does not upload (it is hidden on
   Mac), choose **Add file > Create new file**, name it
   `.github/workflows/job-alerts.yml`, and paste in that file's contents.
2. **Website.** Open **Settings > Pages** and set **Source** to **GitHub
   Actions**.
3. **Phone.** Install the **ntfy** app and subscribe to a topic name you make
   up, such as `jobs-` plus random letters. Make it hard to guess: anyone who
   knows it can read your alerts.
4. **Topic name.** Open **Settings > Secrets and variables > Actions > New
   repository secret**. Name: `NTFY_TOPIC`. Value: your topic name.
5. **Test.** Open **Actions > Job alerts > Run workflow**, tick the test box and
   run it. Your phone should buzz.
6. **Go.** Run it again without the box. After a few minutes your page is at
   `https://YOUR-USERNAME.github.io/REPOSITORY-NAME/`.

The repository is public because GitHub only hosts pages from private ones on
paid plans. The page and job list are therefore visible to anyone with the link.
Your topic name stays secret, as do your Applied and Hidden marks. Never write
the topic name in a file.

The first run looks back 30 days and sends one summary. After that you get one
alert per new job, or a single summary if more than 10 appear at once.

## Companies checked directly

16 careers sites are read directly, as well as the job sites: AMD, Intel,
Qualcomm, Marvell, Synopsys, Tenstorrent, Hydro One, Ontario Power Generation,
Toronto Hydro, Siemens, Schneider Electric, Hitachi Energy, Ericsson, Nokia,
Ciena and BlackBerry QNX. The list is under `companies` in `config.yaml`.

Every open junior job in Canada is included, even older postings. A job is removed about a week after it
leaves the company's site. The log of each run says how many jobs were read from
each company.

## Dates and order

The website sorts by the date each job was posted, newest first. Switch to
**Newest found** to see what the latest checks added, whatever its posting date.
Some sites give no date, so those jobs show the day they were found instead. Some
only say "over 30 days ago", and those go at the bottom.

## Changing what you get

Edit `config.yaml`: countries, sites, roles, junior words, words to skip.

- **Too many jobs with no stated level:** set `include_unstated_level: false`.
- **Website only, no alerts:** set `notifications: false`.
- **One city or province:** change `location: Canada`, e.g. to `Toronto, ON`.
- **Internships and co-ops:** these are skipped. Delete those words from
  `exclude_words` and uncomment the internship list to include them.

## Running it on your own computer

    pip install -r requirements.txt
    python job_alerts.py --dry-run

`--dry-run` prints matches without saving. Without it, the page is written to
`site/index.html`, which you can open in a browser.

## If something breaks

- A run turns red when every job site fails, or an alert cannot be sent (it is
  tried again next time). If only some searches failed, the website says so.
  `WARNING` lines in the log give the reason.
- If only the **publish** step fails, check step 2 and that the repository is
  public.
- LinkedIn and some other sites block cloud servers at times. If a site always
  fails on GitHub, run the script on your own computer instead.
- Job sites change often. JobSpy updates are picked up automatically.
- Some sites, LinkedIn included, do not allow scraping in their terms. This
  never logs in as you. Keep it to personal use and do not run it more often.

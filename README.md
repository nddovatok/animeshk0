# Zoom attendance bot

This repository contains a small Playwright-based Zoom web-client attendee,
scheduled through GitHub Actions. The default schedule is Monday–Friday:
the runner starts at **08:55 Europe/Kyiv**, five minutes before the configured
**09:00** meeting, and leaves at **10:30** (90 minutes after the scheduled start).
If a runner starts late, the remaining attendance window is shortened so the
job still ends at the timetable's 10:30 end time. The bot tries
to keep the microphone muted and camera off and verifies those controls
before remaining in the meeting.

## Configure the Zoom meeting

1. Open **Settings → Secrets and variables → Actions** in this repository.
2. Select **New repository secret**.
3. Set the name to \`ZOOM_MEETINGS_JSON\`.
4. Paste the JSON below, replacing the sample Zoom URL and passcode with the
   invitation link for your meeting.

\`\`\`json
{
  "timezone": "Europe/Kyiv",
  "defaults": {
    "display_name": "Artem Syniaiev",
    "duration_min": 90,
    "join_lead_min": 5,
    "join_grace_min": 20,
    "days": ["mon", "tue", "wed", "thu", "fri"]
  },
  "meetings": [
    {
      "name": "Будничная пара",
      "zoom_url": "https://zoom.us/j/1234567890?pwd=REPLACE_ME",
      "start": "09:00"
    }
  ]
}
\`\`\`

Do not commit a real meeting URL, meeting ID, passcode, cookies, or account
credentials. Keep them in the repository secret. The repository includes
\`meetings.example.json\` only as a placeholder template.

The workflow is scheduled at 08:55 Kyiv time with a five-minute join lead.
The 20-minute grace period allows for a delayed GitHub runner start. To start
a meeting manually, open **Actions → Zoom attendance → Run workflow**. Set
\`meeting_name\` to the configured meeting name; use \`force=true\` only when
you intentionally want to bypass its scheduled time window.

## Local validation

\`\`\`bash
python -m pip install -r requirements.txt
python bot.py --validate --config meetings.example.json
python -m unittest discover -s tests -v
\`\`\`

To run locally, set \`ZOOM_MEETINGS_JSON\` to the same JSON and run:

\`\`\`bash
xvfb-run -a python bot.py --run-due
\`\`\`

The bot does not record the meeting or upload screenshots/artifacts. It does
not bypass Zoom SSO or institutional authentication; meetings that require
sign-in will fail rather than attempting to use stored personal credentials.

## GitHub Actions cost and limits

This repository is private. Standard GitHub-hosted runners are **not unlimited
for private repositories**. GitHub Free includes $12 of Actions compute usage
per billing month (roughly 2,000 minutes on a standard Linux runner at the
published rate). A 90-minute session on 20–23 weekdays uses about 1,800–2,070
minutes before dependency installation and runner setup, so this schedule can
exceed the free allowance in some months. If a payment method is enabled,
overage may be billed; without billing enabled, additional Actions usage can
be blocked after the allowance is exhausted. Check **Settings → Billing and
licensing → Budgets and alerts** before enabling unattended runs.

For a private repository, `ubuntu-latest` currently provides 2 vCPUs and
8 GB RAM (not the 4 vCPUs / 16 GB available to standard public-repository
runners). The job has a 100-minute timeout to prevent an individual run from
hanging. This is a per-job safety limit, not a monthly spending cap. Making
the repo public would make standard hosted-runner usage free, but this
repository's visibility has intentionally not been changed.

References:
- [GitHub Actions scheduled workflows](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows)
- [GitHub Actions billing](https://docs.github.com/en/billing/concepts/product-billing/github-actions)
- [GitHub-hosted runner specifications](https://docs.github.com/en/actions/reference/runners/github-hosted-runners)

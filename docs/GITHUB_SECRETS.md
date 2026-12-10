# GitHub Secrets

Configure these on the GitHub repository (Settings → Secrets and variables → Actions). Never put values in workflow YAML.

Use **Repository secrets** (not Environment secrets).

## Required for scraping + persistence

- `SUPABASE_URL`
- `SUPABASE_SERVICE_ROLE_KEY`

## Required for the 08:00 digest (Resend)

- `RESEND_API_KEY` — from https://resend.com/api-keys
- `RESEND_FROM` — verified sender, e.g. `Job Scout <jobs@yourdomain.com>`  
  For a quick test only: `Job Scout <onboarding@resend.dev>` (Resend only delivers that to your Resend account email)
- `DIGEST_TO` — Nina’s inbox address

SMTP / Gmail app passwords are **not** used anymore.

## Optional official APIs

- `USAJOBS_API_KEY`
- `USAJOBS_USER_AGENT`
- `ADZUNA_APP_ID`
- `ADZUNA_APP_KEY`

Adzuna is enabled in `config/sources.yaml` and skips itself when the two Adzuna secrets are missing.
USAJOBS stays disabled until you enable it **and** set its secrets.

## Optional: dashboard application tracking

- `SUPABASE_ANON_KEY` — the Supabase **anon / publishable** key (never the service-role key).
  Without it the dashboard works but has no status / notes bar. See the README, "Application tracking".

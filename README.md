# KSE-100 Results Portal

A website with the latest financial results of every KSE-100 company: consolidated and
unconsolidated revenue, profit and EPS, QoQ and YoY changes, dividends, and key points from
each company's directors' review. Source: PSX Data Portal (dps.psx.com.pk).

**Updates:** every hour from 9 AM to 9 PM Pakistan time on weekdays, plus once each weekend
evening. For an extra update: **Actions** tab → **Update KSE-100 portal** → **Run workflow**.

**How figures are read**
1. The latest quarterly/annual report (text PDF): unconsolidated + consolidated statements and the directors' review.
2. A results announcement newer than the report (usually a scan): read by OCR.
3. Scanned reports: OCR.
4. Every unconsolidated figure is checked against PSX's own published numbers (✓ Verified).
5. If a PDF cannot be read, PSX's standalone quarter is shown instead, so no company is blank.
   Unreadable PDFs are retried on the next runs.

## One-time setup
1. Upload all files in this folder to a new **public** repository (keep the `.github` folder).
2. **Settings → Pages → Build and deployment → Source: GitHub Actions**.
3. **Actions** tab → enable workflows if asked → **Update KSE-100 portal** → **Run workflow**.
   The first run reads ~100 companies and their PDFs (30–60 min).
4. Your portal: `https://<your-username>.github.io/<repository-name>/`

## If PSX blocks GitHub's servers
If the Actions run log says "PSX is not reachable", let your PC do the fetching instead: on your
Windows PC run `pc-sync/Setup PC sync.bat`. It signs in to GitHub, then every hour fetches PSX
data on your PC and publishes it to the same website. Nothing is ever overwritten with an empty
run: if PSX can't be reached, the previous data stays online.

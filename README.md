# AlphaGate — Personal Portfolio & Daily Trade Radar

A $0/month mobile Progressive Web App (PWA) hosted on GitHub Pages that automatically scans the market 3x every weekday via GitHub Actions and deploys fresh scores to your phone.

## 2-Minute Deploy Guide

1. **Create a GitHub repo** (e.g., `alphagate`) and upload all files from this folder (including `.github/workflows/daily-scan.yml`).
2. **Enable GitHub Pages via Actions:** Go to **Settings → Pages → Source** and select **GitHub Actions** (important: do *not* choose "Deploy from a branch" so scheduled scans auto-publish every day).
3. **Run your first live scan:** Open the **Actions** tab → **AlphaGate Daily Scan & Deploy** → click **Run workflow**. In ~60 seconds your live URL appears (`https://<your-username>.github.io/alphagate/`).
4. **1-Tap Phone Install:** Open that URL in Safari (iPhone) or Chrome (Android) → tap **Share → Add to Home Screen**.

## Optional Extras
- **Live intraday quotes:** Open Settings (gear icon) inside the app and paste a free API key from [finnhub.io](https://finnhub.io).
- **Phone push alerts (Score 85+ Clean Dips):** In GitHub **Settings → Secrets and variables → Actions**, add `NTFY_TOPIC` (free ntfy app) or `DISCORD_WEBHOOK`.

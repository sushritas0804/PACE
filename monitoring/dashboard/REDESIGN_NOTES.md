# PACE dashboard UI refresh

The dashboard frontend has been refreshed while retaining the existing FastAPI service, API routes, Prometheus queries, evaluation logic, strategy definitions, and dependency-free SVG chart renderer.

## UI changes

- Reworked the visual system into a dark operations-console theme with a consistent palette, typography, spacing, borders, and responsive layouts.
- Improved sidebar navigation states and the top-level page header.
- Added an overview introduction panel to clarify the dashboard's purpose.
- Refined metric cards, chart panels, legends, tables, status banners, and empty states.
- Added responsive layouts for desktop, tablet, and mobile widths.
- Kept the UI self-contained: no external fonts, CDNs, icon packs, or chart libraries are required.

## Run on Windows

Open PowerShell in `PACE/monitoring/dashboard` and run:

```powershell
.\run_dashboard.ps1 -Install
```

The `-Install` option creates the dashboard virtual environment and installs the two Python requirements. On later runs, use:

```powershell
.\run_dashboard.ps1
```

Then open `http://127.0.0.1:8088` if the browser does not open automatically. Press `Ctrl+C` in PowerShell to stop the server.

The dashboard reads Prometheus at the URL in `config.json` (default `http://localhost:9090`). The existing server's offline/demo behaviour and API contracts are unchanged.

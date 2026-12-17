# xmas.vexoapp.ai: road trip page

A plain-language page for the Dec 27 drive from Whidbey Island to Schweitzer, and home on Dec 30.

- `build.py` (standard library only) pulls Open-Meteo models and ensembles, NWS forecasts and alerts, and WSDOT's public
  pass reports, cameras and road alerts, then writes `site/index.html`.
- `.github/workflows/build.yml` rebuilds every 30 minutes and publishes to the `gh-pages` branch (custom domain xmas.vexoapp.ai).
  It stops scheduling itself on Jan 1, 2027. To stop sooner, disable the workflow.
- Drive times are estimates (see `I90` in build.py), not live routing.

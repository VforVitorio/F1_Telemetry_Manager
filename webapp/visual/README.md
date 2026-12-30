# Telemetry visual regression

The [catalog](shared/catalog.mjs) covers 37 React states on a production build. The Playwright
runner uses pinned Linux Chromium at 1440 × 900 with fixture responses and an isolated Docker
network. The images in [baselines](baselines/) are the reference for pixel comparisons.

All 37 checks require zero pixels above the configured color threshold. For 34 states the
threshold is zero. Only `lab-radio`, `lab-overtake` and `lab-safety` use Playwright's 0.01 color threshold.
Repeated Chromium renders varied by up to three channel levels out of 255 along rounded edges.
The tests compare the whole viewport without masks.

## Verification

The commands run from `webapp/` and require Bun, Node.js and Docker.

```sh
bun install --frozen-lockfile
bun run build
bun run test:visual
```

Verification mounts the baselines read-only and fails if a required image is missing. The existing
webapp CI job runs the same comparison after the build when its path filter matches. On failure it
uploads the available expected, actual and diff PNGs. Traces and other Playwright output stay out of
the upload.

On Linux, Docker can leave root-owned results. A fresh output directory avoids reusing files from
an earlier run. After installing dependencies, the following works in a POSIX shell.

```sh
output_dir="$(mktemp -d "$PWD/node_modules/telemetry-visual.XXXXXX")"
bun run test:visual --output "$output_dir"
```

## Candidate review

Candidate capture is a local operation. After rebuilding, either command writes PNGs to the
`candidates/` subdirectory of its output directory.

```sh
bun run test:visual --capture --output node_modules/visual-candidates-all
bun run test:visual --group strategy --id strategy-decision --output node_modules/visual-candidates-strategy
```

Each capture should use a fresh output directory. Review each changed candidate beside the
existing baseline and check the route, selected controls, visible data and any clipping. A candidate
can replace its matching file in `visual/baselines/` after the visual change has been approved.
The full catalog should pass twice from fresh runs after the reviewed images are copied.

## Historical references

The QA audit records counts for seven groups. The original `SCREENS.md` and `live_*.png` set are
unavailable, so the React IDs and interactions are a reconstruction. The six surviving
[Streamlit landing images](../../docs/migration/streamlit-reference/) support manual comparison of
Home (`/`), Strategy (`/strategy`), Race Analysis (`/race`), Model Lab (`/lab`), Comparison
(`/comparison`) and AI Chat (`/chat`). Home and Dashboard are distinct. These images provide no
historical reference for populated states, exact state mapping or pixel thresholds.

The initial visual review found existing presentation concerns. The sticky context header can
obscure content above a scrolled panel. Chart markers and legends also need manual review for
legibility. The current baselines record those appearances.

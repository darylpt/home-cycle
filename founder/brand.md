# Brand brief — provisional, not cleared

## Decision

Keep **HomeCycle** as the working product name during validation; do not invest in a rename or launch assets yet. The marketing position is unvalidated (0/20 simulated buys before and after the scoped offer), and a public search found an existing Australian HomeCycle recycling service at [homecycle.com.au](https://homecycle.com.au/). That creates a name-confusion risk, not a legal conclusion.

## Name candidates

| Candidate | What it says / sounds like | Risk |
|---|---|---|
| HomeCycle | Existing project name; suggests recurring home routines. | Exact name is already used by an Australian household recycling service; trademark and audience confusion need clearance. |
| LastDone | Directly names the last-completion job; short and easy to say. | `lastdone.com` is registered; wording is generic and likely crowded. |
| HomeTrace | Suggests a record of home tasks. | `hometrace.com` is registered; “trace” can sound like surveillance. |
| HearthLoop | Warm, recurring household routine. | `hearthloop.com` is registered; “hearth” may not fit apartments or roommates. |
| HomeLedger | A record of household activity. | “Ledger” may feel financial or overly formal. |
| CareCycle | Recurring care routines. | Broad and potentially crowded across health and care services. |
| NookLog | Small, friendly household log. | “Nook” is generic; may be confused with other products. |
| TaskTide | Tasks as recurring rhythms. | Less clear that the product is for households. |
| CasaChron | Household timeline; distinctive sound. | “Casa” may imply Spanish-language focus; pronunciation is less obvious. |
| SharedRoutine | Plainly signals household routines. | Descriptive and difficult to distinguish or protect. |

**Shortlist for direct clearance only:** LastDone, HomeTrace, HearthLoop. The `.com` domains for all three are registered in Verisign RDAP: [LastDone](https://rdap.verisign.com/com/v1/domain/lastdone.com), [HomeTrace](https://rdap.verisign.com/com/v1/domain/hometrace.com), [HearthLoop](https://rdap.verisign.com/com/v1/domain/hearthloop.com). Availability of `.ph`, `.app`, and social handles was not checked; registration data is not a trademark clearance.

For each candidate, search the [IPOPHL trademark search](https://branddb.wipo.int/en/IPO-PH/quicksearch) and [IPOPHL online services](https://onlineservices.ipophil.gov.ph/) for exact, partial, phonetic, and similar marks. Relevant Nice classes may include software (Class 9) and software services (Class 42); confirm with IPOPHL or trademark counsel. Web-indexed searching surfaced no exact indexed result for the shortlist, but that is not proof that the marks are clear. A trademark lawyer must confirm risk; nothing is registered by this memo.

## Promise, tagline, and voice

**One-line promise:** HomeCycle keeps the household's last recorded completion date for a recurring care task in one shared place.

The phrase “last recorded” matters: the product cannot verify an unlogged task or guarantee that housework is fairly shared.

**Tagline options:**

1. “Know when it was last recorded.”
2. “One shared record for home care.”
3. “Keep the last-done date in view.”

**Voice:** calm, specific, non-judgmental.

- Do: say “last recorded,” “optional member attribution,” and “estimate.”
- Don’t: claim “fair chores,” “never forget,” “automatically balanced,” or that the history proves who did the work.

**Before:** “Never forget who did the chores again.”

**After:** “See the last recorded completion date for a shared household task.”

## Look and first touchpoints

- **Colors (implemented per `DD-017` — Calm Modern Household Utility, extended per `DD-019` dark mode):** warm bone page canvas `#f5f4ef`, pure paper `#ffffff`, deep desaturated ink `#1d2a25`, calm muted ink `#53625b` (>= 5.06:1 on every surface), deep forest primary `#28634f` / hover and links `#1f4f3f`, restrained forest wash `#ebf3ef`, preserved scheduled amber `#4a3510` / `#7d5a1c` / `#f5eedc`, and danger red `#9b3831` / `#7c2a24` / `#f8ebe9`. Green-tinted canvas/paper, loud mint/lime accents and decorative card accents are retired; every text/UI pair is verified WCAG AA in `households/tests/test_improvements.py` (`TokenContrastAndCssGuardTests`). Optional **Dark** appearance (`/settings/` Appearance → Light / Dark / System, default System, saved per device as `homecycle_theme_v1`) swaps to warm forest-charcoal surfaces — canvas `#121816`, paper `#19211e`, ink `#eceae3` / muted `#a3b2ab`, muted moss-sage green `#55a888` / hover `#6ec0a0`, dark sage wash `#1a2f27`, restrained dark amber `#e4be7a` / `#c49341` / `#2c2315`, terracotta danger `#e28279` / `#ec9b93` / `#331c1a` — with dark `theme-color` `#121816`; no pure black and no purple/lavender palette. The brand-mark SVG uses `--brand-mark-bg`/`--brand-mark-fg` tokens so the glyph stays AA on both forest tiles, and every Light/Dark semantic pair is verified in `TokenContrastAndCssGuardTests`.
- **Type (implemented per `DD-017`, extended by `DD-019`):** self-hosted variable `Instrument Sans` (OFL 1.1, `static/households/fonts/`, `latin` + `latin-ext` WOFF2 with `font-display: swap`, explicit CSP `font-src 'self'`, SW `homecycle-static-v6` precache including `theme.js` and both fonts, `latin` preload only) with system sans-serif fallback. Restrained weights `400`–`650` (`400`/`500` labels and metadata, `550`/`580`/`600` headings and buttons, `650` max for sub-page `h1`), symmetric radii `6px` controls/chips, `10px` surfaces, `999px` true status pills, and tabular numerals for dates, counts and cadence metadata.
- **Logo brief (implemented per `DD-017`, tokenized per `DD-019`, name still provisional):** a compact record/timeline mark with one solid completion dot and a hollow second-member ring on a rounded tile: shared inline SVG in `households/templates/households/_brand.html` using classed token fills/strokes (`.brand-mark-bg`/`.brand-mark-line`/`.brand-mark-dot`/`.brand-mark-ring`; no hardcoded `#ffffff`), matching `static/households/icon.svg` favicon and opaque RGB PNG icons (`icon-192.png`, `icon-512.png`, `icon-512-maskable.png`, `apple-touch-icon.png`) with `#f5f4ef` manifest/theme color. It remains legible at 32px PWA size in light and dark themes and does not imply automatic assignment or a fairness score; no brooms, heart-houses, or chore badges.
- **Target rhythm form (implemented per `DD-020`):** task create/edit keeps the calm left-aligned radio-row pattern (title + one-line description, selected check/border/wash, no tiny help icons or quota options) for Every day / Weekly / Monthly / Every N days / No target interval, with compact weekday chips, a day select, and a number field using the same forest/paper/ink tokens in both light and dark themes and staying unbroken at 200% zoom.
- **First five touchpoints:** landing page (state that the product is an early pilot); first-use task form (show what data is required); completion history (say “recorded,” not verified); private invitation (explain member attribution is optional); support reply (acknowledge missing/stale logs without assigning blame).

No logo, domain, trademark, handle, or public copy should be treated as final before real households validate the position and the name is cleared.

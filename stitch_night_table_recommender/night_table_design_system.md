---
name: "Night Table"
description: "Late-evening dark-mode design system for a Bengaluru AI restaurant recommender inspired by Zomato."
---

## Overview

Night Table is a calm, late-evening dining discovery interface for Bengaluru. It pairs deep charcoal surfaces with warm off-white typography and a restrained Zomato Ember accent, keeping focus on restaurant facts and concise AI explanations rather than promotional banners or decorative chrome.

The aesthetic is **Modern Editorial Dark**: structured 1px borders, soft dark elevation, tabular numerals for ratings and rupee costs, and generous vertical breathing room. No neon purple, no cyan glow, no glassmorphism, and no pure `#000000` black.

## Colors

The palette steps outward from Ink Charcoal (`#121212`) through Graphite (`#1C1C1C`) and Soft Graphite (`#232323`) to Lifted Graphite (`#2A2A2A`) on hover. Borders use Night Line (`#3A3A3A`) and hairline dividers use Dim Line (`#2E2E2E`).

- **Zomato Ember (`#E23744`)**: Reserved for the primary CTA (`Recommend`), active budget pills, keyboard focus rings, and rank badges. Hover steps to Deep Ember (`#C81E32`) and pressed to Ember Ink (`#9E1526`).
- **Text Hierarchy**: Warm White (`#F5F2EE`) for primary headings and restaurant names, Warm Gray (`#B8B0A8`) for body explanations and labels, and Dust (`#8A827A`) for quiet catalog metadata and character counters.
- **Semantic Banners & Chips**: Info and relaxation banners use Amber Night (`#2A2116`) with Muted Gold (`#C9A15B`) borders. Error states use Wine Night (`#2A1616`) with Dusty Rose (`#D97A72`) borders and inline validation text. Rating chips use Leaf Night (`#1B2A1F`) with Soft Green (`#8FCB9B`). Budget chips map Low to Dust, Medium to Muted Gold, and High to Zomato Ember.

```yaml
colors:
  ink-charcoal: "#121212"
  graphite: "#1C1C1C"
  soft-graphite: "#232323"
  lifted-graphite: "#2A2A2A"
  night-line: "#3A3A3A"
  dim-line: "#2E2E2E"
  zomato-ember: "#E23744"
  deep-ember: "#C81E32"
  ember-ink: "#9E1526"
  warm-white: "#F5F2EE"
  warm-gray: "#B8B0A8"
  dust: "#8A827A"
  amber-night: "#2A2116"
  muted-gold: "#C9A15B"
  wine-night: "#2A1616"
  dusty-rose: "#D97A72"
  leaf-night: "#1B2A1F"
  soft-green: "#8FCB9B"
```

## Typography

Night Table uses **Inter** across all roles for crisp legibility at small metadata sizes and calm editorial authority in headings. All headings use sentence case and remain short. Numeric values (ratings, vote counts, rupee costs, and candidate counts) use `tabular-nums`.

```yaml
typography:
  app-title:
    fontFamily: "Inter"
    fontSize: 28px
    fontWeight: 700
    lineHeight: 34px
    letterSpacing: -0.5px
  section-title:
    fontFamily: "Inter"
    fontSize: 18px
    fontWeight: 650
    lineHeight: 24px
    letterSpacing: -0.2px
  body-md:
    fontFamily: "Inter"
    fontSize: 15px
    fontWeight: 400
    lineHeight: 23px
    letterSpacing: 0px
  label-md:
    fontFamily: "Inter"
    fontSize: 13px
    fontWeight: 600
    lineHeight: 18px
    letterSpacing: 0px
  meta-sm:
    fontFamily: "Inter"
    fontSize: 12px
    fontWeight: 500
    lineHeight: 16px
    letterSpacing: 0px
```

## Layout & Spacing

Desktop (`1440px`) uses a full-width `AppHeader`, a centered two-column main container (`max-w-[1180px]`) with a sticky `360px` left `PreferencePanel` and a fluid right `ResultsCanvas`, and a quiet `AppFooter`. At tablet (`768px`) and mobile (`390px`), the layout collapses to a single column with the form on top, full-width cards below, and a sticky `RecommendButton` at the bottom of the form on mobile. All tap targets on mobile meet a minimum `44px` height.

```yaml
spacing:
  xs: 4px
  sm: 8px
  md: 12px
  lg: 16px
  xl: 24px
  2xl: 32px
  3xl: 48px
```

## Elevation & Depth

Hierarchy is established through tonal surface stepping (`#121212` -> `#1C1C1C` -> `#232323` -> `#2A2A2A`) paired with crisp `1px` `Night Line` (`#3A3A3A`) borders and a very soft dark shadow (`0 4px 16px rgba(0, 0, 0, 0.28)`). Never use neon glows, backdrop blur, or inner cards nested inside cards.

## Shapes

Three intentional corner radii structure the interface: `12px` for cards, panels, and banners; `10px` for form inputs, selects, textareas, and primary buttons; and `999px` for budget pills, cuisine suggestion chips, rating chips, and rank badges.

```yaml
rounded:
  card: 12px
  input: 10px
  pill: 999px
  sm: 6px
  md: 10px
  lg: 12px
  full: 999px
```

## Motion & Micro-interaction

Transitions are crisp and understated, limited to `opacity`, `transform`, and color shifts. Hover and focus transitions resolve in `120ms` (`ease-out`). Focus rings use a `2px` Zomato Ember (`#E23744`) outline with a `2px` offset. Loading states use a subtle three-dot pulse on `RecommendButton` and calm static/soft-shimmer skeletons without full-page spinners.

```yaml
motion:
  state-change:
    duration: 120ms
    delay: 0ms
    timingFunction: ease-out
  surface-enter:
    duration: 200ms
    delay: 0ms
    timingFunction: cubic-bezier(0.2, 0, 0, 1)
```

## Voice & Content Strategy

- **Tone**: Calm, direct, and honest about what is catalog data versus AI ranking. Never use hype words or fabricated restaurant details.
- **Capitalisation**: Sentence case everywhere (`Find your next meal`, `Your preferences`, `Top recommendations`).
- **Numeric Honesty**: Ratings, vote counts, and rupee costs come strictly from the catalog. Null ratings render as `No rating`, null costs as `Cost not listed`, and empty cuisines omit the chip row.

## Components

Component implementations live as individual HTML sticker sheet files in
`components/`. Each file contains the canonical, styled HTML components with
`<!-- COMPONENT: name -->` comment markers. Read each file before use.

- **Banner** → `@components/banner.html` — `banner-info`, `banner-with-action`, `banner-dismissible`
- **Button** → `@components/button.html` — `button-primary`, `button-icon`, `button-with-icon`
- **Card** → `@components/card.html` — `card-elevated`, `card-action`, `card-interactive`, `card-interactive-2`
- **Chip** → `@components/chip.html` — `chip-action`, `chip-input`, `chip-with-icon`
- **Input Field** → `@components/input-field.html` — `input-field-text`, `input-field-icon`

## Do's and Don'ts

- **Do** keep labels above form fields and maintain AA contrast on all text.
- **Do** stack `RecommendationCard`s vertically with clear rank order (`1` to `5`).
- **Don't** use neon purple, cyan glow, glassmorphism (`backdrop-blur`), or pure `#000000` black.
- **Don't** add login, profile, cart, booking, delivery tracking, maps, or restaurant photo placeholders.
- **Don't** nest inner cards inside `RecommendationCard`.

# Phase 4.3A — Operations Dashboard UI Design

**Status:** Design specification only (no UI components written yet)  
**Target Route:** `/` (replaces current Phase 4.1/4.2 placeholder inside `<ProtectedRoute requiredPermission="view_metrics">`)  
**Stack:** Existing Next.js 15 App Router, React 19, TypeScript, Tailwind CSS 3, semantic CSS variables from Phase 4.1, and existing `ApiClient` (cookie + `AbortSignal` + error normalization).

---

## 1. Visual Hierarchy & Layout (Top to Bottom)

### A. Top Bar (Page Header Row)
- **Left:** `Operations Dashboard` title + short subtitle noting live traffic only (`is_eval=false` excluded).
- **Right:**
  - Date-range preset selector (`7 days`, `30 days` default, `90 days` max) synchronized cleanly to query params (`from_at`, `to_at`).
  - `Last updated` timestamp (UTC/local relative) + manual **Refresh** button (`Button variant="outline" size="sm"`).

### B. KPI Strip (4 Equal Cards)
1. **Total NDR Cases** (`total_ndrs`) — distinct live NDRs in window.
2. **Open Cases** (`open_cases`) — small breakdown subtitle: `X active AI · Y handoff`.
3. **Verified Recovery Actions** (`verified_recovery_actions`) — clear tooltip/subtitle: *"TMS instruction verified (not doorstep delivery)"*.
4. **Confirmed RTOs** (`confirmed_rtos`) — verified `rto` actions only.

*(Subtle status footer strip showing `UNKNOWN pending review: N` and `Opted out (STOP): M` without cluttering the 4 primary KPI cards.)*

### C. Performance Section (3 Cards)
1. **Verified Recovery Action Rate (terminal cases)** — percentage (`63.0%` or `—` when denominator is `0`) + explicit `numerator / denominator eligible terminal` sub-label + tooltip clarifying it measures verified TMS recovery instructions among terminal conversation cases (`RESOLVED`, `RTO_CONFIRMED`, `OPTED_OUT`, `NO_REPLY`, `CLOSED`), not physical delivery recovery.
2. **Reattempt Action Success Rate** — percentage (or `—`) + explicit `numerator / denominator completed (excl. UNKNOWN)`.
3. **Median Chat Resolution Time** — `XX.X min` (or `—`) + subtle note (`avg XX.X min · chat-to-action duration`).

*(Compact disclosure row below explaining unmeasured physical doorstep delivery metrics and dispatch-initiation semantics honestly — `avg_time_to_dispatch_initiation_minutes` measures dispatch initiation, not WhatsApp delivery receipt.)*

### D. Analytics Section (2×2 Grid on Desktop)
1. **NDR Volume Trend** (`GET /api/v1/metrics/trends`) — clean **grouped** (never stacked!) daily or weekly bar chart showing `Total NDRs`, `Verified Recovery Actions`, and `Confirmed RTOs` side by side. **Rationale:** a single NDR can have more than one action type during its lifecycle, so outcome series are not mutually exclusive and must never be summed visually as stacked bars. Granularity toggle (`Day` / `Week`).
2. **NDR Reason Distribution** (`by_reason`) — horizontal proportional bars with count + percentage.
3. **Language Distribution** (`by_language`) — horizontal bars including explicit `unknown` bucket.
4. **Conversation & Action Outcome Breakdown** (`by_conversation_state` / `by_action_outcome`) — tabbed or split compact list with semantic `Badge` colors; explicit honest note that physical TMS shipment status is not yet synced.

### E. Recent Operational Activity (`GET /api/v1/metrics/activity`)
- Filter pills: `All`, `NDR`, `Actions`, `Handoff`, `Opt-out`, `Operator`.
- Clean compact table/list columns: **Time**, **Category** (`Badge`), **Event**, **Reference** (safe `AWB` or short `conversation_id` — no PII!), **Actor**.
- Pagination bar (`Previous` / `Page X of Y` / `Next`).

---

## 2. Responsive Breakpoints
| Viewport | Layout |
| --- | --- |
| **Desktop (`>= 1024px`)** | Sidebar (`w-60` / `w-16` collapsed), KPI strip 4 cols, Performance 3 cols, Analytics 2×2 grid, full table for Activity. |
| **Tablet (`768px–1023px`)** | Sidebar collapsible, KPI strip 2×2 grid, Performance 3 cols (wraps to 2+1 if tight), Analytics 1–2 cols, horizontal scroll-safe Activity table. |
| **Mobile (`< 768px`)** | Slide-over drawer sidebar, stacked single-column cards, date selector wraps cleanly, Activity renders stacked compact card rows. |

---

## 3. States & Error Handling
- **Initial Loading:** Render structured `Skeleton` placeholders matching each section's exact footprint (zero layout jump!).
- **Empty Period (`total_ndrs === 0`):** Clean `EmptyState` inside Trends/Breakdown/Activity and `—` (not `0%`!) on nullable rate cards.
- **Partial Section Error:** Each endpoint fetches independently in parallel (`Promise.allSettled` with shared `AbortController`), so one failing endpoint displays an inline retry banner without blanking the entire dashboard.
- **`401` Session Expiry:** Handled automatically by existing `ApiClient` → `AuthProvider` → clean redirect to `/login`.
- **`403` Forbidden:** Renders existing `ProtectedRoute` `Access denied` `EmptyState`.
- **Charting Dependency Decision (for Phase 4.3B approval):** Prefer **zero-dependency accessible SVG/HTML grouped bar charts** (matching our minimal Tailwind design system and avoiding bundle bloat) unless rich interactive hover tooltips justify adding `recharts` (~45 kB gzipped).

## 3A. Independent Review Corrections Recorded (Phase 4.3A v2)
- Trend chart changed strictly to **grouped bars** (never stacked) because NDR lifecycle outcome series are not mutually exclusive.
- Performance card label standardized to **Verified Recovery Action Rate (terminal cases)** with `eligible terminal` cohort sub-label (matching corrected denominator) and honest dispatch-initiation disclosure.

---

## 4. Planned Frontend File Layout (Phase 4.3B)
```text
frontend/src/
├── types/metrics.ts                     # DTO types matching Phase 4.3A API contracts
├── lib/api/metrics.ts                   # Typed callers for /metrics/{overview,performance,trends,breakdown,activity}
└── components/dashboard/
    ├── dashboard-view.tsx               # Parallel fetch, AbortController, range state, refresh
    ├── kpi-strip.tsx
    ├── performance-cards.tsx
    ├── trend-chart.tsx
    ├── breakdown-panels.tsx
    └── activity-feed.tsx
```

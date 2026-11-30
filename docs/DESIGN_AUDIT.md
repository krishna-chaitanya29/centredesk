# CentreDesk product-design audit — 2026-11-30

Scope: the updated `/Users/krishnachaitanya/Desktop/centredesk-v2` checkout. Reviewed the rendered owner navigation on port 8001 and all workspace, finance, platform, public, authentication and error templates before changing shared styles. Public payment and finance detail pages were also checked in the browser; signed-in platform pages were template-reviewed because the supplied operator credentials were rejected by this v2 database. UI/UX Pro Max was the only design skill used. Linear's compact list options, Stripe's payment hierarchy and Vercel's predictable dashboard navigation informed the review; CentreDesk's current blue palette, font, route structure and server-rendered controls remain.

| Surface | Finding | Action in this pass |
| --- | --- | --- |
| Overview | Repeated bordered blocks; empty upcoming schedule gave no direct action | Kept its compact metric strip and added a permission-aware scheduling action; flattened the finance strip |
| People and activity log | Dense tables are appropriate, but need consistent scan lines and tap targets | Refined shared row, heading and action treatments |
| Batches | Each batch had a full card, making a roster feel like marketing tiles | Grouped batches into one list with row dividers |
| Schedule | Existing table communicates date, teachers and room well | Kept structure; applied shared table density |
| Attendance and history | Existing roster display choices are task-specific and should remain | Kept controls and layouts; shared focus/typography rules apply |
| Fees and batch fees | Financial amounts competed equally; batch cards repeated borders | Added collected/outstanding emphasis and a batch summary list; preserved batch detail tables |
| Student fee account and invoice | Payment history used one panel per bill; financial actions are crucial | Converted bill history to divided rows; kept collection actions and payment logic |
| Gateway and payment share | Setup and QR tasks benefit from contained forms | Retained panels and their existing help text |
| WhatsApp, team, subscription | Forms and plan choices need clear contained regions | Retained functional sections, using shared typography, border and button refinements |
| Public payment, fee profile, online status and receipt | Different access and print contexts | Kept workflows and privacy boundaries; shared control styles apply |
| Platform console and institute detail | Operator tables and forms are data heavy | Kept structure and applied shared table and action refinements |
| Home, login, password, policy and error pages | Short standalone tasks, so a single contained region is appropriate | Kept the simple layout and shared type/focus rules |

## What still needs design work

- Large ledgers and people lists have no pagination or column customization. This is a product feature requiring view and query changes, outside this visual-only pass.
- The six-column People table scrolls within its table wrapper on a 390px phone. A future mobile record view could surface name, code and status first, with contact and batch details in an expanded row. Keep the full desktop table for scanning.
- The fees header has four actions at desktop size and wraps on narrow screens. A tested responsive action menu could reduce that load in a later interaction pass.
- Attendance history, subscription and platform institute detail need dedicated content hierarchy reviews with representative data and role-specific scenarios.
- Accessibility, browser and performance testing beyond the local preview remain open. Preserve visible focus, status text alongside color, 44px primary touch targets and reduced-motion support in future changes.

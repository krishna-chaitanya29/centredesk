# CentreDesk product-design audit — 2026-11-30

## Platform operator follow-up — 2026-12-01

At phone width, provisioning and password reset forms previously appeared before institute records, and the standalone header clipped account actions. The operator landing now leads with four task links and an institute summary list, with the existing actions below. The public-page manager uses a compact list of default/customized states and direct edit/live-page links. Its editor keeps the content form and publication guidance distinct. Institute detail keeps desktop tables and switches team/activity sections to phone lists with accessible actions. The signed-in standalone header uses an account menu on phones. Representative 390px and 1280px screens were inspected in light/dark mode; no document-level overflow was measured on checked routes.

## Semantic color follow-up — 2026-12-01

The user observed that several boxes still used one text treatment. A rendered pass found the gap most clearly in subscription plans, team access, attendance controls and finance summaries. Existing blue/violet navigation and semantic success/warning/error tokens now carry through to the content: headings identify a task, names and key figures stand out, and statuses/amounts use green, amber or rose where relevant. Scoped panel classes distinguish setup contexts without changing forms or data. Dark and light phone captures of representative pages showed readable differentiation; a full device and assistive-technology audit remains open.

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
- The six-column People table and Schedule table now switch to expandable lists below 900px. Full desktop tables remain available above that width.
- Fees actions now sit below the heading at tablet widths. A future task could add a grouped action menu if usage shows the current set is too dense.
- Attendance history, subscription and platform institute detail need dedicated content hierarchy reviews with representative data and role-specific scenarios.
- Accessibility, browser and performance testing beyond the local preview remain open. Preserve visible focus, status text alongside color, 44px primary touch targets and reduced-motion support in future changes.

## Follow-up audit — 2026-12-01

Visited all 11 owner navigation destinations in the current `centredesk-v2` preview, plus add-person, edit-batch, student fee account, invoice, gateway, share page and the public payment page. Checked representative screens at 390px, 768px and desktop width. The current v2 server is on port 8002; port 8001 was an older process and is not evidence for this pass. Used only UI/UX Pro Max.

- People and Schedule lost key columns on phones. Both now present a single divided list, with details/actions in expandable rows; desktop keeps data tables.
- The Fees heading shrank dramatically at 768px due to its right-aligned actions. Actions now move below the full-width heading by 1100px.
- Choice lists looked like ordinary text fields because a more specific form label rule overrode their flex layout. Higher-specificity rows now align text and checkbox, with 44px touch height. WhatsApp's enabled checkbox also aligns with its label.
- Public fee pages showed the signed-in owner's account links in the family header. They now show a family portal context instead; small screens keep a single-row header.
- Dark mode uses the existing CentreDesk palette relationships with legible semantic status colors and a saved browser choice. Remaining release work: manual accessibility review with assistive technology, real-device testing, and larger record/ledger performance tests.

## Reference review and identity pass — 2026-12-01

Reviewed Grindgram's public home, career-track catalogue and track detail, article catalogue and detail, assessment landing pages, about, contact and policy pages, plus phone layouts. Its useful cues for CentreDesk were dark navigation, strong blue/violet emphasis, clear hierarchy and generous separation between navigation and work content. Its streaks, leaderboards, mascot and marketing cards serve learning and acquisition rather than a receptionist's daily operations, so they were not copied.

The shared shell now uses a dark navigation frame in both appearance modes. The overview has a contained hero; other pages use a small heading marker and retain compact, readable work surfaces. Primary actions share one gradient treatment with a restrained hover response, while data tables, lists and financial totals remain task focused. No backend service, permission or payment logic changed. The phone review covered all owner destinations, add-person and invoice forms, gateway setup, share page, and the public payment entry; desktop review covered overview and fees in both themes. No horizontal overflow was observed at 390px on those routes. Human accessibility and real-device checks remain open.

## Browser-comment follow-up — 2026-12-01

The People phone row now carries the assigned batch outside its disclosure, alongside the name, code, type and colored Active badge. Schedule rows give course, date and time/room distinct treatments. Attendance's filter region and saved-view controls have clearer grouping. Fee-batch rows have visible separators and an accent edge with hover/focus feedback. The invoice ledger uses a separate phone list showing student, code, invoice, status, balance, due date and action, with total/paid/period in an optional breakdown; desktop keeps the table with student first. Shared border tokens were strengthened in both themes rather than wrapping every row in another card. Edit batch exposes a guarded Delete batch section only for the appropriate role.

## Batch fees and loading follow-up — 2026-12-01

On narrow screens, the batch student fee table now shows Student, Status, Actions as its three visible columns. Fee plan, billed, paid and pending figures sit inside the student column; desktop retains all seven columns. The dashboard fee overview uses green, amber and rose as supporting signals for collected, outstanding and overdue values, with labels and amounts still supplying the meaning. Navigation icons have section-specific accents throughout institute pages. Live search surfaces show a delayed, accessible progress status and preserve the current result layout while waiting. A 390px check found no document-level horizontal overflow.

## Shared text hierarchy follow-up — 2026-12-01

The owner pages used similar neutral text for section titles, form labels, table headings and contextual details. Shared semantic text tokens now give these levels distinct emphasis without coloring every paragraph or changing the existing CentreDesk palette. Attendance's date and incomplete-review count are separately emphasized; the count still says what needs review. New light/dark token pairs exceed 4.5:1 against their relevant surfaces by calculation. Browser inspection at 596px covered Attendance, People, Fees, WhatsApp, Subscription, Batches, Schedule and Team; no document-width overflow was observed on those pages.

## Batches card boundary — 2026-12-01

The Batches page previously inherited the shared divided-list treatment, which made separate batches read like one long panel. It now uses independently bordered, spaced records: one column on phones and a two-column grid when space permits. Teachers, enrolled students, fee status and attendance history have small colored SVG cues with visible text labels. Active and teacher attendance states use semantic badges with words. The existing disclosure controls, links, data and permissions remain in place.

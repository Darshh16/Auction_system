# PRD analysis and implementation map

## Product intent

The PRD describes three distinct interfaces backed by one authoritative auction ledger:

1. **Admin / Auction Master** owns configuration and live state.
2. **Player portal** collects verified profiles for review; registration is not automatic auction eligibility.
3. **Projector** is a tokenized, read-only view that reflects the same state without exposing contact details.

The central risk is not screen count; it is financial/state consistency during a fast, manually observed live event. Therefore bid acceptance and sale confirmation are server decisions, team purse is not decremented for a bid, sales are transactional, and browser state is always re-fetchable from the database.

## Traceability

| PRD area | Implementation |
| --- | --- |
| Auction configuration | `Auction`, create wizard, settings page, draft/registration/ready/live/paused/completed transitions |
| Flexible team count | Team records are per auction; scoreboards and bid controls render from the database, not fixed team slots |
| Common purse and independent balances | Purse copied at team creation; confirmed-sale transaction updates the winning team; reports reconcile from sales |
| Verified registration | Public mobile flow, India-number normalization, OTP challenge, expiry, one-time use, attempt limits and phone/IP-hour caps |
| Player approval | Registration is Pending until staff approves it; rejected profiles cannot enter the pool |
| Manual categories | Auction-scoped categories, color, ordering and active state; player category assigned by staff while adding/editing the auction lot |
| Explicit auction pool | A registration is not eligible until an `AuctionLot` is created for that auction |
| Manual selection | Server-side console search, category filter and paginated pool; explicit Bring to block; no automatic next-player selection |
| Operator list scale | Player review, audit, sold-player reports and team bid history are paginated rather than silently capped |
| Fixed-increment bidding | First bid equals attempt base price; later amount is prior active bid + fixed increment |
| Bid integrity | Database transaction, auction/state row lock on supporting databases, server validation, expected version, unique idempotency UUID, immutable bid row plus reversal metadata |
| Sold workflow | Sale record, allocation, purse deduction, attempt/lot outcome and audit event committed atomically |
| Unsold / re-auction | Unsold attempt retains round history; lot returns to Available; a later numbered round is required before re-selection |
| Pause/resume | Bid/sale controls reject while paused; timer freezes at remaining seconds; resume leaves timer stopped until manually started |
| Timer | Operator start/pause/reset/stop; synchronized countdown; zero is visual only |
| Projector display | Separate token URL and public serializer; Channels WebSocket invalidation and authoritative re-fetch; reconnect + fallback poll |
| Team history | Persisted sales and bid records, purchases, squad count, total spent and remaining balance |
| Reports | CSV exports and print-to-PDF layout for squad, purse, sales, unsold, registration and bid data |
| Corrections | Reversed bids stay in bid history. Latest safe sale reversal restores purse and lot, requires a reason, and logs actor/time |
| Security | Django session authentication, staff-protected operator views/APIs, CSRF on browser mutations, hash-backed/dev-only OTP, image size/type validation, tokenized display, no public player/captain contact details or admin notes |
| Multi-auction foundation | Auction-scoped teams/categories/registrations/lots/rounds/sales; global verified player profile can have registrations in separate auctions |

## Domain model decisions

### Separate registration, profile, pool lot and attempt

The PRD separates player identity from auction eligibility. The implementation keeps these concerns distinct:

- `PlayerProfile`: global verified identity and cricket details.
- `PlayerRegistration`: one registration/review state per auction.
- `AuctionLot`: explicit inclusion in one auction's eligible pool, with its category and default/overridden base price.
- `AuctionAttempt`: one player's appearance in one numbered round; snapshots base price and category label so later edits do not rewrite prior attempt history.
- `Bid`: append-only accepted bid rows, with reversal metadata rather than deletion.
- `PlayerSale`: confirmed or reversed allocation.

This avoids treating “submitted a form,” “approved,” “added to pool,” “currently on the block” and “sold” as the same state.

### Integer rupees

V1 uses integer whole-rupee units everywhere. Forms accept integer rupees and the database uses integer fields; no floating-point purse math is performed. If the league later requires paise, migrate consistently rather than mixing units.

### Multi-auction player uniqueness

The profile mobile is unique globally, while registration is unique per auction/profile. This is an explicit initial policy. If the society needs family members to share a mobile number or players to maintain different profiles by season, introduce a separate `PlayerAccount`/verification identity layer rather than removing database uniqueness ad hoc.

## Ambiguities resolved conservatively

1. **Unsold after an accepted bid:** an active accepted bid cannot be abandoned with Unsold. The operator must sell to the leader or reverse the latest eligible bid with a reason. This protects the paddle/financial trail.
2. **Re-auction timing:** a player marked Unsold in round N cannot be selected again in round N. The operator must open a later numbered round; selection remains manual.
3. **Return to pool:** only a Selected player for whom bidding has not begun and no bid has ever been accepted can be returned silently. Bid history requires the audited correction action instead.
4. **Sale reversal:** only the latest safe confirmed sale is reversible; a current player, later attempt or later confirmed sale blocks reversal. This implements the PRD's “dependent actions must first be reversed” requirement with a deliberately narrow v1 policy.
5. **Timer behavior during pause:** the timer stops and keeps its remaining seconds; resume does not silently restart it.
6. **OTP provider:** local development uses console OTP and returns it only when DEBUG is true. Production is gated to Twilio Verify credentials. India delivery and DLT/provider approval must be tested by the league.
7. **PDF export:** printable HTML is provided; operators use browser Print → Save as PDF. CSV is a direct server-generated export.
8. **Initial role model:** `is_staff` is the operator capability in v1, matching the PRD's allowance for the Administrator and Auction Master to be one account. Captains remain physical-paddle users without logins.
9. **Squad-limit overrides:** v1 keeps the auction's squad limit common to all teams; per-team overrides are intentionally not enabled in the UI. Changing the auction default before Live propagates to every team.

## Live operation and consistency

- The client passes the current state version; stale mutations are rejected and cause a refresh rather than silently applying an out-of-date paddle click.
- The bid request includes a UUID idempotency key. A network retry with the same key returns the existing accepted bid.
- The service locks the auction/state and relevant team/lot rows with `select_for_update`. PostgreSQL provides the intended row-lock behavior; SQLite is for local single-operator development.
- A sale writes the sale, purse update, lot/attempt outcome and audit row in a single transaction.
- The Channels event carries a version invalidation, not private profile data. Each display re-fetches the safe snapshot, including after reconnect. Production uses Redis; the in-memory layer is limited to a single local process.

## Acceptance checklist for a rehearsal

- [ ] Create a fresh auction, add 6 teams, and verify each starts at the same purse.
- [ ] Open registration; request, verify and consume one development OTP; submit a profile.
- [ ] Verify an unapproved registration cannot enter the pool; approve, assign category and price, then add it.
- [ ] Mark Ready and start a mock auction with several teams.
- [ ] Verify bids are base, base + increment, etc.; leading team cannot bid again; no purse changes before sale.
- [ ] Attempt low-purse and full-squad bids; confirm the server rejects each one.
- [ ] Sell a player; reconcile purse, squad and sale report to the exact price.
- [ ] Mark a no-bid player Unsold; verify same-round selection is blocked and a later round permits re-auction.
- [ ] Pause while a player is on the block; attempt a bid; verify rejection; resume and confirm state is preserved.
- [ ] Start/expire/reset the manual timer; confirm expiry does not change sale state.
- [ ] Undo a bid and reverse the latest eligible sale; confirm original audit rows remain and balances reconcile.
- [ ] Refresh admin/projector browsers and disconnect/reconnect the projector; verify persisted state returns without exposing mobiles.
- [ ] Export all CSVs, print/save the report as PDF and reconcile every team purse before/after.

## Operational risks retained from the PRD

- Venue internet or host outage requires a rehearsed manual fallback.
- SMS delivery and India-specific provider compliance are external dependencies.
- Production images need durable object storage; local filesystem media is not a persistent hosted-media solution.
- Production database backups/restore and live WebSocket behavior must be rehearsed on the chosen host.
- The current code does not implement player trading, payments, captain digital bidding, automated selection or camera-based paddle recognition, consistent with the PRD non-goals.

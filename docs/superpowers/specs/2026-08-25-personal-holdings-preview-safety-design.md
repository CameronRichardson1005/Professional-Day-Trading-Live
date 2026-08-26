# Personal Holdings and Unfunded Preview Safety Design

## Goal

Keep personal Webull holdings outside the bot's managed-exposure budget while preventing the bot from trading those symbols, and keep useful strategy previews visible when the cash account cannot currently fund an order.

## Account classification

- `WEBULL_PERSONAL_HOLDING_SYMBOLS` is a comma-separated environment setting.
- Symbols are normalized to uppercase and must contain only letters, numbers, dots, and hyphens.
- The production setting will be `BBAI,OPEN,COIN` after the feature is merged.
- Positions and open buy orders in protected symbols are reported separately as personal exposure.
- Any unprotected broker position remains bot-managed exposure. This fail-closed default prevents an unknown position from being silently ignored.
- The account snapshot exposes protected symbols so every later safety check uses the same classification.

## Capital policy

- The live-order ceiling is dynamic: current bot-managed exposure plus 90% of conservative available cash.
- Conservative cash is the smaller of settled/available cash and buying power when buying power is present.
- Personal position value does not consume the bot ceiling.
- Personal holdings still affect real broker liquidity through Webull's available-cash value.
- Daily preview reservations and bot-managed open buys continue to reduce remaining capacity.
- Fixed dollar caps remain as legacy configuration during this change, but approval and preview paths use the dynamic ceiling.

## Protected-symbol rule

- A proposal for a protected personal symbol is rejected with `PERSONAL_HOLDING_SYMBOL`.
- This applies before approval creation, during final safety rechecks, and during preview preparation.
- Protected-symbol results remain visible but cannot be persisted as ready proposals, approved, or submitted.

## Unfunded previews

- An INVEST signal that cannot buy one whole share from verified cash produces `PREVIEW UNFUNDED` instead of disappearing or becoming a generic failure.
- The record is a local one-share informational preview. It does not call Webull's broker-preview endpoint.
- It includes entry, target(s), quantity, estimated position value, available cash, and additional cash required.
- It is marked `submitted=False`, `safetyAllowed=False`, `orderable=False`, and `brokerPreviewRequested=False`.
- It is never saved in the ready-preview approval store, never creates a capital reservation, never produces a ready notification, and cannot enter paper or real approval workflows.
- Account lookup failures, invalid account types, and malformed strategy data remain hard failures rather than informational previews.

## Operator surfaces

- The read-only account diagnostic shows bot-managed exposure, personal exposure, broker total exposure, protected symbols, the dynamic 90% ceiling, and remaining bot allowance.
- Console output, the Trade Previews sheet, and dashboard exports distinguish `PREVIEW UNFUNDED` from `PREVIEW READY` and `PREVIEW FAILED`.
- Unfunded rows use amber status formatting.

## Safety invariants

- Real Webull submission remains disabled.
- The kill switch remains active.
- Cash-account-only, long-only, and manual-approval requirements remain unchanged.
- Account identifiers and credentials are never persisted or displayed.
- Personal positions and orders are never sold, cancelled, modified, or submitted against.

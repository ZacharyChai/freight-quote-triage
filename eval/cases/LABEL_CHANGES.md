# Label corrections

Labels were fixed before the first run. Where a later run showed a label to be
wrong, the label is corrected here and the change is recorded, with the reason.
Corrections are made on classification grounds, never because a change improves
a score. Every result file states which label revision it was scored against.

## Revision 2 - 2026-09-08, after the v1 run on `gemini-3.5-flash-lite`

Seven `hs_code_guess` mismatches were reviewed. In one (`c004`) the label was
simply wrong. In the other six the commodity description supports two
headings, so the label now accepts either.

| Case | Commodity | Was | Now | Reason |
|---|---|---|---|---|
| `c004` | Wooden dining chairs | `9403` | `9401` | **Label error.** HS 9401 is *Seats*; 9403 is *Other furniture*. A dining chair is a seat. |
| `c015` | Steel fittings | `7326` | `["7326","7307"]` | 7307 is *Tube or pipe fittings, of iron or steel*. The message says "fittings" without saying whether they are pipe fittings, so both headings are defensible. |
| `c044` | Steel fittings | `7326` | `["7326","7307"]` | Same commodity wording as `c015`. |
| `c018` | Plastic fittings | `3926` | `["3926","3917"]` | 3917 covers *fittings for plastic tubes and pipes*. Same ambiguity as the steel case. |
| `c019` | Sports footwear | `6403` | `["6403","6404"]` | 6403 is leather uppers, 6404 textile uppers. The message never states the upper material, so the heading is genuinely undecidable from the text. |
| `c039` | Electrical apparatus | `8536` | `["8536","8537"]` | 8537 is *boards and panels*; "electrical apparatus" alone does not distinguish. |
| `c072` | Electrical switching apparatus | `8536` | `["8536","8535"]` | 8535 is switching apparatus above 1000V, 8536 at or below. The message gives no voltage. |

Six of these are now multi-heading labels rather than corrections to a
different single heading. That is a statement about the source text: a
commodity description that does not determine an HS heading should not be
scored as though it does. The three cases already tagged `hs_straddle` in
revision 1 (`c053`, `c054`, `c055`) used the same convention from the start.

**Not changed:** `c069`, `c070`, `c071` remain labelled `escalate`. No rule
catches multi-shipment messages or self-contradicting weights, so they are
expected failures and stay in the set as such.

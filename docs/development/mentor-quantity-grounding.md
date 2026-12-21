# Case Mentor quantity grounding

Production acceptance of the saved workshop strategy exposed a separate dialogue
defect: Mentor restored the correct business/audience/city, then proposed an
unsupported `4–8` participant test population. The old structured response schema
checked shape but not numeric authority. Its instructions prohibited fabricated
financial results while allowing hypothetical allocation and omitting sample sizes.

New answers use qualitative advice by default. Sample sizes, durations, capacity,
thresholds, prices and budget splits cannot be invented even as examples. Supplied
product and fulfillment conditions must remain; an unspecified lesson does not
establish a one-off format. This instruction is guidance, not a semantic proof.

After parsing and before persisting an answer, the service checks each line in
paragraphs and unknowns with the existing finite RU/EN quantity detector. A line
with a quantity must occur verbatim and contiguously in an authorized field of the
actual bounded provider packet: supplied `inputs`, current/prior user questions,
user report notes/metrics, or server `feedback.analysis` JSON. Generated strategy,
prior assistant replies, run identifiers and window metadata grant no authority.
Hypothetical numeric allocations previously permitted by instructions are now
restricted to qualitative discussion; deterministic calculations can be quoted.
This intentionally rejects numeric paraphrases and newly calculated allocations.
The existing saved-case application boundary imports the shared detector and
passes it to the pure grounding helper. The helper does not depend on module
execution; the existing architecture dependency test remains unchanged.

List indices (`1.` or `1)` plus whitespace) and exact already-supplied ASCII
underscore-namespaced identifiers are ignored only for quantity detection.
Unknown IDs and tokens such as `6weeks` or `sample4to8` cannot bypass the check.
The original emitted line, after a structural prefix, is used for source matching.
No output is filtered, repaired, normalized or silently regenerated.

Before a new provider request, the same boundary checks full saved prior AI
answers. An answer that fails is omitted in its entirety from the provider-only
dialogue projection, with explicit omission/reason metadata and a history notice.
Its user question remains. The original answer is preserved and still displayed
in owner-scoped history/replay; no artifact is changed or deleted. This prevents
unsupported historical advice from repeatedly poisoning restored business facts.
Grounded prior answers retain the existing packet shape and bounded text window.
Historical validation recognizes the exact server-owned unknown-label prefix,
so a valid quoted unknown survives persistence/restoration. This exception is
validation-only for saved answers and does not authorize unsupported generated text.

A rejected generation follows the existing safe provider-error path: the durable
claim becomes unknown, no answer is saved/displayed, same-key replay after service
recreation cannot call the provider again. Public DTOs, deterministic explanations,
old saved answers, graph artifacts and PostgreSQL transaction ownership remain.
No migration or feature flag is required.

The check establishes literal quantity support, not semantic entailment. An excerpt
can omit a source qualification; user questions/reports remain unverified data.
The shared detector does not cover all compound words, languages or meanings.
A Mentor-specific finite rule also checks the RU adjective families разовый,
одноразовый, единоразовый, однократный and English one-off/one-time. Live checking
found reuse of an unsupported one-off lesson description from prior AI advice;
these operational counts now require the same literal source boundary. This is
not a general compound-word or fulfillment-condition parser. Prompt preservation and actual manual quality
review remain necessary. The service does not retroactively certify old answers.

Tests reproduce unsupported population, spelled counts and hypothetical spend
acceptance on the former implementation, then verify rejection before persistence.
They cover source exclusions, exact input/report/arithmetic excerpts, unknowns,
structural markers/IDs, no token-only number laundering, and real PostgreSQL
unknown/replay behavior without actual provider calls.

## Structured grounding rollout

Set COPILOT_MENTOR_STRUCTURED_GROUNDING_ENABLED=true on the API process to
qualify the structured follow-up contract. Production defaults to structured grounding when the flag is absent.
An explicit false still selects the legacy contract. Other environments
default to false, so staging qualification must explicitly select true. The graph
worker, stored plans, public MentorAnswer, and stored Mentor artifacts use the
same contracts in either mode. Restart the API with the flag disabled to roll
back generation. Saved answers still reopen without a provider call.

Under the flag, the owner-scoped Mentor claim builds a catalog from complete
authenticated request or brand values in the stored strategy plan, bounded user
turns, and full user feedback. Generated strategy text, assistant turns, partial
reports and interpreter-selected excerpts do not provide numeric evidence.
Report calculations use the existing deterministic analysis and retain their
input report. A selected record appears as an attributed report or quotation.
The server does not turn a quoted question, forecast, or historical observation
into a new current fact. The provider can supply separate qualitative blocks.
Every quantitative evidence block has a server-issued ID, has no provider prose,
and renders with its full source context. The same durable claim protects generation, including an unknown outcome.

For recognized quantitative lookups the server resolves required evidence
against complete authorized records before applying the 24-entry provider limit.
Complete factual lookups are rendered and saved directly. For mixed requests
that also need a recommendation, the server identifies the required records
in the input and supplies them independently of the qualitative provider
blocks. The schema requires a null evidence ID in those qualitative blocks. Reports
retain their attribution, period, units, limits and conditions. When matching
reports disagree, the answer shows the competing reports and asks which applies.
Table and list requests use server-owned formatting. If a length or shape
restriction cannot accommodate the full source, the answer explains the conflict.

A completed provider response with an invalid qualitative block can be regenerated
once for a qualitative follow-up or a request with server-owned coverage. Both
attempts share the original claim and timeout. Recovery omits numerical values
from the model context and keeps the original authorized records for rendering.
Required evidence is rendered
after a successful recovery as well.
Timeouts, uncertain POST outcomes, invalid schemas and unbound evidence do not
enter this recovery path. Only an independently validated response is saved.

The resolver covers explicitly recognizable metric and scope wording. It cannot
infer arbitrary semantic equivalences, resolve unconstrained references, or
certify free-form entailment. Complete reports over the 1,600-character limit and
truncated feedback stay outside the catalog. Before production GO, qualify
semantic usefulness and the full numeric control set on the release pair.

## Interrupted saves and rejected content (UAT-BUG-015)

An answer rejected by grounding has a terminal rejected execution receipt.
The existing Telegram 503 execution_invalid error distinguishes this from
transport uncertainty. Older unknown claims remain terminal without replay.
No rejected prose is persisted. The project discussion row uses its existing
unknown state when there is no publishable reply. The companion artifact
distinguishes rejection from uncertainty for the same key.

A redelivered private project update can restore a committed Mentor answer
after a missed discussion write. The source, owner, active binding, version,
request key and exact question must match. Recovery reads only the stored
answer and does not issue a generation claim. Older processes already refuse
to retry any execution state other than executing. No schema migration.

## Channel and resource limits in strategy follow-ups

A complete, explicit closed list of recognized promotion channels is an optional
request fact on the existing CMO and Creator nodes. The structured Mentor reads
that fact and the bounded CMO resource report from the saved plan. Neither grants
authority for free-form numerical claims. Recovery keeps the channel list and
redacts resource quantities. Existing plans without the fact remain readable.
No new model call, plan schema version or database migration is needed for this
check.

A later explicit list from the user in the current dialogue window replaces the
original list. A question about a different channel or an assistant suggestion
does not expand it. Direct positive actions on an excluded named channel are
rejected before publishing. The finite Russian-language grammar covers common
imperatives and aliases. Implicit recommendations, unsupported aliases, and
partial changes still require semantic evaluation. Conflicting or unrecognized
lists do not create an inferred closed set.

A request for the formula for conversion goes to the explanatory path. The
instructions ask for the numerator and denominator from a common cohort and
period, the share as a percentage and the undefined rate for an empty cohort.
A lookup of a reported conversion continues to use complete source evidence.

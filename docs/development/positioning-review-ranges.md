# POSITIONING independent review: scoped_verdicts.v6

The immutable canonical draft remains server-owned. The verifier receives
closed server span IDs for each output. Their text and internal token ranges are
formed by the server; the auditor never counts inclusive/exclusive boundaries.
It never reproduces the draft or source quotes. A hash binds the report to the
exact draft, citations, evidence and contract version. No Unicode normalization
or UTF-16/byte offsets are used. The server resolves IDs into original text.

Reports are keyed by exactly the requested output names. Each output has its
own closed source-ID enum, limited to its existing citations and available
authorized sources. Complete source quotations are resolved by the server.
For exact authorized proposals and verbatim eligible sources the server
partitions each output into consecutive sentence spans. The key is local to
the output and the fingerprint. The entire text stays available as context.
A single sentence, an existing whole-only strategy or more than six sentences
uses one required whole unit. The cap bounds repeated citations and checkpoint
size without truncating the draft. A long owner source repeated in offer and
RTB could otherwise exceed the 1 MiB checkpoint with 64 separate citations.

In this mode claims is a closed object keyed by every unit. Each key requires
a nonempty array of model judgments containing verdict and support_ids.
Separate premises may occupy the same range. One negative verdict suffices
to veto publication. The existing single-verdict limit for whole-only strategies
and the overall 64 judgments per output limit still apply. The schema uses
one shared definition per output to keep evidence lists scoped and bounded.

Free prose keeps the array of span_id, unit_id free, verdict and support_ids.
It may mix exact facts and independent proposals requiring different proof
boundaries. Overlaps are legitimate for shared premises. Both paths use the
same independent range, evidence and condition checks. The union must cover
every token. Token coverage alone cannot establish semantic completeness.

CLEAR is advisory: server-owned source roles and exact source/proposal contracts
still determine eligibility. The auditor cannot set kind/category/proof status.
Negative verdicts always survive server mapping. Original producer kind is a
quality hint, never proof. Per-output purposes explicitly permit a hypothetical
demand situation/customer job without observed research at WORKING depth.

Server-derived `audit_scope` separates an exact fully cited authorized prospective
proposal from source facts and arbitrary prose. For a bound proposal the factual
verdict is CLEAR, UNSUPPORTED or CONTRADICTED; empirical strategy validation is
explicitly REQUIRED and remains separate from factual fidelity. This does not
prove the proposed value, preference or distinction. Root UNCERTAIN, incomplete
atoms and unfulfilled output still veto acceptance. Source facts and free prose
retain UNVERIFIABLE. An out-of-scope verdict fails schema validation; it is never
translated to CLEAR. Removing a required citation, changing the proposal or
labeling an unknown property HYPOTHESIS cannot obtain prospective scope. The
saved v4 course with seven UNVERIFIABLE verdicts remains rejected. Its report did
not include reasons, so confusing untested value with factual uncertainty is an
inference from independently reviewed content, not known model rationale.

The server assigns text boundaries only. The auditor identifies every material
premise and judges atoms_complete and output_fulfilled. No domain-specific
phrases are used to infer facts. A missing required unit blocks the report
with claim_text_coverage. Missing evidence, duplicate keys and malformed
reports cannot be repaired by assigning CLEAR.

Before changing or rolling back workers, drain in-flight reviews on the
originating revision. The operation and one-call reservation remain
positioning_verification.v1. A v5 verification response cannot satisfy a v6
request. The full request fingerprint fences replay, including after a
restart between verification and publication. A mismatch stops the attempt
without another provider POST. Reconcile such work on the original revision
before cutover. Existing terminal decisions and published artifacts are
unchanged. No migration or public API change is required.

APPROVE cannot authorize arbitrary free prose by labeling it HYPOTHESIS.
Facts require the complete exact assertion from an eligible cited source;
demonstrations remain RTB-only. Nonfactual strategy uses a positive closed
prospective-language contract (`positioning_strategy.py`), supplied to generation.
Other wording fails closed, including valid paraphrases outside that contract.
When durable verification and support selection are enabled together, generation
uses `positioning.support_selection.v11`: each strategic output selects an opaque
request-scoped STRATEGY key. The server renders its exact proposal and binds all
required evidence IDs. Offer/RTB select complete SOURCE assertions. Free prose,
another output's key and unknown keys fail schema validation. The same catalogue
builder supplies generation and review; a model's harmless paraphrase cannot
accidentally disagree with the positive proof contract. The historical v9 wire
remains available while this rollout is disabled. No new public configuration
flag, canonical schema or migration is introduced.
The v11 producer schema also excludes demonstration primary keys outside RTB
and keeps their required additional-support flags explicitly false. RTB retains
the complete source map. The shared source-role rule is independently enforced
against immutable canonical citations during review; the decoder still unions
explicit primary, additional and chosen-strategy dependencies without repair.
An unavailable eligible primary or a strategy dependency on a prohibited
demonstration rejects before generation. The nonstrategy v9 wire is unchanged.
Raw v10 responses and saved approvals are not upgraded: changing a selected
source creates a different immutable draft and requires a new bound review.
Persisted canonical v1 artifacts remain readable without a migration or semantic
rerating. The failed 651d19e course checkpoint remains rejected.
Strategic selections permit only HYPOTHESIS/RECOMMENDATION, preventing a producer
from promoting a proposed demand, value or distinction to factual INFERENCE.
Production string identities enable request-scoped proposals for the actual
category, task, value, tentative difference and full positioning sentence. Exact
product/audience slots and each required source ID must match this request and
be cited. Proposals are domain-neutral: no template recognizes a product domain or
owner wording, and owner terms are referenced as a whole, never fragmented or
restated. A single owner-terms source binds the value/difference proposals by ID.
Offer/RTB still carry complete exact source conditions. The
source-role taxonomy is extended with product identity, which is not proof of
product properties. Source roles are enforced by output independently of labels.

The former photography/ceramics profiles and the education-flavoured generic
fallback («освоение новой практики») were removed: every Telegram run received the
fallback, including a bakery. The neutral templates are an interim stage; product-
specific market hypotheses written by the model and independently verified are
the next stage (positioning-domain-generalization-design.md). A complete authorized
proposal can contain several separately reviewed recommendations. Partial anchors
cannot remove its qualifiers. Demonstration citations outside RTB are rejected even
when the auditor ignores their lack of relevance.

This restriction can reject useful strategy. Relevance, section purpose and
usefulness remain independent acceptance criteria; template membership is not
proof of production quality. `output_fulfilled` must be true for every output in
addition to `atoms_complete`. A safe research task that fails to supply the named
positioning output must block acceptance. Numeric/overlong identity slots cannot
be interpolated into mixed strategy; existing numeric guards remain unchanged.

Known factual-premise detectors provide additional diagnostics and scan the
whole row to prevent splitting a risky phrase across atoms. Their negative
result never grants approval. An independent review reproduced an arbitrary
accreditation claim passing the earlier negative-word-list approach; the positive
strategy contract closes that class of bypass.

`verification_inputs()` reconstructs evidence using the executor's identities.
Evidence-backed factual competitor/market parents may be cited only by their
existing parent claim ID. Hypotheses and parents with missing evidence records
are excluded. No new competitor source or product property is inferred.

Fulfillment is tri-state: `requires_follow_up=True` is established only by a
closed complete owner-source pattern for delayed collection, optionally with
the exact materials/firing prefix. Ambiguous/legacy prose yields `None`, never
False. `fulfillment_guarantee=unavailable` explicitly records that limit.
Known no-further-action promises are checked on the complete draft independently
of auditor labels. This is a bounded invariant, not general source entailment.

Persistence tables and canonical result schemas do not change. Existing accepted
artifacts retain their historical semantics. Old in-flight responses cannot be
replayed across changed generator/verifier instructions, evidence or schemas:
the existing payload/draft hash mismatch blocks recovery without another POST.
Same-revision recovery replays saved text/receipt, including the independent
review, without repeating either successful call. Unknown outcomes remain
terminal and cannot be reclassified as successful or free.

For new acceptance runs, process-local HTTP timeout 120s is valid with the
existing graph wall deadline 300s and lease 330s. Both generation and verification
share the graph's absolute deadline. HTTP timeouts cover transport inactivity,
not a guaranteed 120s wall allocation. Defaults and rollout flags stay unchanged.

## Downstream fidelity boundary

Full strategy acceptance exposed two defects after a verified POSITIONING:
EXPERIMENTS converted a tentative next-practice value into customer copy saying
"получите понятное направление", and CMO described an existing demonstration
without selecting its evidence. QG acceptance alone did not establish semantic
fidelity. The saved full course remains a semantic FAIL, not a repaired PASS.

`downstream_fidelity.py` is a shared, bounded canonical check for CMO and
EXPERIMENTS. It visits statement text, every CMO item, every nested design string,
assumptions and limitations before result/artifact persistence. Recognized direct
customer-outcome copy requires a complete verbatim selected request-local
product_truth/confirmed_business_fact as that leaf (with only closed quotation
wrappers). Appending a valid source elsewhere cannot authorize a new outcome.
Demonstrations, audience sources and generic accepted HYPOTHESIS parents never
become owner proof. Exact attributed evidence-backed competitor facts remain
foreign quotations, never proof of our product. Control/treatment also reject
recognized third-person product outcome copy without that owner witness.

An assertion about what an existing demo shows must reproduce the complete
selected existing_proof in its own leaf. Keep tentative interpretation or planned
use in another item. New material preparation without an existing-proof assertion
is allowed; assertive demo-relative clauses have only closed comparison/question
exceptions. A generic 'create/check/hypothesis' prefix cannot hide a current fact.

Explicit customer learning goals, bounded operator research-result statements
and whole counterfactual warnings remain allowed. These lexical Ru/En guards are
not a general NLP entailment/extraction system. Unrecognized arbitrary prose is
not thereby proven safe; supported paraphrases outside the closed copy contract
can reject. Independent actual-content acceptance remains separate. Existing
number guards and source-role limits are not weakened.

No persisted schema or migration changes. Historical accepted artifacts retain
their historical semantics, including saved diagnostic failures. New generation
is stricter; a post-response semantic failure does not authorize another POST.

Global negative evidence limitations have a separate bounded context check.
Whole closed RU/EN clauses stating that a supplied demonstration does not prove
effectiveness are permitted only when request-local FIRST_PARTY existing_proof
positively witnesses an actual demonstration. A keyword in an absent, planned,
conditional or unrelated source cannot confer this authority. This is metadata
about a proof limitation, not permission to assert product outcomes or what the
demo positively shows. Assumptions, statement text/items and nested designs
retain the existing source checks; appending a promise or positive assertion to
the negative clause does not match the limitation grammar. Other safe free-form
limitations outside this bounded grammar can still reject.

EXPERIMENTS support-selection v7 constrains `evidence_basis` to a closed
RU/EN provenance note: the explicitly selected accepted strategic hypothesis
guides a test and does not establish effectiveness. It cannot generate a mixed
demo-proof assertion there. Qualitative `guardrails` selects a closed owner-truth
publication-policy note; the complete supplied-number alternative remains
available with its original exact selected-source checks. This is a deliberately
bounded generation subset. Control and treatment are new-message preparation
plans using confirmed facts and the selected strategic hypothesis, with owner
approval still to obtain. Nested intervention selects a complete communication
comparison or qualitative-interview recipe within its existing length bound.
This is a message-validation subset, not finished advertising copy or equivalence
with every possible experiment. All twelve other outputs, including case-specific
stop/scale decisions, and other design fields remain unchanged.
The source IDs, array shape and canonical payload remain compatible.
After complete wire validation, the decoder places the unique `evidence_basis`
first. Its explicit sources alone witness the nested designs attached to that
first canonical claim; another output's selections are never unioned into it.
All other outputs keep their relative order. Full sixteen-output responses must
contain that basis. Partial requests without it retain their existing first-output
contract. Historical canonical payloads are not reordered or migrated.

Free qualitative output/design fields reuse the small CMO two/два-family regular
generation filter. Complete authorized source assertions use separate unchanged
enums, including recognized quantities written as words. Canonical numerical
validation still rejects unsupported counts; the generation filter is not a full
quantity ontology and can conservatively restrict other prose using those words.

Two bounded nonassertive RU verb contexts no longer trigger the current-demo
check through whole-leaf keyword co-occurrence: operator-clause-head
`дополнительно показывать`, and conditional test/interview subjects such as
`если качественные интервью и тест показывают`. Only the individual verb match
is excluded, outside quoted/public-copy leaves. Another positive assertion or
relative demo clause still triggers the original whole-source guard. Product
or participant future predicates containing the same infinitive do not qualify
as an operator clause. This is not a general grammatical/entailment classifier.

Recognized personal/individual/standardized feedback or review, and assertions that written
feedback shows/contains particular changes or content, require a complete
verbatim selected request-local owner source. A demonstration comparison,
audience wish or accepted parent HYPOTHESIS cannot establish these delivery
properties. The check also visits nested designs and global fields before
persistence. Closed whole audience research questions, goals/preferences and
negative policy warnings remain usable, as do closed whole questions asking the
owner whether such feedback is included. Standardized feedback includes the
listed RU стандартизированный/стандартизованный adjective and short passive
forms and EN standardized/standardised;
future proposals to standardize a process do not assert its current format.
A demonstration comparison cannot
be labelled an illustration of the written-feedback format without selected
whole owner truth. EXPERIMENTS explicitly requires exact separate source
sentences even for nested minimum-input items; wrappers and relative-clause
paraphrases do not satisfy that existing contract. Appending an owner quote cannot repair
an unsupported feature elsewhere in the leaf. Unknown properties such as
regularity/systematic practice remain outside these bounded runtime families
and require separate actual-content review. The instruction also explicitly
treats upstream risk warnings as constraints, not a product-feature catalog.
Closed operator clauses about avoiding wording mistaken for personal review or
not promising that format exclude only their captured negative mention from the
delivery-format check. Owner-approval conditions use a bounded complete grammar;
the rest of the leaf is still checked. Relative clauses asserting actual delivery
and appended positive product claims are not exempt.
Recognized clause-head existing message/landing assertions and completed owner
approval statements in control/treatment require a complete selected owner quote.
They cannot acquire authority from HYPOTHESIS labels, a demonstration, or an
appended source. New preparation plans and pending approval remain usable. This
check is bounded to those copy fields and recognized forms, not general asset
existence inference across arbitrary prose.

## CMO qualitative generation and spelled quantities

The d9ddd25 full-course diagnostic reached a verified POSITIONING artifact, then
failed CMO on an unsupported "два варианта". The existing canonical quantity
guard correctly rejected it; the provider's ASCII-digit-only pattern had not
prevented it. CMO support-selection wire v5 additionally excludes the observed
count forms two/два/две/двух/двум/двумя in qualitative text/items. The complete
canonical guard remains authoritative for all other counts. Numeric context
still permits complete request-scoped source quotes,
including quantities spelled as words. Canonical quantity/provenance validation,
persisted DTOs and durable operation IDs are unchanged. POSITIONING generation
is unaffected; EXPERIMENTS v6+ reuses the small pattern within its own protocol.

The small regular pattern uses a trie complement with explicit RU/EN case
pairs/boundaries and anchors only outside the expression. The prior lookahead
candidate and a repeated inner-end-anchor variant both yielded empty incomplete
responses. A differential matrix isolated the anchor construction; the final
full-vocabulary pattern completed a primitive probe but truncated the actual
CMO response. Provider causation is unknown; this motivated the small filter
instead of treating a primitive pass as full-schema acceptance. Harmless "one
of the options" remains allowed. Other counts/languages, Unicode digits and
arbitrary semantic quantities remain
the canonical guard's responsibility. It is not a complete quantity ontology.
An existing operation with a saved response or changed fingerprint cannot be
resubmitted merely because the wire version changed.

The canonical bounded quantity detector also recognizes listed version/set units and
exact whole-word cardinal-plus-known-unit concatenations such as `двухверсий`.
It neither rewrites numbers nor infers arbitrary morphology, prefixes or substrings.
Listed EN/RU minimal adjective forms may intervene within the existing two-modifier
bound. This also detects the observed CMO prescription `один минимальный набор`;
an unsupported resource count is not exempt because it appears in a recommendation.
CMO guidance requires qualitative resource preparation without a prescribed count.
Complete actually supplied quantities still use exact selected-source numeric context.
The one-of idiom, unknown modifiers and sentence-boundary exclusions remain unchanged.
This closes observed design/resource counts while retaining exact source and
citation checks. The small generation pattern remains unchanged; unknown quantity
words outside the finite detector still require separate content review.

CMO support-selection wire v9 restores the productive 959-character generation
pattern. The v7 enlarged attribute grammar and v8 shared-definition variant both
returned incomplete real provider responses. Locally valid continuations and
reported usage below the requested budget did not establish the provider cause.
The failed generation-only attribute catalog, enlarged grammar and reference
plumbing are removed rather than retained as another runtime implementation.

Version 9 retains the existing closed prospective risk/assumption policies and
narrows only `trade_offs.items` to prospective comparison/validation choices.
These choices must not assume existing delivery formats, prepared assets,
completed approval, resources or comparative efficacy. `trade_offs.text` stays
case-specific free qualitative prose; the other seven outputs keep free text
and items. The original item bounds remain one to three entries of at most
300 characters, with source maps and exact numeric context unchanged.

This is a deliberately narrower generation language: even valid owner-backed
free comparison detail must use the trade-off summary or other suitable fields.
Canonical owner proof still requires a complete selected request-local
FIRST_PARTY product_truth or confirmed_business_fact string for recognized
delivery assertions. Demo, audience and parent hypotheses cannot supply that
authority; no source inference, citation repair or negative-clause waiver is
added. Canonical v1 artifacts/history and numerical checks are unchanged.

Closed trade-off items prevent the observed unsupported comparative premise in
that field. They do not prove the premise cannot appear in a free summary or
another output. Canonical guards must continue to reject it, and fresh complete
normal-executor, Quality Gate and actual-content proofs remain required.

CMO wire v10 adds an explicit `SOURCE:eNNN` alternative to free statement text
and items. Its ASCII digits make it disjoint from the unchanged 959 prose
branch. The request-local catalog contains complete FIRST_PARTY string values
eligible for the same canonical owner/demo roles: product_truth or
confirmed_business_fact for owner conditions, existing_proof for demos. Neither
external/audience data nor parent HYPOTHESIS becomes owner proof. Classification
is shared with canonical source extraction, not inferred from model prose.

Only an exact chosen selector renders the complete source and selects that
bound evidence ID on the same output. False additional-support flags do not
veto this explicit choice, just as they do not veto explicit numeric context.
The required strategic parent and original source limits still apply. Ordinary
prose is never matched to a source to repair citations, and another output's
source cannot rescue it. Input flags, array order and count remain unchanged;
canonical validation and Quality Gates run after rendering.

Catalog limits are 64 values and 16384 UTF-8 JSON bytes. Text/item choices must
expand within the existing 4000/300 bounds; no slicing, joining or truncation.
Recognized numerical values stay in numeric_context. Values outside the frozen
959 language are also omitted, including some harmless names containing "Two".
Outer-padded strings are omitted rather than trimmed because canonical string
normalization cannot preserve those bytes. Eligible Unicode and interior
whitespace remain intact. These are deliberate generation-subset limits.

Reserved SOURCE syntax is case-insensitive, but only exact catalog tokens are
accepted. Malformed, unknown, combined or global markers reject; ordinary
Resource/Resources prose is not the namespace. Reserved syntax in source values
is excluded and rendering is never recursive. Closed risks, trade-off items and
global fields receive no SOURCE alternative. No selector persists as a public
text or changes canonical v1 history. Source mode guarantees exact copy only
when actually chosen; invalid free prose still rejects and fresh content proof
remains required.

Downstream recognized equipment-absence conditions require the same complete
selected request-local owner quotation boundary. A source saying professional
equipment is not required cannot authorize an unqualified "without equipment"
premise. A neighboring correctly qualified item does not repair a broader
summary. Qualified equipment conditions also stay in a separate complete owner
quotation; strategic interpretation can refer to the supplied accent without
restating its product conditions. Numeric context and source roles are unchanged.

The equipment predicate is lexical recognition only, adjacent to the existing
POSITIONING assurance grammar. Existing POSITIONING support/assurance decisions
are unchanged; no equipment-support boolean is used to authorize a stronger
claim. Bounded whole audience goals/preferences/research, owner questions and
prospective operator/negative-publication policies can remain usable. They bypass
only this equipment check, not the other leaf checks, and cannot authorize
appended current product claims. The finite RU/EN families and closed exceptions
are not a general semantic qualifier parser. Unknown forms still require content
review. Generation schema and the productive 959 pattern are unchanged.

The downstream feedback-format family also recognizes Russian `личный` adjective
inflections and inverse feedback/response predicates such as `отклик будет личным`.
A positive understanding, validation or scaling criterion cannot treat audience
interpretation as a richer unconfirmed delivery format. This remains a format
premise even when conditional or future-facing; a neighboring generic owner check
or parent hypothesis does not authorize it. The existing complete selected owner
leaf boundary applies. Bounded whole preference/goal/research questions, owner
clarification, negative publication policies and audience feedback collection
remain valid; appended product assertions are not covered by those contexts.
No new positive-interpretation waiver, output closure, wire version or generation
pattern is introduced.

For downstream demo recognition, a closed future creation plan may prepare/create
demonstration materials showing a task example, a plain written-feedback example,
or their explicit conjunction. An optional tail disclaims delivery assumptions.
Only the captured showing-verb span is excluded after the complete RU/EN plan
matches; other demo fact tokens and all earlier format/customer checks still run.
The exception is unavailable to public-copy fields or quoted plans. Existing
materials, unknown objects, inferred effects and appended assertions are not
authorized by a prepare/create prefix or HYPOTHESIS/RECOMMENDATION kind. Other
benign phrasings can still reject because this is a finite grammar, not general
tense inference. No generation instruction, schema or whole-source requirement
for actual existing-demo assertions changes.

Closed owner-clarification and audience-comparison questions may mention a richer
feedback format as something to distinguish from written feedback. The complete
question must match the bounded form; it does not establish that format as a
current feature or a positive validation target. Appended product/demo assertions
remain outside that exception. Equipment conditions still require their own
explicit selected owner witness under the existing whole-source contract.

The finite quantity-unit catalog includes variant(s) and listed Russian
вариантный inflections. Exact cardinal+unit joins such as двевариантные are
quantities, even when control/test fields structurally suggest a comparison.
No structural-count exemption is inferred. Cardinal, modifier, gap and substring
rules remain unchanged; unknown morphology still requires content review.

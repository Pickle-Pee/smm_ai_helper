"""Additional conservative output checks; acceptance still belongs to Quality Gates."""
import json
import re
from pydantic import ValidationError

from .common import (
    BaseExecutor, ResultContractError, ResultFailureRule, SemanticRule,
    StatementSemanticsError, plain,
)
from .claim_support import assertion_support
from app.marketing_tools.numeric_quantity import has_numeric_quantity


def supported_text(statement, local, parents):
    return tuple(local[e].value if isinstance(local[e].value, str)
                 else json.dumps(plain(local[e].value), ensure_ascii=False) for e in statement.evidence_ids) + tuple(
        text for p in statement.parent_claim_ids for text in assertion_support(parents[p].value))


# Only an attribution label can be stripped before the first assertion.
# A metric name, a time period or a forecast heading belongs to the assertion.
_ATTRIBUTION = re.compile(r"(?:supplied|provided|предоставлено|данные источника):\s+", re.I)
_QUALIFIER = re.compile(
    r"\b(?:прогноз\w*|план\w*|гипотез\w*|цел[ьи]\w*|не подтвержд\w*|предварительн\w*|"
    r"forecast\w*|projected|target\w*|hypothetical|unverified|unconfirmed|not confirmed|preliminary)\b", re.I)


def _complete_numeric_quote(text, source):
    # Substring equality alone lets a shorter amount, a goal without its
    # qualifier or the final endpoint of a range pass as a supplied fact.
    source = source.strip()
    if text == source:
        return True
    if label := _ATTRIBUTION.match(source):
        if text == source[label.end():]:
            return True
    for hit in re.finditer(re.escape(text), source):
        prefix, suffix = source[:hit.start()], source[hit.end():]
        if prefix and not re.search(r"[.!?]\s+$", prefix):
            continue
        if suffix and not (text.endswith((".", "!", "?")) and suffix[0].isspace()):
            continue
        if not _QUALIFIER.search(prefix) and not _QUALIFIER.search(suffix):
            return True
    return False


def require_supported_numbers(text, supports, *, quantity_check=has_numeric_quantity):
    # Numerical statements must be supplied verbatim, not assembled by a model
    # from unrelated numbers (including budgets, sample sizes and percentages).
    if quantity_check(text) and not any(_complete_numeric_quote(text, source) for source in supports):
        raise StatementSemanticsError(SemanticRule.NUMERICAL_SUPPORT_REQUIRED)


class IntelligenceExecutor(BaseExecutor):
    def build_result(self, request, output, evidence, parents):
        # Code-added support/limitations must retain the same bounded wire shape.
        try:
            self.output_type_for(request, evidence).model_validate(output.model_dump())
        except ValidationError:
            raise ResultContractError(ResultFailureRule.POST_MUTATION_PYDANTIC_INVALID) from None
        names = [s.output_name for s in output.outputs]
        if len(names) != len(set(names)):
            raise ResultContractError(ResultFailureRule.OUTPUT_DUPLICATE_NAMES,
                                      output_index=next(i for i, name in enumerate(names) if name in names[:i]))
        return super().build_result(request, output, evidence, parents)

    def validate_statement(self, statement, local, parents, *, quantity_check=has_numeric_quantity):
        supports = supported_text(statement, local, parents)
        require_supported_numbers(statement.text, supports, quantity_check=quantity_check)
        if statement.kind == "OBSERVATION" and not any(statement.text in s for s in supports):
            raise StatementSemanticsError(SemanticRule.OBSERVATION_SUPPORT_REQUIRED)

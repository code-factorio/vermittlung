"""One complete pass: ingest, classify every dirty case, execute the effects."""

from __future__ import annotations

import logging
import random
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from vermittlung.adapters.protocol import Adapter
from vermittlung.assemble import assemble
from vermittlung.classify import Classifier
from vermittlung.config import Settings
from vermittlung.db import TickLock
from vermittlung.escalate import FileEscalator
from vermittlung.execute import Executors, execute_pending
from vermittlung.factmap import FactRule, load_rules
from vermittlung.gate import assign_fact, holds_prose
from vermittlung.ingest import ingest_all
from vermittlung.models import (
    Classification,
    ClassificationDraft,
    ClassifierInput,
    DirtyCase,
    EffectDraft,
    Kind,
    TicketLookupResult,
    TicketLookupStatus,
)
from vermittlung.rohrpost import RohrpostClient
from vermittlung.route import route
from vermittlung.store import Store

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class TickResult:
    ingested: int
    classified: int
    executed: int


@dataclass(frozen=True, slots=True)
class TickDeps:
    store: Store
    adapters: Mapping[str, Adapter]
    classifier: Classifier
    executors: Executors
    settings: Settings
    fact_rules: tuple[FactRule, ...]
    rohrpost: RohrpostClient | None = None


def run_tick(deps: TickDeps) -> TickResult:
    """Idempotent. Recovery is 'run it again'."""
    with TickLock(deps.settings.lock_path()):
        ingested = ingest_all(deps.store, deps.adapters)
        dirty = deps.store.select_dirty(limit=deps.settings.batch_cap)
        classified = _triage(deps, dirty)
        pending_before = len(deps.store.pending_effects())
        execute_pending(
            deps.store,
            deps.executors,
            max_attempts=deps.settings.max_effect_attempts,
        )
        return TickResult(ingested=ingested, classified=classified, executed=pending_before)


def _triage(deps: TickDeps, dirty: list[DirtyCase]) -> int:
    if not dirty:
        return 0
    workers = max(1, deps.settings.classifier_concurrency)

    def one(
        item: DirtyCase,
    ) -> tuple[DirtyCase, ClassificationDraft, ClassifierInput, list[EffectDraft]]:
        return _triage_case(deps, item)

    if workers == 1 or len(dirty) == 1:
        results = [one(item) for item in dirty]
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            results = list(pool.map(one, dirty))
    for item, draft, assembled, effects in results:
        written = deps.store.write_triage(item.case.id, draft, effects)
        _maybe_sample(deps, item, assembled, written, draft)
    return len(results)


def _triage_case(
    deps: TickDeps,
    item: DirtyCase,
) -> tuple[DirtyCase, ClassificationDraft, ClassifierInput, list[EffectDraft]]:
    observations = deps.store.observations_upto(item.case.id, item.watermark)
    assembled = assemble(
        item.case,
        item.watermark,
        observations,
        char_budget=deps.settings.assemble_char_budget,
    )
    if holds_prose(observations):
        try:
            draft = deps.classifier.classify(assembled)
        except Exception as exc:
            log.warning(
                "classifier failed for case %s: %s: %s",
                item.case.id,
                type(exc).__name__,
                exc,
            )
            draft = ClassificationDraft(
                kind=Kind.UNCLEAR,
                subject=assembled.subject,
                reasoning=f"classifier failed: {type(exc).__name__}",
                classifier_version=deps.classifier.version,
                served_by="unclear",
                assembled_input=assembled.assembled,
                watermark=assembled.watermark,
            )
    else:
        draft = assign_fact(item.case, assembled)
    # Subject on the draft wins when the classifier resolved one; else the case.
    if draft.subject is None and item.case.subject is not None:
        draft = ClassificationDraft(
            kind=draft.kind,
            subject=item.case.subject,
            reasoning=draft.reasoning,
            classifier_version=draft.classifier_version,
            served_by=draft.served_by,
            assembled_input=draft.assembled_input,
            watermark=draft.watermark,
        )
    # The draft being routed is this case's next classification, so include it
    # in the derived count before applying the cap.
    count = deps.store.escalation_count(item.case.id) + 1
    ticket = _ticket(deps, draft.subject)
    # Route needs a Classification with an id for effect payloads. Use 0 until write.
    provisional = Classification(
        id=0,
        case_id=item.case.id,
        kind=draft.kind,
        subject=draft.subject,
        reasoning=draft.reasoning,
        classifier_version=draft.classifier_version,
        served_by=draft.served_by,
        assembled_input=draft.assembled_input,
        watermark=draft.watermark,
        created_at="",
    )
    effects = route(
        provisional,
        assembled,
        escalation_count=count,
        iteration_cap=deps.settings.iteration_cap,
        ticket=ticket,
        fact_rules=deps.fact_rules,
    )
    return item, draft, assembled, effects


def _ticket(deps: TickDeps, subject: str | None) -> TicketLookupResult:
    if subject is None or deps.rohrpost is None:
        return TicketLookupResult(TicketLookupStatus.ABSENT)
    try:
        return TicketLookupResult(TicketLookupStatus.FOUND, deps.rohrpost.show(subject))
    except Exception as exc:
        log.warning("ticket lookup failed for %s: %s", subject, exc)
        return TicketLookupResult(TicketLookupStatus.FAILED)


def _maybe_sample(
    deps: TickDeps,
    item: DirtyCase,
    assembled: ClassifierInput,
    written: Classification,
    draft: ClassificationDraft,
) -> None:
    if draft.served_by != "gate":
        return
    rate = deps.settings.gate_sample_rate
    if rate <= 0 or random.random() >= rate:
        return
    try:
        model = deps.classifier.classify(assembled)
    except Exception as exc:
        log.warning(
            "gate audit classifier failed for case %s: %s: %s",
            item.case.id,
            type(exc).__name__,
            exc,
        )
        return
    deps.store.add_gate_audit(written.id, model)


def build_deps(settings: Settings) -> TickDeps:
    """Wire production dependencies from settings. Tests construct TickDeps directly."""
    from vermittlung.adapters.ci import CIAdapter
    from vermittlung.adapters.github import GitHubAdapter
    from vermittlung.adapters.jira import JiraAdapter
    from vermittlung.adapters.linear import LinearAdapter
    from vermittlung.classify import build_classifier
    from vermittlung.dispatch import ProcessDispatcher

    store = Store(settings.database)
    adapters: dict[str, Adapter] = {
        "github": GitHubAdapter(
            token=settings.github_token,
            repos=settings.github_repo_list(),
            api_url=settings.github_api_url,
            lookback_seconds=settings.github_lookback_seconds,
            echo_actors=settings.echo_actor_list(settings.github_echo_logins),
        ),
        "ci": CIAdapter(),
        "jira": JiraAdapter(
            base_url=settings.jira_base_url,
            email=settings.jira_email,
            token=settings.jira_token,
            jql=settings.jira_jql,
            lookback_seconds=settings.jira_lookback_seconds,
            echo_actors=settings.echo_actor_list(settings.jira_echo_accounts),
        ),
        "linear": LinearAdapter(
            api_key=settings.linear_api_key,
            api_url=settings.linear_api_url,
            lookback_seconds=settings.linear_lookback_seconds,
            echo_actors=settings.echo_actor_list(settings.linear_echo_actors),
        ),
    }
    classifier = build_classifier(
        api_key=settings.openai_api_key,
        model=settings.classifier_model,
        base_url=settings.classifier_base_url,
    )
    rohrpost = RohrpostClient(
        settings.rp_bin,
        actor=settings.rp_actor,
        cwd=settings.rp_cwd,
    )
    executors = Executors(
        rohrpost=rohrpost,
        dispatcher=ProcessDispatcher(
            runner_cmd=settings.runner_cmd,
            planner_cmd=settings.planner_cmd,
            rohrpost=rohrpost,
        ),
        escalator=FileEscalator(settings.escalation_path),
        adapters=adapters,
    )
    return TickDeps(
        store=store,
        adapters=adapters,
        classifier=classifier,
        executors=executors,
        settings=settings,
        fact_rules=load_rules(settings.fact_map_json),
        rohrpost=rohrpost,
    )

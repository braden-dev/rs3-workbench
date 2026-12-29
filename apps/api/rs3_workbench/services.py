"""The composition root: everything the app is made of, wired in one place."""

import asyncio
import logging
from collections.abc import Coroutine
from dataclasses import dataclass, field
from typing import Any

import httpx

from rs3_workbench.adapters.jagex_platform import JagexPlatformClient
from rs3_workbench.adapters.weird_gloop import WeirdGloopClient
from rs3_workbench.adapters.wiki_bucket import BucketClient
from rs3_workbench.adapters.wiki_http import PoliteClient
from rs3_workbench.adapters.wiki_pages import WikiPages
from rs3_workbench.clock import Clock, utcnow
from rs3_workbench.config import DeploymentMode, Settings
from rs3_workbench.core.accounts import AccountStore
from rs3_workbench.core.acquisition import AcquisitionResolver
from rs3_workbench.core.entities import EntityResolver
from rs3_workbench.core.feedback import FeedbackStore
from rs3_workbench.core.places import PlaceResolver
from rs3_workbench.core.prices import PriceService
from rs3_workbench.core.runs import RunEngine
from rs3_workbench.core.travel import TravelResolver
from rs3_workbench.curated import (
    SkillingUnlock,
    load_curated,
    load_known_unlock_keys,
    load_maps,
    load_skilling_unlocks,
)
from rs3_workbench.db.connection import Database, open_knowledge, open_workspace
from rs3_workbench.db.knowledge import QuestIds, quest_ids
from rs3_workbench.llm.chat import ChatService
from rs3_workbench.llm.core_tools import register_core_tools
from rs3_workbench.llm.orchestrator import AgentOrchestrator
from rs3_workbench.llm.proposals import ProposalExecutor
from rs3_workbench.llm.registry import ProviderRegistry
from rs3_workbench.llm.threads import ThreadStore
from rs3_workbench.llm.tool_registry import ToolRegistry
from rs3_workbench.llm.wiki_tools import register_wiki_tools
from rs3_workbench.modules.ask_evidence import EvidenceFinder
from rs3_workbench.modules.base import ActivityModule
from rs3_workbench.modules.items.module import ItemsModule
from rs3_workbench.modules.items.wishlist import WishlistStore
from rs3_workbench.modules.notes.tools import register_notes
from rs3_workbench.modules.quests.module import QuestsModule
from rs3_workbench.modules.quests.service import QuestService
from rs3_workbench.modules.routines.module import RoutinesModule
from rs3_workbench.modules.routines.tracker import RoutineTracker
from rs3_workbench.modules.routines.voice_of_seren import VoiceOfSerenService
from rs3_workbench.modules.skilling.module import SkillingModule
from rs3_workbench.sync.incremental import WikiSync
from rs3_workbench.sync.player_sync import PlayerSync
from rs3_workbench.sync.scheduler import AutoSync

log = logging.getLogger(__name__)


@dataclass
class Services:
    settings: Settings
    clock: Clock
    knowledge: Database
    workspace: Database
    upstream: PoliteClient
    accounts: AccountStore
    feedback: FeedbackStore
    runs: RunEngine
    entities: EntityResolver
    travel: TravelResolver
    places: PlaceResolver
    jagex: JagexPlatformClient
    sync: WikiSync
    auto_sync: AutoSync
    player_sync: PlayerSync
    modules: list[ActivityModule]
    skilling_unlocks: list[SkillingUnlock]
    tools: ToolRegistry
    providers: ProviderRegistry
    orchestrator: AgentOrchestrator
    threads: ThreadStore
    chat: ChatService
    proposals: ProposalExecutor

    _background: set[asyncio.Task[Any]] = field(default_factory=set)

    def start_background(self, work: Coroutine[Any, Any, Any]) -> asyncio.Task[Any]:
        task = asyncio.create_task(work)
        self._background.add(task)  # the event loop alone would let it be collected
        task.add_done_callback(self._on_done)
        return task

    def _on_done(self, task: asyncio.Task[Any]) -> None:
        self._background.discard(task)
        # Nobody awaits these, so this is the only place where a failure can come to light.
        if not task.cancelled() and (error := task.exception()):
            log.error("Background work failed", exc_info=error)

    async def aclose(self) -> None:
        for task in self._background:
            task.cancel()
        await asyncio.gather(*self._background, return_exceptions=True)
        await self.upstream.aclose()
        self.knowledge.close()
        self.workspace.close()


def build_services(
    settings: Settings,
    *,
    clock: Clock = utcnow,
    upstream_transport: httpx.AsyncBaseTransport | None = None,
    llm_transport: httpx.AsyncBaseTransport | None = None,
) -> Services:
    """Open both databases and wire everything up. The transports are seams for tests."""
    workspace = open_workspace(settings.workspace_db_path)
    knowledge = open_knowledge(settings.knowledge_db_path)
    load_curated(knowledge, settings.docs_dir)
    maps = load_maps(settings.docs_dir)

    upstream = PoliteClient(
        user_agent=settings.user_agent,
        min_interval_s=settings.upstream_min_interval_s,
        max_retries=settings.upstream_max_retries,
        timeout_s=settings.upstream_timeout_s,
        transport=upstream_transport,
    )
    gloop = WeirdGloopClient(upstream)
    sync = WikiSync(knowledge, upstream, BucketClient(upstream), WikiPages(upstream), clock)

    runs = RunEngine(workspace, clock)
    entities = EntityResolver(knowledge)
    travel = TravelResolver(knowledge, maps)
    places = PlaceResolver(knowledge, sync, travel, maps, clock)
    acquisition = AcquisitionResolver(knowledge, clock, travel)
    tracker = RoutineTracker(workspace, clock)
    tracker.publish_built_ins()

    items = ItemsModule(
        entities,
        acquisition,
        PriceService(knowledge, gloop, clock),
        WishlistStore(workspace, clock),
        sync,
    )
    quests = QuestsModule(QuestService(knowledge, sync, runs))
    routines = RoutinesModule(tracker, VoiceOfSerenService(knowledge, gloop, clock))
    skilling_unlocks = load_skilling_unlocks(settings.docs_dir)
    known_unlocks = load_known_unlock_keys(settings.docs_dir, skilling_unlocks)
    skilling = SkillingModule(knowledge, workspace, travel, clock, skilling_unlocks)
    # New modules are added here; routes, tools, pulse cards and /api/modules follow.
    modules: list[ActivityModule] = [quests, skilling, items, routines]

    tools = ToolRegistry()
    register_notes(tools, workspace, knowledge)
    register_core_tools(tools, entities, travel, runs)
    register_wiki_tools(tools, places, sync)
    for module in modules:
        module.register_tools(tools)

    def known_quest_ids() -> QuestIds:
        with knowledge.read() as conn:
            return quest_ids(conn)

    evidence = EvidenceFinder(entities, travel, runs, items, quests)
    orchestrator = AgentOrchestrator(
        tools, evidence, deadline_s=settings.llm_deadline_s, clock=clock
    )
    threads = ThreadStore(workspace, clock)
    threads.give_up_pending()
    accounts = AccountStore(workspace, clock, known_quest_ids, known_unlocks)
    jagex = JagexPlatformClient(upstream)
    minutes = settings.player_sync_minutes if settings.mode == DeploymentMode.SERVER else 0
    return Services(
        settings=settings,
        clock=clock,
        knowledge=knowledge,
        workspace=workspace,
        upstream=upstream,
        accounts=accounts,
        feedback=FeedbackStore(workspace, settings.data_dir / "feedback", clock),
        runs=runs,
        entities=entities,
        travel=travel,
        places=places,
        jagex=jagex,
        player_sync=PlayerSync(accounts, jagex, clock, minutes),
        sync=sync,
        auto_sync=AutoSync(sync, settings.auto_sync_hours, clock),
        modules=modules,
        skilling_unlocks=skilling_unlocks,
        tools=tools,
        providers=ProviderRegistry(workspace, settings, clock, transport=llm_transport),
        orchestrator=orchestrator,
        threads=threads,
        chat=ChatService(threads, orchestrator, runs, clock),
        proposals=ProposalExecutor(workspace, tools, clock),
    )

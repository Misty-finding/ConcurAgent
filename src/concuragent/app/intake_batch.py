"""Local, sequential batches of registered modules with separate report replay."""

import argparse
import asyncio
from pathlib import Path

from pydantic import ValidationError

from concuragent.config.profile import profile
from concuragent.contracts.intake import Proposal
from concuragent.contracts.run import RunError
from concuragent.domains.concurrency.intake.batch import BatchSpec
from concuragent.domains.concurrency.intake.contracts import ModuleSpec
from concuragent.domains.concurrency.intake.registry import REGISTRY, registration
from concuragent.domains.concurrency.study.catalog import Json
from concuragent.memory.facts import project_id
from concuragent.model.responses import Responses
from concuragent.reports.intake_batch import markdown, render_batch
from concuragent.storage import intake as store
from concuragent.storage.artifacts import digest
from concuragent.storage.db import database
from concuragent.storage.lock import writer

from .intake_rounds import Planner, advance_item


def parse_batch(raw: bytes) -> BatchSpec:
    if len(raw) > 128 * 1024:
        raise RunError("intake_manifest_limit")
    try:
        return BatchSpec.model_validate_json(raw)
    except ValidationError as exc:
        raise RunError("invalid_intake_manifest") from exc


def _read(path: Path, size: int) -> bytes:
    with path.open("rb") as stream:
        return stream.read(size + 1)


async def advance_batch(
    home: Path,
    root: Path,
    key: str,
    *,
    batch: BatchSpec | None = None,
    planner: Planner | None = None,
    provider: Responses | None = None,
    followup: tuple[str, Proposal] | None = None,
) -> Json:
    project = await asyncio.to_thread(project_id, root)
    async with database(home) as db:
        if batch is not None:
            if batch.batch_id != key:
                raise RunError("intake_batch_conflict")
            modules: dict[str, ModuleSpec] = {}
            for name in dict.fromkeys(i.module for i in batch.items):
                modules[name], _ = await asyncio.to_thread(registration, root, REGISTRY[name][2])
            await store.register_batch(db, project, batch, modules)
        manifest, items = await store.list_items(db, project, key)
    if followup and (
        manifest.group != "manual" or followup[0] not in {i.spec.item_id for i in items}
    ):
        raise RunError("invalid_intake_followup")
    lock_dir = home / "intake-batches" / digest(f"{project}/{key}".encode())
    await asyncio.to_thread(lock_dir.mkdir, parents=True, exist_ok=True)
    with writer(lock_dir):
        async with database(home) as db:
            active = await store.active_item(db, key)
        ordered = sorted(enumerate(items), key=lambda pair: pair[1].key != active)
        for position, item in ordered:
            async with database(home) as db:
                _, refreshed = await store.list_items(db, project, key)
                current = refreshed[position]
            try:
                await advance_item(
                    home,
                    root,
                    current,
                    manifest.group,
                    planner,
                    provider=provider,
                    user_proposal=(
                        followup[1] if followup and item.spec.item_id == followup[0] else None
                    ),
                )
            except (RunError, OSError, ValidationError) as exc:
                error = str(exc) if isinstance(exc, RunError) else "intake_item_unavailable"
                if error == "intake_round_conflict":
                    raise
                async with database(home) as db:
                    await store.set_error(db, current, error)
            else:
                async with database(home) as db:
                    await store.set_error(db, current, None)
            async with database(home) as db:
                if await store.active_item(db, key):
                    break
    return await render_batch(home, project, key)


def register(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("action", choices=("check", "advance", "report", "cancel"))
    parser.add_argument("key", help="Batch ID; use a manifest path with check")
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--profile", type=Path)
    parser.add_argument("--model")
    parser.add_argument(
        "--execute-samples",
        action="store_true",
        help="Select the execution toolchain; each run still needs its own approval",
    )
    parser.add_argument("--followup-item")
    parser.add_argument("--followup-proposal", type=Path)


async def launch(home: Path, args: argparse.Namespace) -> Json:
    if args.action == "check":
        checked = parse_batch(await asyncio.to_thread(_read, Path(args.key), 128 * 1024))
        return {
            "text": f"{checked.batch_id}: {len(checked.items)} items",
            "batch_id": checked.batch_id,
            "total": len(checked.items),
            "group": checked.group,
        }
    project = await asyncio.to_thread(project_id, args.root)
    if args.action == "report":
        view = await render_batch(home, project, args.key)
    elif args.action == "cancel":
        async with database(home) as db:
            await store.cancel_batch(db, project, args.key)
        view = await render_batch(home, project, args.key)
    else:
        spec = (
            parse_batch(await asyncio.to_thread(_read, args.manifest, 128 * 1024))
            if args.manifest
            else None
        )
        if spec is None:
            async with database(home) as db:
                saved, _ = await store.list_items(db, project, args.key)
        else:
            saved = spec
        url, model = "https://offline.invalid", f"intake-{saved.group}"
        if saved.group == "agent":
            url, configured = profile(args.profile)
            model = args.model or configured or ""
        elif args.profile or args.model:
            raise RunError("unexpected_intake_model")
        choice = Planner(model, url, not args.execute_samples) if model else None
        override = None
        if bool(args.followup_item) != bool(args.followup_proposal):
            raise RunError("invalid_intake_followup")
        if args.followup_proposal:
            raw = await asyncio.to_thread(_read, args.followup_proposal, 16384)
            if len(raw) > 16384:
                raise RunError("proposal_too_large")
            try:
                override = (args.followup_item, Proposal.model_validate_json(raw))
            except ValidationError as exc:
                raise RunError("invalid_proposal") from exc
        view = await advance_batch(
            home, args.root, args.key, batch=spec, planner=choice, followup=override
        )
    return view if args.json else {"text": markdown(view)}

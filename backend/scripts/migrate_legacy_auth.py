"""Explicitly migrate pre-authentication records to a selected account.

Usage:
  py -3.12 scripts/migrate_legacy_auth.py --email owner@example.com --dry-run
  py -3.12 scripts/migrate_legacy_auth.py --email owner@example.com --apply

Back up MongoDB and the workspaces directory before --apply.
"""

import argparse
import shutil
from pathlib import Path

from pymongo import AsyncMongoClient

from app.core.config import get_settings


async def main(email: str, apply: bool) -> None:
    settings = get_settings()
    client = AsyncMongoClient(settings.mongodb_uri)
    db = client[settings.mongodb_database]
    normalized = email.strip().lower()
    user = await db.users.find_one({"normalized_email": normalized})
    if user is None:
        raise SystemExit("Destination account does not exist.")

    collections = (
        "conversations",
        "messages",
        "projects",
        "settings",
        "agent_runs",
        "agent_tool_logs",
        "agent_edit_approvals",
    )
    print(f"Destination: {normalized} ({user['_id']})")
    for name in collections:
        count = await db[name].count_documents({"user_id": {"$exists": False}})
        print(f"{name}: {count} unmigrated records")
        if apply and count:
            result = await db[name].update_many(
                {"user_id": {"$exists": False}},
                {"$set": {"user_id": user["_id"]}},
            )
            print(f"  migrated: {result.modified_count}")

    old_projects = db.projects.find({"user_id": user["_id"]})
    workspace_root = Path(settings.workspace_root)
    if not workspace_root.is_absolute():
        workspace_root = (Path(__file__).resolve().parents[2] / workspace_root).resolve()
    destination_root = workspace_root / str(user["_id"])
    async for project in old_projects:
        project_id = str(project["_id"])
        identifier = project.get("workspace_identifier")
        if not identifier:
            continue
        source = workspace_root / identifier
        destination = destination_root / project_id
        if source.exists():
            if destination.exists():
                print(f"Conflict: {destination}")
            elif apply:
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(source), str(destination))
                print(f"Moved {source} -> {destination}")
            else:
                print(f"Would move {source} -> {destination}")
    await client.close()


if __name__ == "__main__":
    import asyncio

    parser = argparse.ArgumentParser()
    parser.add_argument("--email", required=True)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if args.apply == args.dry_run:
        raise SystemExit("Specify exactly one of --apply or --dry-run.")
    asyncio.run(main(args.email, args.apply))

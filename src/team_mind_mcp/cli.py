"""The command line: ``team-mind-mcp start``, ``ingest`` and ``reindex``."""

import argparse
import os
import shlex
import sqlite3
import sys
import tomllib
from pathlib import Path, PurePath
from typing import Any, TypedDict

import anyio
from mcp.server.stdio import stdio_server

from team_mind_mcp.discovery import RecordTypeDiscoveryPlugin
from team_mind_mcp.embedding import ModelNotAvailableError
from team_mind_mcp.feedback import FeedbackPlugin
from team_mind_mcp.file_uris import files_in, path_from_uri
from team_mind_mcp.ingestion import IngestionPipeline
from team_mind_mcp.ingestion_plugin import IngestionPlugin
from team_mind_mcp.ingestion_report import describe_ingestion
from team_mind_mcp.json_types import is_json_array, is_json_object
from team_mind_mcp.lifecycle import LifecyclePlugin, load_persisted_plugins
from team_mind_mcp.markdown import MarkdownPlugin
from team_mind_mcp.media_types import MEDIA_TYPE_MAP
from team_mind_mcp.registry import PluginRegistry
from team_mind_mcp.reindex import reindex
from team_mind_mcp.reliability import require_reliability
from team_mind_mcp.retrieval import DocumentRetrievalPlugin
from team_mind_mcp.server import MCPGateway
from team_mind_mcp.tenant_ids import InvalidTenantIdError
from team_mind_mcp.tenant_manager import TenantStorageManager
from team_mind_mcp.tenant_plugin import TenantPlugin


class PluginSettings(TypedDict):
    """What the config file says about one plugin."""

    semantic_types: list[str]


def load_cli_config(config_path: Path | None = None) -> dict[str, PluginSettings]:
    """Load the plugins' settings from ``~/.team-mind.toml``, by plugin name.

    Without that file, the Markdown plugin takes documents of any semantic type.
    """
    if config_path is None:
        config_path = Path.home() / ".team-mind.toml"
    if not config_path.exists():
        return {"markdown_plugin": {"semantic_types": ["*"]}}

    with open(config_path, "rb") as config_file:
        data = tomllib.load(config_file)
    settings: dict[str, PluginSettings] = {}
    for plugin_name, section in data.items():
        if not is_json_object(section):
            print(
                f"{config_path}: {plugin_name} is ignored. Settings belong in a "
                "section with a plugin's name, such as [markdown_plugin].",
                file=sys.stderr,
            )
            continue
        settings[plugin_name] = {
            "semantic_types": _listed(section.get("semantic_types"))
        }
    return settings


def _listed(value: Any) -> list[str]:
    """Read a setting that is a list, or a text with commas between the items."""
    if isinstance(value, str):
        return [item.strip() for item in value.split(",") if item.strip()]
    return value if is_json_array(value) else []


def get_default_db_path() -> Path:
    """The path in ``TEAM_MIND_DB_PATH``, or else one in the home folder."""
    env_path = os.environ.get("TEAM_MIND_DB_PATH")
    if env_path:
        return Path(env_path).expanduser().resolve()

    default_dir = Path.home() / ".team-mind"
    default_dir.mkdir(parents=True, exist_ok=True)
    return default_dir / "database.sqlite"


def _data_folder(db_path: Path) -> Path:
    """The folder that holds a database, which consists of several files.

    ``database.sqlite``, the default name, stands for the folder that it is in. Any
    other path is the folder itself, so that databases can be side by side.
    """
    return db_path.parent if db_path.name == "database.sqlite" else db_path


def _where_earlier_data_is(db_path: Path) -> str:
    """How to open data that an older version may have put next to this path.

    Older versions kept it there whatever the last part of the path was. Empty if
    there is none.
    """
    default = db_path.parent / "database.sqlite"
    if db_path == default or not (db_path.parent / "system.sqlite").exists():
        return ""
    return (
        f" If you expected your earlier data, use --db-path {shlex.quote(str(default))}"
    )


def _open_database(db_path: Path) -> TenantStorageManager:
    """Open a database, or create it if it isn't there yet."""
    folder = _data_folder(db_path)
    if not (folder / "system.sqlite").exists():
        hint = _where_earlier_data_is(db_path)
        print(f"Creating a new database in {folder}.{hint}", file=sys.stderr)
    tenant_manager = TenantStorageManager(str(folder))
    tenant_manager.initialize()
    return tenant_manager


def _register_markdown_plugin(
    tenant_manager: TenantStorageManager, registry: PluginRegistry
) -> None:
    """Register the built-in Markdown plugin with the settings in the config file.

    Once it was removed with ``unregister_plugin``, the stored record of it counts
    instead: it stays away, or comes with the settings that it was added again with.
    """
    plugin = MarkdownPlugin(tenant_manager)
    if tenant_manager.has_plugin_record(plugin.name):
        return
    settings = load_cli_config().get(plugin.name)
    semantic_types = settings["semantic_types"] if settings else None
    registry.register(plugin, semantic_types=semantic_types)


async def run_server(db_path: Path) -> int:
    """Serve MCP over standard input and output, until the client hangs up."""
    print(f"Team Mind MCP Server initializing... (DB: {db_path})", file=sys.stderr)
    tenant_manager = _open_database(db_path)
    gateway = MCPGateway()
    registry = gateway.registry

    _register_markdown_plugin(tenant_manager, registry)
    for plugin in (
        DocumentRetrievalPlugin(tenant_manager, registry),
        IngestionPlugin(registry, tenant_manager=tenant_manager),
        RecordTypeDiscoveryPlugin(registry),
        FeedbackPlugin(tenant_manager),
        LifecyclePlugin(registry, tenant_manager),
        TenantPlugin(tenant_manager),
    ):
        registry.register(plugin)
    load_persisted_plugins(tenant_manager, registry)

    async with stdio_server() as (read_stream, write_stream):
        await gateway.server.run(
            read_stream, write_stream, gateway.server.create_initialization_options()
        )
    return 0


def _register_ingesting_plugins(tenant_manager: TenantStorageManager) -> PluginRegistry:
    """Set up the plugins that store documents, for a command that needs them."""
    registry = MCPGateway().registry
    _register_markdown_plugin(tenant_manager, registry)
    load_persisted_plugins(tenant_manager, registry)
    return registry


async def run_reindex(db_path: Path) -> int:
    """Rebuild what search uses, from the records that are stored."""
    tenant_manager = _open_database(db_path)
    registry = _register_ingesting_plugins(tenant_manager)
    print("Rebuilding the search index...", file=sys.stderr)
    try:
        rebuilt, skipped = await reindex(tenant_manager, registry)
    except ModelNotAvailableError as error:
        print(error, file=sys.stderr)
        return 1
    except sqlite3.OperationalError as error:
        print(
            f"The rebuild stopped: {error}. If another program uses the database, "
            "close it. Then run this again.",
            file=sys.stderr,
        )
        return 1
    print(f"Records rebuilt: {rebuilt}.", file=sys.stderr)
    for record_type, count in sorted(
        (str(record_type), count) for record_type, count in skipped.items()
    ):
        print(
            f"Left as they were: {count} of the type {record_type}, because no "
            "registered plugin says which text to search them by.",
            file=sys.stderr,
        )
    return 0


async def run_ingest(db_path: Path, args: argparse.Namespace) -> int:
    """Take in files, folders and web pages, and say what became of them."""
    tenant_id = args.tenant_id or "default"
    print(f"Ingesting targets into {db_path} (tenant: {tenant_id})...", file=sys.stderr)
    tenant_manager = _open_database(db_path)
    registry = _register_ingesting_plugins(tenant_manager)
    pipeline = IngestionPipeline(registry, tenant_manager=tenant_manager)

    uris, all_found = _resolve_targets(args)
    print(f"Resolved {len(uris)} URIs.", file=sys.stderr)
    if not uris:
        print("There is nothing to ingest.", file=sys.stderr)
        return 1

    try:
        bundle = await pipeline.ingest(
            uris,
            semantic_types=args.semantic_types,
            reliability_hint=args.reliability_hint,
            tenant_id=tenant_id,
        )
    except InvalidTenantIdError as error:
        print(error, file=sys.stderr)
        return 2
    print(describe_ingestion(bundle), file=sys.stderr)
    if not all_found or bundle is None or bundle.failures or bundle.plugin_errors:
        return 1
    return 0 if bundle.stored_uris or bundle.unchanged_uris else 1


def _resolve_targets(args: argparse.Namespace) -> tuple[list[str], bool]:
    """List the URIs that the targets stand for.

    Prints what leads to nothing or can't be read, and also returns whether
    everything was found.
    """
    uris: list[str] = []
    problems: list[str] = []
    for target in args.targets:
        try:
            uris += _uris_of(target, args, problems)
        except (OSError, RuntimeError, ValueError) as error:
            # Such as a name that is too long, or links that lead in a circle
            problems.append(f"This target can't be read: {target} ({error})")
    for problem in problems:
        print(problem, file=sys.stderr)
    return uris, not problems


def _uris_of(target: str, args: argparse.Namespace, problems: list[str]) -> list[str]:
    """List the URIs that one target stands for, and note what can't be found."""
    is_file_uri = target.lower().startswith("file:")
    given_path = path_from_uri(target) if is_file_uri else Path(target)
    if is_file_uri and not given_path.is_absolute():
        raise ValueError("a file: address needs the full path")
    name = given_path.name
    if name != ".." and _is_excluded(Path(name), args.exclude):
        return []
    if target.startswith(("http://", "https://")):
        return [target]

    path = given_path.resolve()
    if path.is_dir():
        return _uris_in_folder(path, args, problems)
    if path.is_file():
        named = given_path.absolute()
        # A link like "latest" doesn't tell the type, so its own target is taken.
        tells_type = named.suffix.lower() in MEDIA_TYPE_MAP
        return [(named if tells_type else path).as_uri()]
    problems.append(f"There is no such file, folder or address: {target}")
    return []


def _uris_in_folder(
    folder: Path, args: argparse.Namespace, problems: list[str]
) -> list[str]:
    unreadable: dict[Path, OSError] = {}
    found = files_in(
        folder,
        unreadable,
        recursive=args.recursive,
        is_left_out=lambda path: _is_excluded(path.relative_to(folder), args.exclude),
    )
    uris = [path.as_uri() for path in found]
    problems += [
        f"This can't be read: {path} ({error})" for path, error in unreadable.items()
    ]
    return uris


def _is_excluded(path: Path, patterns: list[PurePath]) -> bool:
    """Whether a file is left out, by its path within the folder that was named.

    A pattern can stand for the file or for a folder that it is in. One with several
    parts is compared with the whole path, and any other with the name alone.
    """
    root = PurePath("/")
    file_and_folders = [root / path, *(root / path).parents][:-1]
    return any(
        each.match(str(root / pattern if len(pattern.parts) > 1 else pattern))
        for pattern in patterns
        for each in file_and_folders
    )


def _exclude_pattern(text: str) -> PurePath:
    """Read a value of ``--exclude``."""
    pattern = PurePath(text)
    if not pattern.name or ".." in pattern.parts:
        raise argparse.ArgumentTypeError(f"'{text}' names no file or folder")
    if "**" in pattern.parts:
        raise argparse.ArgumentTypeError(
            f"'**' can't be used in '{text}'; a name alone matches in every folder"
        )
    return pattern


def _reliability(text: str) -> float:
    """Read the value of ``--reliability``."""
    try:
        return require_reliability(float(text), "a reliability")
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from error


def _argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Team Mind MCP Server & Utilities")
    parser.add_argument(
        "--db-path",
        type=str,
        help=(
            "Where the database is, or is to be created "
            "(overrides TEAM_MIND_DB_PATH env var)"
        ),
        default=None,
    )

    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("start", help="Start the MCP stdio server")

    subparsers.add_parser(
        "reindex",
        help="Rebuild the search index from the stored records, after an update",
    )

    ingest_parser = subparsers.add_parser(
        "ingest", help="Bulk ingest files or URIs into the database"
    )
    ingest_parser.add_argument(
        "targets", nargs="+", help="One or more file paths, directories, or URIs"
    )
    ingest_parser.add_argument(
        "--recursive",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Ingest the files in subfolders too",
    )
    ingest_parser.add_argument(
        "--exclude",
        type=_exclude_pattern,
        action="append",
        default=[],
        metavar="PATTERN",
        help=(
            "Leave out the files and folders whose name, or path within the target, "
            "matches this pattern, such as 'draft-*'. Repeatable."
        ),
    )
    ingest_parser.add_argument(
        "--semantic-type",
        dest="semantic_types",
        action="append",
        metavar="TYPE",
        help="Semantic type(s) for this ingest. Repeatable.",
    )
    ingest_parser.add_argument(
        "--reliability",
        dest="reliability_hint",
        type=_reliability,
        default=None,
        help="Reliability hint (0.0–1.0) for the ingested content.",
    )
    ingest_parser.add_argument(
        "--tenant-id",
        dest="tenant_id",
        type=str,
        default="default",
        help="Tenant to ingest documents into (default: 'default').",
    )

    return parser


def main() -> int:
    """Run the command that the command line names, and return its exit code.

    Without any arguments, the program only says what it is.
    """
    if len(sys.argv) == 1:
        print("Team Mind MCP Server initializing...")
        return 0

    parser = _argument_parser()
    args = parser.parse_args()
    db_path = (
        Path(args.db_path).expanduser().resolve()
        if args.db_path
        else get_default_db_path()
    )
    folder = _data_folder(db_path)
    if folder.is_file():
        hint = _where_earlier_data_is(db_path)
        parser.error(f"{folder} is a file, but a Team Mind database is a folder.{hint}")

    if args.command == "start":
        return anyio.run(run_server, db_path)
    if args.command == "ingest":
        return anyio.run(run_ingest, db_path, args)
    return anyio.run(run_reindex, db_path)


if __name__ == "__main__":
    sys.exit(main())

"""Command-line entry point."""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Sequence

from .app import describe_startup, serve
from .background import show_viewer_status, start_viewer, stop_viewer
from .config import (
    DEFAULT_LINK_PREFIX,
    DEFAULT_MAX_BYTES,
    DEFAULT_PORT,
    DEFAULT_SITE_PORT,
    SITE_CODE_PREFIX,
    ConfigError,
    Configuration,
    LexerOverride,
    Mapping,
    build_mappings,
    canonical_directory,
)
from .render import validate_alias

COMMANDS_HELP = (
    "With no command, the viewer runs in the foreground. Commands: 'start' runs "
    "it in the background, 'status' and 'stop' find and stop it, and 'site' "
    "serves a website with code frames. Each takes --help."
)

START_EPILOG = (
    "Runs the viewer in the background until 'stop'. At least one --root or --map "
    "is required; pass '--root /' to serve every readable file."
)


def _port(raw: str) -> int:
    value = int(raw)
    if not 1 <= value <= 65535:
        raise argparse.ArgumentTypeError("port must be between 1 and 65535")
    return value


def _max_bytes(raw: str) -> int:
    value = int(raw)
    if value <= 0:
        raise argparse.ArgumentTypeError("maximum size must be a positive number of bytes")
    return value


def _map_argument(raw: str) -> tuple[str, str]:
    link_prefix, separator, actual_root = raw.partition("=")
    if not separator or not link_prefix or not actual_root:
        raise argparse.ArgumentTypeError(
            "expected LINK_PREFIX=ACTUAL_ROOT, for example /container/project=/host/project"
        )
    return link_prefix, actual_root


def _lexer_argument(raw: str) -> LexerOverride:
    pattern, separator, alias = raw.partition("=")
    if not separator or not pattern or not alias:
        raise argparse.ArgumentTypeError(
            "expected PATTERN=ALIAS, for example '*.ex'=elixir or 'Dockerfile*'=docker"
        )
    try:
        validate_alias(alias)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc
    return LexerOverride(pattern=pattern, alias=alias)


def build_parser(
    prog: str = "local-code-viewer", epilog: str | None = COMMANDS_HELP
) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=prog,
        description=(
            "Serve local source files over loopback HTTP with syntax highlighting "
            "and #L<n> line anchors. Read-only."
        ),
        epilog=epilog,
    )
    parser.add_argument(
        "--port",
        type=_port,
        default=DEFAULT_PORT,
        metavar="PORT",
        help=f"loopback port to listen on (default: {DEFAULT_PORT})",
    )
    parser.add_argument(
        "--root",
        action="append",
        default=[],
        metavar="PATH",
        help=(
            "directory that may be served; links use the same path. Repeatable. "
            f"Defaults to {DEFAULT_LINK_PREFIX}, which allows every readable file."
        ),
    )
    parser.add_argument(
        "--map",
        action="append",
        default=[],
        dest="maps",
        type=_map_argument,
        metavar="LINK_PREFIX=ACTUAL_ROOT",
        help=(
            "translate a path prefix used in links to a directory on this host, "
            "for example /container/project=/home/you/project. Repeatable."
        ),
    )
    parser.add_argument(
        "--lexer",
        action="append",
        default=[],
        dest="lexers",
        type=_lexer_argument,
        metavar="PATTERN=ALIAS",
        help=(
            "highlight filenames matching a shell-style pattern with a Pygments "
            "lexer, for example '*.foo'=rust. Quote the pattern. Repeatable; "
            "the last matching pattern wins."
        ),
    )
    parser.add_argument(
        "--max-bytes",
        type=_max_bytes,
        default=DEFAULT_MAX_BYTES,
        metavar="SIZE",
        help=f"largest file to serve, in bytes (default: {DEFAULT_MAX_BYTES})",
    )
    return parser


def build_configuration(arguments: argparse.Namespace, *, cwd: str) -> Configuration:
    """Turn parsed arguments into a validated configuration."""
    return Configuration(
        mappings=build_mappings(cwd=cwd, roots=arguments.root, maps=arguments.maps),
        port=arguments.port,
        max_bytes=arguments.max_bytes,
        lexer_overrides=tuple(arguments.lexers),
    )


def build_port_parser(command: str, description: str) -> argparse.ArgumentParser:
    """Build the parser of a command that only needs to know the viewer's port."""
    parser = argparse.ArgumentParser(
        prog=f"local-code-viewer {command}", description=description
    )
    parser.add_argument(
        "--port",
        type=_port,
        default=DEFAULT_PORT,
        metavar="PORT",
        help=f"loopback port the viewer listens on (default: {DEFAULT_PORT})",
    )
    return parser


def build_site_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="local-code-viewer site",
        description=(
            "Serve a directory as a website and highlighted source frames from "
            "one origin, so a page can embed code in an iframe and read the frame "
            "document from JavaScript."
        ),
    )
    parser.add_argument(
        "root",
        metavar="ROOT",
        help="directory to serve as the site; there is no default",
    )
    parser.add_argument(
        "--port",
        type=_port,
        default=DEFAULT_SITE_PORT,
        metavar="PORT",
        help=f"loopback port to listen on (default: {DEFAULT_SITE_PORT})",
    )
    parser.add_argument(
        "--lexer",
        action="append",
        default=[],
        dest="lexers",
        type=_lexer_argument,
        metavar="PATTERN=ALIAS",
        help=(
            "highlight filenames matching a shell-style pattern with a Pygments "
            "lexer, for example '*.foo'=rust. Quote the pattern. Repeatable; "
            "the last matching pattern wins."
        ),
    )
    parser.add_argument(
        "--max-bytes",
        type=_max_bytes,
        default=DEFAULT_MAX_BYTES,
        metavar="SIZE",
        help=f"largest file to serve, in bytes (default: {DEFAULT_MAX_BYTES})",
    )
    return parser


def build_site_configuration(
    arguments: argparse.Namespace, *, cwd: str
) -> Configuration:
    """Turn parsed site-mode arguments into a validated configuration."""
    site_root = canonical_directory(arguments.root, cwd=cwd, label="ROOT")
    return Configuration(
        mappings=(Mapping(link_prefix=SITE_CODE_PREFIX, actual_root=site_root),),
        port=arguments.port,
        max_bytes=arguments.max_bytes,
        lexer_overrides=tuple(arguments.lexers),
        site_root=site_root,
    )


def main(argv: Sequence[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    if arguments and arguments[0] == "site":
        parser = build_site_parser()
        parsed = parser.parse_args(arguments[1:])
        try:
            configuration = build_site_configuration(parsed, cwd=os.getcwd())
        except ConfigError as exc:
            print(f"local-code-viewer: {exc}", file=sys.stderr)
            return 2
        return serve(configuration)
    if arguments and arguments[0] == "status":
        parser = build_port_parser("status", "Show the viewer running on a port.")
        return show_viewer_status(parser.parse_args(arguments[1:]).port)
    if arguments and arguments[0] == "stop":
        parser = build_port_parser("stop", "Stop the viewer running on a port.")
        return stop_viewer(parser.parse_args(arguments[1:]).port)

    in_background = bool(arguments) and arguments[0] == "start"
    if in_background:
        arguments = arguments[1:]
        parser = build_parser("local-code-viewer start", START_EPILOG)
    else:
        parser = build_parser()
    parsed = parser.parse_args(arguments)
    if in_background and not (parsed.root or parsed.maps):
        print(
            "local-code-viewer: start needs at least one --root or --map, for example:\n"
            "  local-code-viewer start --root ~/code/project",
            file=sys.stderr,
        )
        return 2
    try:
        configuration = build_configuration(parsed, cwd=os.getcwd())
    except ConfigError as exc:
        print(f"local-code-viewer: {exc}", file=sys.stderr)
        return 2
    if in_background:
        return start_viewer(arguments, configuration.port)
    return serve(configuration)


def entry_point() -> None:
    raise SystemExit(main())

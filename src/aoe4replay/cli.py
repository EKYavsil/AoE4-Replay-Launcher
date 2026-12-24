"""Command-line interface for AoE4 Replay Launcher."""

from __future__ import annotations

import contextlib
import logging
import sys
from pathlib import Path
from typing import Annotated

import typer

from . import __version__, applog, config

# Named outright: run as ``python -m aoe4replay.cli`` this module is "__main__",
# which is outside the package logger and would lose every line.
log = logging.getLogger("aoe4replay.cli")

app = typer.Typer(
    add_completion=False,
    help="Reconstruct historical AoE4 builds and play old replays against them.",
)


@app.callback()
def _setup_logging(ctx: typer.Context) -> None:
    # Every command logs to cli.log and keeps its terminal output; "panel" opens
    # the GUI, which logs to panel.log instead (set up in that command).
    if ctx.invoked_subcommand != "panel":
        applog.start("cli", console=True)
        log.info("Command: %s", ctx.invoked_subcommand)

ReplayArg = Annotated[
    Path, typer.Argument(exists=True, dir_okay=False, help="Path to a .rec replay")
]
ConfigOpt = Annotated[Path | None, typer.Option("--config", help="Config file override")]


def _load(config_path: Path | None) -> config.Config:
    return config.load(config_path)


# Errors we expect to surface to the user as a clean one-line message rather
# than a traceback.
_EXPECTED_ERRORS = (RuntimeError, ValueError, LookupError, FileNotFoundError, OSError)


def _fail(message: str) -> None:
    # With the traceback when called while handling an error, so the log keeps
    # what the one-line message leaves out.
    log.error("Command failed: %s", message, exc_info=sys.exc_info()[0] is not None)
    typer.secho(f"Error: {message}", fg=typer.colors.RED, err=True)
    raise typer.Exit(code=1)


def _enable_terminal_colors() -> None:
    """Turn on ANSI escape processing for the Windows console so the QR renders
    (modern terminals already do this; best-effort, never fatal)."""
    with contextlib.suppress(Exception):
        import ctypes

        kernel32 = ctypes.windll.kernel32
        handle = kernel32.GetStdHandle(-11)  # STD_OUTPUT_HANDLE
        mode = ctypes.c_uint()
        if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            kernel32.SetConsoleMode(handle, mode.value | 0x0004)  # VT processing


def _steam_login_cli(cfg: config.Config) -> None:
    """Interactive Steam QR sign-in for the terminal.

    Renders the sign-in QR right in the console (scan it with the Steam Mobile
    App) and caches the account so later downloads run without another sign-in.
    This is what the CLI was missing: a download used to wait silently for a QR
    scan that was never shown.
    """
    from . import service, steamqr

    _enable_terminal_colors()
    typer.echo(
        "Steam sign-in is required to download historical build files.\n"
        "In the Steam Mobile App, open Steam Guard and scan this QR code:\n"
    )
    refreshed = {"n": 0}

    def on_qr(matrix: list[list[bool]]) -> None:
        if refreshed["n"]:
            typer.echo("\nThe code refreshed — scan the new one below:\n")
        refreshed["n"] += 1
        typer.echo(steamqr.matrix_to_terminal(matrix))
        typer.echo("\nWaiting for you to scan and approve in the Steam app...")

    def on_approved() -> None:
        typer.echo("Approved — finishing sign-in...")

    try:
        account = service.steam_login_qr(cfg, on_qr, on_approved)
    except _EXPECTED_ERRORS as exc:
        _fail(str(exc))
    if not account:
        _fail("Steam sign-in did not complete. Please try again.")
    config.set_steam_username(cfg.project_root, account)
    typer.echo(f"Signed in as {account}.")


def _ensure_steam_login(
    cfg: config.Config, replay: Path, config_path: Path | None
) -> config.Config:
    """Sign in to Steam before a download that would otherwise hang on an unseen
    QR prompt. Skips sign-in when nothing needs downloading — a login is already
    cached, or the replay plays offline from a build saved locally."""
    if cfg.steam_username:
        return cfg
    from . import service

    try:
        if service.replay_build_is_saved_locally(cfg, replay):
            log.info("No Steam sign-in needed: the replay's build is saved locally")
            return cfg
    except Exception:  # noqa: BLE001 - can't tell, so sign in to be safe
        log.warning("Could not check for a locally saved build; signing in", exc_info=True)
    _steam_login_cli(cfg)
    return _load(config_path)  # reload so the freshly cached login is picked up


@app.command()
def watch(
    replay: ReplayArg,
    config_path: ConfigOpt = None,
    no_launch: Annotated[bool, typer.Option("--no-launch", help="Do not launch")] = False,
) -> None:
    """Reconstruct the matching build and play REPLAY."""
    from . import buildcache, service

    cfg = _ensure_steam_login(_load(config_path), replay, config_path)
    try:
        service.watch_replay(cfg, replay, no_launch=no_launch)
    except _EXPECTED_ERRORS as exc:
        _fail(str(exc))
    if not no_launch:
        # The game has exited; drop the composed build (unsaved cache) like the panel
        # does on close, so CLI use doesn't pile up build dirs. The restic delta stays,
        # so a re-watch rebuilds locally with no re-download. Skipped for --no-launch,
        # which exists to prepare a build on purpose.
        try:
            buildcache.cleanup(cfg)
            buildcache.empty_trash(cfg)
        except Exception:  # noqa: BLE001 - housekeeping; the watch itself went fine
            log.warning("Build cache cleanup after the replay failed", exc_info=True)


@app.command()
def add(replay: ReplayArg, config_path: ConfigOpt = None) -> None:
    """Download and store the build for REPLAY without launching."""
    from . import service

    cfg = _ensure_steam_login(_load(config_path), replay, config_path)
    try:
        build = service.add_build(cfg, replay)
    except _EXPECTED_ERRORS as exc:
        _fail(str(exc))
    typer.echo(f"Stored build {build.build_id}.")


@app.command()
def ingest(
    cache_dir: Annotated[
        Path, typer.Argument(exists=True, file_okay=False, help="Existing delta_* cache dir")
    ],
    config_path: ConfigOpt = None,
) -> None:
    """One-time import of an existing delta_* build cache into restic (read-only)."""
    from . import service

    try:
        count = service.ingest_cache(_load(config_path), cache_dir)
    except _EXPECTED_ERRORS as exc:
        _fail(str(exc))
    typer.echo(f"Stored {count} new build(s).")


@app.command()
def reindex(config_path: ConfigOpt = None) -> None:
    """Rebuild the content index (which stored files can be reused across builds)."""
    from . import service

    try:
        count = service.reindex(_load(config_path))
    except _EXPECTED_ERRORS as exc:
        _fail(str(exc))
    typer.echo(f"Indexed {count} unique files.")


@app.command(name="list")
def list_builds(config_path: ConfigOpt = None) -> None:
    """List stored builds (restic snapshots)."""
    from . import resticrepo

    cfg = _load(config_path)
    try:
        resticrepo.ensure_repo(cfg)
        snaps = resticrepo.list_builds(cfg)
    except _EXPECTED_ERRORS as exc:
        _fail(str(exc))
    if not snaps:
        typer.echo("No builds stored yet.")
        return
    for snap in snaps:
        typer.echo(f"{snap.short_id}  {snap.build_id or '(untagged)'}")


@app.command(name="harvest-versions")
def harvest_versions(config_path: ConfigOpt = None) -> None:
    """Record each stored build's exe version in the build map (maintainer one-off).

    Lets replays resolve by version (locale-independent) instead of by date.
    """
    from . import service

    cfg = _load(config_path)
    try:
        count = service.harvest_versions(cfg)
    except _EXPECTED_ERRORS as exc:
        _fail(str(exc))
    typer.echo(f"Harvested {count} version(s).")


@app.command()
def check(config_path: ConfigOpt = None) -> None:
    """Verify restic repository integrity."""
    from . import resticrepo

    cfg = _load(config_path)
    try:
        resticrepo.ensure_repo(cfg)
        ok = resticrepo.check(cfg)
    except _EXPECTED_ERRORS as exc:
        _fail(str(exc))
    typer.echo("Repository OK." if ok else "Repository check FAILED.")
    raise typer.Exit(code=0 if ok else 1)


@app.command()
def panel(config_path: ConfigOpt = None) -> None:
    """Open the replay download/launch panel (GUI)."""
    from . import panel as panel_module

    # A terminal run still shows the panel's progress lines there; the windowed
    # launch (pythonw, no stdout) only writes panel.log.
    applog.start("panel", console=sys.stdout is not None)
    try:
        cfg = panel_module.load_config(config_path)
    except Exception:
        log.critical("Could not load the configuration", exc_info=True)
        raise
    if cfg is None:
        return
    # Which data the panel uses.
    log.info("Data root: %s  |  store: %s", cfg.project_root, cfg.repo, extra=applog.CONSOLE)
    panel_module.run(cfg)


_GITHUB_REPO_URL = "https://github.com/EKYavsil/AoE4-Replay-Launcher"


@app.command()
def update(
    source: Annotated[
        str | None,
        typer.Option("--source", help="Override update source (URL or local dir; for testing)"),
    ] = None,
) -> None:
    """Check for and install an application update (packaged release only)."""
    try:
        import velopack
    except ImportError:
        _fail("Updates are only available in the packaged release.")
    src = source if source else velopack.GithubSource(_GITHUB_REPO_URL, None, False)
    try:
        manager = velopack.UpdateManager(src)
        info = manager.check_for_updates()
    except Exception as exc:  # noqa: BLE001
        _fail(f"Update check failed: {exc}")
    if not info:
        typer.echo("You're on the latest version.")
        return
    typer.echo("Downloading update...")
    manager.download_updates(info)
    typer.echo("Applying update and restarting...")
    manager.apply_updates_and_restart(info)


@app.command()
def login(config_path: ConfigOpt = None) -> None:
    """Sign in to Steam (QR) and cache the login for future downloads."""
    cfg = _load(config_path)
    if cfg.steam_username:
        typer.echo(f"Already signed in as {cfg.steam_username}.")
        typer.echo("Remove the [steam] username from config.local.toml to sign in again.")
        return
    _steam_login_cli(cfg)


@app.command()
def version() -> None:
    """Print the version."""
    typer.echo(__version__)


if __name__ == "__main__":
    app()

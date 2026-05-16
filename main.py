"""
main.py — Entry point for LocalJobAgent.

Starts the agent loop, scheduler, web dashboard, and optionally the TUI.
All state lives in SQLite — the agent loop is pausable and resumable.

Usage:
    python main.py                  # Full run: scheduler + web + TUI
    python main.py --run-now        # Trigger discovery immediately
    python main.py --dry-run        # Full run without submitting applications
    python main.py --profile lead   # Use a different vault profile
    python main.py --tui-only       # Just the approval TUI
"""

import argparse
import asyncio
import logging
import os
import sys
import threading

import uvicorn

from db.session import init_db, close_db
from modules.config import load_config, dashboard_cfg

# ── Logging setup ─────────────────────────────────────────────────────
LOG_FORMAT = "%(asctime)s │ %(levelname)-8s │ %(name)-25s │ %(message)s"
LOG_DATE = "%H:%M:%S"

# Ensure logs directory exists BEFORE setting up the FileHandler,
# otherwise the very first run crashes before main() is even called.
_LOG_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logs")
os.makedirs(_LOG_DIR, exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format=LOG_FORMAT,
    datefmt=LOG_DATE,
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler(
            os.path.join(_LOG_DIR, "agent.log"),
            mode="a"
        ),
    ]
)
logger = logging.getLogger("localJobAgent")

# Reduce noise from third-party libs
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
logging.getLogger("playwright").setLevel(logging.WARNING)
logging.getLogger("uvicorn.access").setLevel(logging.WARNING)


def parse_args():
    parser = argparse.ArgumentParser(
        description="LocalJobAgent — AI-powered autonomous job search agent"
    )
    parser.add_argument(
        "--run-now", action="store_true",
        help="Run discovery immediately, skip schedule"
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="Full run but don't submit any applications"
    )
    parser.add_argument(
        "--profile", type=str, default=None,
        help="Use a different vault profile (filename without .docx)"
    )
    parser.add_argument(
        "--tui-only", action="store_true",
        help="Just the approval TUI, no web server"
    )
    parser.add_argument(
        "--no-tui", action="store_true",
        help="Disable TUI (web dashboard only)"
    )
    parser.add_argument(
        "--web-only", action="store_true",
        help="Just the web dashboard, no scheduler"
    )
    return parser.parse_args()


def _run_web_server(port: int):
    """Run the FastAPI web server in a separate thread."""
    from ui.web.app import app as fastapi_app
    config = uvicorn.Config(
        fastapi_app,
        host="0.0.0.0",
        port=port,
        log_level="warning",
    )
    server = uvicorn.Server(config)
    server.run()


async def main():
    args = parse_args()

    # ── Ensure log directory exists ──────────────────────────────────
    log_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logs")
    os.makedirs(log_dir, exist_ok=True)
    os.makedirs(os.path.join(log_dir, "applications"), exist_ok=True)
    os.makedirs(os.path.join(log_dir, "resumes"), exist_ok=True)
    os.makedirs(os.path.join(log_dir, "gap_reports"), exist_ok=True)

    # ── Load config ──────────────────────────────────────────────────
    try:
        config = load_config()
    except FileNotFoundError as e:
        logger.error(str(e))
        sys.exit(1)

    # ── Apply dry-run flag ───────────────────────────────────────────
    if args.dry_run:
        config.setdefault("apply", {})["dry_run"] = True
        logger.info("🏁 DRY RUN MODE — forms will be filled but not submitted")

    # ── Initialize database ──────────────────────────────────────────
    await init_db()
    logger.info("✓ Database initialized")

    # ── Switch profile if requested ──────────────────────────────────
    if args.profile:
        from modules.profiles import switch_profile
        try:
            await switch_profile(args.profile)
            logger.info("✓ Switched to profile: %s", args.profile)
        except FileNotFoundError as e:
            logger.error(str(e))
            sys.exit(1)

    # ── Check Ollama health ──────────────────────────────────────────
    from modules.ollama_client import OllamaClient
    client = OllamaClient()
    healthy = await client.health_check()
    await client.close()
    if healthy:
        logger.info("✓ Ollama is running")
    else:
        logger.warning(
            "⚠ Ollama is not reachable at %s — "
            "LLM features will fail. Start Ollama first.",
            config.get("ollama", {}).get("base_url", "http://localhost:11434")
        )

    # ── TUI-only mode ────────────────────────────────────────────────
    if args.tui_only:
        from ui.tui import run_tui
        logger.info("Starting TUI-only mode...")
        run_tui()
        return

    # ── Start web dashboard ──────────────────────────────────────────
    web_port = dashboard_cfg().get("web_port", 8000)
    web_thread = threading.Thread(
        target=_run_web_server,
        args=(web_port,),
        daemon=True,
    )
    web_thread.start()
    logger.info("✓ Web dashboard started at http://localhost:%d", web_port)

    # ── Run immediately if requested ─────────────────────────────────
    if args.run_now:
        from scheduler import run_now
        await run_now()

    # ── Start scheduler ──────────────────────────────────────────────
    if not args.web_only:
        from scheduler import create_scheduler
        scheduler = create_scheduler()
        scheduler.start()
        logger.info("✓ Scheduler started")

    # ── Print status banner ──────────────────────────────────────────
    logger.info("")
    logger.info("╔════════════════════════════════════════════════════╗")
    logger.info("║       LocalJobAgent is running!                   ║")
    logger.info("║                                                   ║")
    logger.info("║  Web Dashboard:  http://localhost:%-5d            ║", web_port)
    logger.info("║  All data stays local — no cloud calls            ║")
    logger.info("║  Press Ctrl+C to stop                             ║")
    logger.info("╚════════════════════════════════════════════════════╝")
    logger.info("")

    # ── Keep running ─────────────────────────────────────────────────
    try:
        while True:
            await asyncio.sleep(1)
    except (KeyboardInterrupt, SystemExit):
        logger.info("Shutting down...")
    finally:
        if not args.web_only:
            from scheduler import get_scheduler
            sched = get_scheduler()
            if sched:
                sched.shutdown(wait=False)
        await close_db()
        logger.info("Goodbye!")


if __name__ == "__main__":
    asyncio.run(main())

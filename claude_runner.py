"""
Compatibility shim for the old import path. The implementation now lives in codex_runner.
"""

from codex_runner import run_codex


async def run_claude(*args, **kwargs):
    return await run_codex(*args, **kwargs)

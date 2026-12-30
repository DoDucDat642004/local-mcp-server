"""Integration tests for the public MCP server over a real stdio connection."""

import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

SERVER = Path(__file__).resolve().with_name("server.py")


class StdioSmokeTests(unittest.IsolatedAsyncioTestCase):
    async def exercise(self, callback):
        with tempfile.TemporaryDirectory(prefix="mcp-smoke-") as temp:
            base = Path(temp)
            root = base / "root"
            other = base / "other"
            root.mkdir()
            other.mkdir()
            outside = base / "outside.txt"
            outside.write_text("DO NOT CHANGE", encoding="utf-8")
            config = base / "tasks.json"
            config.write_text(json.dumps({
                "hello": [sys.executable, "-c", "print('hello from fixed task')"]
            }), encoding="utf-8")
            params = StdioServerParameters(
                command=sys.executable,
                args=[str(SERVER), str(root), "--allow", f"other={other}",
                      "--commands", str(config)],
            )
            async with (
                stdio_client(params) as (read, write),
                ClientSession(read, write) as session,
                asyncio.timeout(60),
            ):
                await session.initialize()
                await callback(session, root, other, outside)
            self.assertEqual(outside.read_text(encoding="utf-8"), "DO NOT CHANGE")

    async def ok(self, session, tool_name, **arguments):
        result = await session.call_tool(tool_name, arguments)
        is_err = result.is_error if hasattr(result, "is_error") else result.isError
        self.assertFalse(is_err, f"{tool_name}: {result.content}")
        data = result.structured_content if hasattr(result, "structured_content") else result.structuredContent
        if isinstance(data, dict) and set(data) == {"result"}:
            return data["result"]
        if data is not None:
            return data
        return result.content[0].text

    async def fail(self, session, tool_name, **arguments):
        result = await session.call_tool(tool_name, arguments)
        is_err = result.is_error if hasattr(result, "is_error") else result.isError
        self.assertTrue(is_err, f"{tool_name} unexpectedly succeeded")

    async def test_read_and_crud_cycles(self):
        async def run(session, root, other, outside):
            roots = await self.ok(session, "list_allowed_directories")
            self.assertEqual(set(roots), {"default", "other"})
            await self.ok(session, "create_file", root="other", path="probe.txt", content="initial")
            for _ in range(100):
                self.assertEqual(
                    await self.ok(session, "read_file", root="other", path="probe.txt"),
                    "initial",
                )
            for i in range(50):
                path = f"round-{i}.txt"
                await self.ok(session, "create_file", path=path, content="before")
                await self.ok(session, "apply_patch", path=path, old_text="before", new_text="after")
                self.assertEqual(await self.ok(session, "read_file", path=path), "after")
                await self.ok(session, "update_file", path=path, content="updated")
                self.assertEqual((root / path).read_text(encoding="utf-8"), "updated")
                await self.ok(session, "delete_file", path=path)
                self.assertFalse((root / path).exists())
            await self.fail(session, "create_file", root="other", path="probe.txt", content="no")
            await self.fail(session, "apply_patch", root="other", path="probe.txt",
                            old_text="missing", new_text="after")
            self.assertEqual((other / "probe.txt").read_text(encoding="utf-8"), "initial")
        await self.exercise(run)

    async def test_parallel_crud_and_reconnect(self):
        with tempfile.TemporaryDirectory(prefix="mcp-restart-") as temp:
            params = StdioServerParameters(command=sys.executable, args=[str(SERVER), temp])

            async def cycle(session, index):
                name = f"parallel-{index}.txt"
                await self.ok(session, "create_file", path=name, content="initial")
                await self.ok(session, "update_file", path=name, content=str(index))
                self.assertEqual(await self.ok(session, "read_file", path=name), str(index))

            async with asyncio.timeout(60):
                async with (
                    stdio_client(params) as (read, write),
                    ClientSession(read, write) as first,
                ):
                    await first.initialize()
                    await asyncio.gather(*(cycle(first, i) for i in range(12)))
                async with (
                    stdio_client(params) as (read, write),
                    ClientSession(read, write) as second,
                ):
                    await second.initialize()
                    for i in range(12):
                        name = f"parallel-{i}.txt"
                        self.assertEqual(await self.ok(second, "read_file", path=name), str(i))
                        await self.ok(second, "delete_file", path=name)
                    self.assertEqual(list(Path(temp).glob("parallel-*.txt")), [])

    async def test_timeout_nonzero_and_output_limit(self):
        from mcp_local_tools.process import capture

        async with asyncio.timeout(15):
            _, _, status = await capture(
                [sys.executable, "-c", "import time; time.sleep(30)"], timeout=0.3, limit=16,
            )
            self.assertIsNone(status)
            output, truncated, status = await capture(
                [sys.executable, "-c", "print('x' * 200000); raise SystemExit(7)"],
                timeout=10, limit=16,
            )
            self.assertEqual((output, truncated, status), (b"x" * 16, True, 7))

    async def test_boundary_checks(self):
        async def run(session, root, other, outside):
            await self.fail(session, "read_file", path="../outside.txt")
            await self.fail(session, "read_file", path=str(outside))
            await self.fail(session, "read_file", root="unregistered", path="outside.txt")
            await self.fail(session, "create_file", path="../outside.txt", content="changed")
            hardlink = root / "hardlink.txt"
            hardlink_created = False
            try:
                os.link(outside, hardlink)
                hardlink_created = True
            except (OSError, NotImplementedError):
                hardlink_created = False
            if hardlink_created:
                try:
                    await self.fail(session, "read_file", path="hardlink.txt")
                    await self.fail(session, "update_file", path="hardlink.txt", content="changed")
                    await self.fail(session, "delete_file", path="hardlink.txt")
                finally:
                    hardlink.unlink()
            link = root / "symlink.txt"
            symlink_created = False
            try:
                link.symlink_to(outside)
                symlink_created = True
            except (OSError, NotImplementedError):
                symlink_created = False
            if symlink_created:
                try:
                    await self.fail(session, "read_file", path="symlink.txt")
                    await self.fail(session, "update_file", path="symlink.txt", content="changed")
                    await self.fail(session, "delete_file", path="symlink.txt")
                finally:
                    link.unlink()
        await self.exercise(run)

    async def test_fixed_command_allowlist(self):
        async def run(session, root, other, outside):
            self.assertEqual(await self.ok(session, "list_tasks"), ["hello"])
            result = await self.ok(session, "run_task", name="hello")
            if isinstance(result, str):
                result = json.loads(result)
            self.assertEqual(result["exit_code"], 0)
            self.assertIn("hello from fixed task", result["output"])
            await self.fail(session, "run_task", name="unknown")
        await self.exercise(run)

    async def test_directory_sorting_search_and_concurrency(self):
        async def run(session, root, other, outside):
            for idx in range(215):
                (other / f"item-{idx:03d}.txt").write_text(f"needle-{idx:03d}", encoding="utf-8")
            listing = await self.ok(session, "list_directory", root="other")
            if isinstance(listing, str):
                listing = json.loads(listing)
            self.assertTrue(listing["truncated"])
            self.assertEqual(len(listing["entries"]), 200)
            self.assertEqual(listing["entries"][0], "[entry] item-000.txt")
            self.assertEqual(listing["entries"][-1], "[entry] item-199.txt")

            found = await self.ok(session, "search_text", root="other", query="needle-042")
            if isinstance(found, str):
                found = json.loads(found)
            self.assertTrue(any("item-042.txt:1: needle-042" in m for m in found["matches"]))

            reads = await asyncio.gather(*[
                self.ok(session, "read_file", root="other", path=f"item-{i:03d}.txt")
                for i in range(10)
            ])
            self.assertEqual(reads, [f"needle-{i:03d}" for i in range(10)])
        await self.exercise(run)


if __name__ == "__main__":
    unittest.main()

"""Offline tests for the one-shot, target-bound cross-project authorization gate."""

import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from memory_palace import cross_project_access as access


PROJECT = "/tmp/foreign-project"
SESSION = "12345678-0000-0000-0000-000000000001"
OTHER_SESSION = "abcdef12-0000-0000-0000-000000000002"


class CrossProjectAccessTests(unittest.TestCase):
    def run_gate(self, gate, project, session):
        return asyncio.run(gate.authorize(project, session))

    def test_agent_argument_alone_cannot_authorize(self):
        gate = access.CrossProjectAccess()
        with patch.object(access, "authorize", new=AsyncMock(return_value=True)) as approve:
            self.assertEqual(self.run_gate(gate, PROJECT, SESSION), "cross_project_confirmation_required")
            approve.assert_not_awaited()

    def test_approval_is_bound_to_exact_target_and_one_read(self):
        gate = access.CrossProjectAccess()
        gate.offer(PROJECT, SESSION)
        with patch.object(access, "authorize", new=AsyncMock(return_value=True)) as approve:
            self.assertEqual(self.run_gate(gate, PROJECT, OTHER_SESSION), "cross_project_confirmation_required")
            approve.assert_not_awaited()
            gate.offer(PROJECT, SESSION)
            self.assertIsNone(self.run_gate(gate, PROJECT, SESSION))
            self.assertEqual(self.run_gate(gate, PROJECT, SESSION), "cross_project_confirmation_required")
            approve.assert_awaited_once()

    def test_denial_consumes_offer_and_does_not_retry(self):
        gate = access.CrossProjectAccess()
        gate.offer(PROJECT, SESSION)
        with patch.object(access, "authorize", new=AsyncMock(return_value=False)) as approve:
            self.assertEqual(self.run_gate(gate, PROJECT, SESSION), "cross_project_authorization_denied")
            self.assertEqual(self.run_gate(gate, PROJECT, SESSION), "cross_project_confirmation_required")
            approve.assert_awaited_once()

    def test_expired_offer_and_cross_connection_are_rejected(self):
        gate = access.CrossProjectAccess()
        gate._pending = access.PendingAccess(PROJECT, SESSION, -1)
        with patch.object(access, "authorize", new=AsyncMock(return_value=True)) as approve:
            self.assertEqual(self.run_gate(gate, PROJECT, SESSION), "cross_project_confirmation_required")
            approve.assert_not_awaited()

        other = access.CrossProjectAccess()
        gate.offer(PROJECT, SESSION)
        with patch.object(access, "authorize", new=AsyncMock(return_value=True)) as approve:
            self.assertEqual(self.run_gate(other, PROJECT, SESSION), "cross_project_confirmation_required")
            approve.assert_not_awaited()

    def test_overlapping_authorizations_are_not_queued(self):
        async def scenario():
            gate = access.CrossProjectAccess()
            gate.offer(PROJECT, SESSION)
            started = asyncio.Event()
            finish = asyncio.Event()

            async def wait_for_user(_reason):
                started.set()
                await finish.wait()
                return True

            with patch.object(access, "authorize", new=wait_for_user):
                first = asyncio.create_task(gate.authorize(PROJECT, SESSION))
                await asyncio.wait_for(started.wait(), timeout=2)
                self.assertEqual(
                    await gate.authorize(PROJECT, SESSION),
                    "cross_project_authorization_busy",
                )
                finish.set()
                self.assertIsNone(await first)

        asyncio.run(scenario())


if __name__ == "__main__":
    unittest.main()
